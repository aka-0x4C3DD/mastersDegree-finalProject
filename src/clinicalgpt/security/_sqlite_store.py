# SPDX-License-Identifier: Apache-2.0
"""Hardened SQLite connection opener, base class, and encrypted chat store."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar, Protocol, Self

from clinicalgpt.schemas.chat import ChatMessage, ConversationDetail, ConversationSummary
from clinicalgpt.security.crypto import EncryptedEnvelope, EnvelopeCipher


class _RowMapping(Protocol):
    """Structural lookup protocol for sqlite3.Row keyed column access."""

    def __getitem__(self, key: str) -> Any:
        """Return the column value associated with key."""
        ...


def _chmod_owner_file(path: Path) -> None:
    """Restrict a SQLite database or sidecar file to owner read/write permissions."""
    # Owner-only DB/sidecar file (CWE-732); Semgrep flags 0o600/0o700 as permissive.
    # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions
    os.chmod(path, 0o600)


def _open_secure_sqlite(db_path: Path) -> sqlite3.Connection:
    """Open a non-symlink SQLite database with 0o600/0o700 permissions and hardened pragmas."""
    if db_path.is_symlink():
        raise ValueError("Refusing to open symlinked SQLite database path")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    # Owner-only dir (CWE-732): stores AES-256-GCM encrypted chat/session DB + WAL/SHM.
    # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions
    os.chmod(db_path.parent, 0o700)
    # Pre-create DB file with O_NOFOLLOW | 0o600 to prevent world-readable window or symlink hijack.
    flags = os.O_RDWR | os.O_CREAT
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(db_path, flags, 0o600)
    os.close(fd)
    _chmod_owner_file(db_path)
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA secure_delete=ON")
    for sidecar in (Path(f"{db_path}-wal"), Path(f"{db_path}-shm")):
        if sidecar.exists() and not sidecar.is_symlink():
            _chmod_owner_file(sidecar)
    return conn


class _SQLiteEncryptedStoreBase:
    """Shared connection lifecycle and schema initialization for encrypted SQLite stores."""

    _SCHEMA_STATEMENTS: ClassVar[tuple[str, ...]] = ()

    def __init__(self, db_path: Path, cipher: EnvelopeCipher) -> None:
        """Open the encrypted SQLite database, initialize schema, and lock permissions."""
        self._db_path = Path(db_path)
        self._cipher = cipher
        self._lock = threading.Lock()
        self._conn = _open_secure_sqlite(self._db_path)
        for stmt in self._SCHEMA_STATEMENTS:
            self._conn.execute(stmt)
        self._conn.commit()
        # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions
        os.chmod(self._db_path, 0o600)

    def _execute_delete(self, sql: str, params: tuple[object, ...]) -> int:
        """Execute a parameterized DELETE statement under lock and return affected rows."""
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return cur.rowcount

    def close(self) -> None:
        """Close the SQLite store connection under lock."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> Self:
        """Enter the context manager and return this store instance."""
        return self

    def __exit__(self, *_: object) -> None:
        """Exit the context manager and close the database connection."""
        self.close()


@dataclass(frozen=True)
class _ConversationUpsert:
    """Parameters required to upsert an encrypted conversation row."""

    user_id: str
    conversation_id: str
    envelope: EncryptedEnvelope
    created_ts: float
    updated_ts: float
    expires_ts: float
    message_count: int


def _row_timestamps(row: _RowMapping) -> tuple[datetime, datetime, datetime]:
    """Decode UTC (created_at, updated_at, expires_at) timestamps from a database row."""
    return (
        datetime.fromtimestamp(float(row["created_at"]), tz=UTC),
        datetime.fromtimestamp(float(row["updated_at"]), tz=UTC),
        datetime.fromtimestamp(float(row["expires_at"]), tz=UTC),
    )


class SQLiteEncryptedChatStore(_SQLiteEncryptedStoreBase):
    """SQLite WAL chat store with AES-256-GCM envelope encryption (zero plaintext on disk)."""

    _SCHEMA_STATEMENTS: ClassVar[tuple[str, ...]] = (
        """
        CREATE TABLE IF NOT EXISTS encrypted_conversations (
            user_id TEXT NOT NULL,
            conversation_id TEXT NOT NULL,
            key_id TEXT NOT NULL,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            expires_at REAL NOT NULL,
            message_count INTEGER NOT NULL,
            envelope BLOB NOT NULL,
            PRIMARY KEY (user_id, conversation_id)
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_conv_expires ON encrypted_conversations (expires_at)",
    )

    @property
    def is_persistent(self) -> bool:
        """Return True because conversations are persisted in encrypted SQLite."""
        return True

    def _resolve_existing_conversation(
        self,
        user_id: str,
        conversation_id: str,
        now_ts: float,
        *,
        append: bool,
    ) -> tuple[float, str | None, list[ChatMessage]]:
        """Return (created_ts, saved_title, prior_messages) for a live conversation row."""
        existing = self._conn.execute(
            "SELECT user_id, conversation_id, created_at, envelope "
            "FROM encrypted_conversations "
            "WHERE user_id = ? AND conversation_id = ? AND expires_at > ?",
            (user_id, conversation_id, now_ts),
        ).fetchone()
        created_ts = float(existing["created_at"]) if existing else now_ts
        if append and existing is not None:
            saved_title, saved_messages = self._decrypt_payload(existing)
            return created_ts, saved_title, saved_messages
        return created_ts, None, []

    def _encrypt_conversation_payload(
        self,
        user_id: str,
        conversation_id: str,
        title: str,
        messages: list[ChatMessage],
    ) -> EncryptedEnvelope:
        """Serialize and AES-256-GCM encrypt a conversation title and message list."""
        payload = {"title": title, "messages": [msg.model_dump(mode="json") for msg in messages]}
        return self._cipher.encrypt(
            json.dumps(payload, separators=(",", ":")).encode(),
            user_id=user_id,
            record_id=conversation_id,
            purpose="chat",
        )

    def _upsert_conversation_row(self, item: _ConversationUpsert) -> None:
        """Insert or update an encrypted conversation row inside the active transaction."""
        self._conn.execute(
            "INSERT INTO encrypted_conversations "
            "(user_id, conversation_id, key_id, created_at, updated_at, expires_at, "
            "message_count, envelope) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (user_id, conversation_id) DO UPDATE SET "
            "key_id = excluded.key_id, created_at = excluded.created_at, "
            "updated_at = excluded.updated_at, expires_at = excluded.expires_at, "
            "message_count = excluded.message_count, envelope = excluded.envelope",
            (
                item.user_id,
                item.conversation_id,
                item.envelope.key_id,
                item.created_ts,
                item.updated_ts,
                item.expires_ts,
                item.message_count,
                item.envelope.to_blob(),
            ),
        )

    def _enforce_conversation_quota(self, user_id: str, max_conversations: int) -> None:
        """Prune oldest conversations for user_id exceeding max_conversations."""
        self._conn.execute(
            "DELETE FROM encrypted_conversations WHERE user_id = ? AND conversation_id NOT IN ("
            "SELECT conversation_id FROM encrypted_conversations "
            "WHERE user_id = ? ORDER BY updated_at DESC LIMIT ?)",
            (user_id, user_id, max_conversations),
        )

    def save_conversation(
        self,
        *,
        user_id: str,
        conversation_id: str,
        title: str,
        messages: list[ChatMessage],
        append: bool = False,
        retention_days: int = 30,
        max_conversations: int = 100,
    ) -> ConversationSummary:
        """Store a snapshot or append new messages to a live, user-owned conversation."""
        with self._lock, self._conn:
            # Lock before reading so separate workers cannot overwrite each other's turns.
            self._conn.execute("BEGIN IMMEDIATE")
            now_dt = datetime.now(UTC)
            now_ts = now_dt.timestamp()
            expires_dt = now_dt + timedelta(days=retention_days)
            created_ts, saved_title, prior = self._resolve_existing_conversation(
                user_id, conversation_id, now_ts, append=append
            )
            safe_title = title[:200] if saved_title is None else saved_title
            resolved = prior + messages
            envelope = self._encrypt_conversation_payload(
                user_id, conversation_id, safe_title, resolved
            )
            self._upsert_conversation_row(
                _ConversationUpsert(
                    user_id=user_id,
                    conversation_id=conversation_id,
                    envelope=envelope,
                    created_ts=created_ts,
                    updated_ts=now_ts,
                    expires_ts=expires_dt.timestamp(),
                    message_count=len(resolved),
                )
            )
            self._enforce_conversation_quota(user_id, max_conversations)
        return ConversationSummary(
            conversation_id=conversation_id,
            title=safe_title,
            message_count=len(resolved),
            created_at=datetime.fromtimestamp(created_ts, tz=UTC),
            updated_at=now_dt,
            expires_at=expires_dt,
        )

    def _decrypt_payload(self, row: _RowMapping) -> tuple[str, list[ChatMessage]]:
        """Decrypt a conversation row envelope into its title and message list."""
        envelope = EncryptedEnvelope.from_blob(bytes(row["envelope"]))
        plaintext = self._cipher.decrypt(
            envelope,
            user_id=str(row["user_id"]),
            record_id=str(row["conversation_id"]),
            purpose="chat",
        )
        data = json.loads(plaintext.decode("utf-8"))
        messages = [ChatMessage.model_validate(item) for item in data["messages"]]
        return str(data["title"]), messages

    def list_conversations(self, user_id: str) -> list[ConversationSummary]:
        """List unexpired encrypted conversation summaries for user_id."""
        now_ts = time.time()
        with self._lock:
            rows = self._conn.execute(
                "SELECT user_id, conversation_id, created_at, updated_at, expires_at, "
                "message_count, envelope FROM encrypted_conversations "
                "WHERE user_id = ? AND expires_at > ? ORDER BY updated_at DESC",
                (user_id, now_ts),
            ).fetchall()
            summaries: list[ConversationSummary] = []
            for row in rows:
                title, _ = self._decrypt_payload(row)
                created_at, updated_at, expires_at = _row_timestamps(row)
                summaries.append(
                    ConversationSummary(
                        conversation_id=str(row["conversation_id"]),
                        title=title,
                        message_count=int(row["message_count"]),
                        created_at=created_at,
                        updated_at=updated_at,
                        expires_at=expires_at,
                    )
                )
            return summaries

    def get_conversation(self, user_id: str, conversation_id: str) -> ConversationDetail | None:
        """Fetch and decrypt a user-owned conversation, deleting it if expired."""
        now_ts = time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT user_id, conversation_id, created_at, updated_at, expires_at, "
                "message_count, envelope FROM encrypted_conversations "
                "WHERE user_id = ? AND conversation_id = ?",
                (user_id, conversation_id),
            ).fetchone()
            if row is None:
                return None
            if float(row["expires_at"]) <= now_ts:
                self._conn.execute(
                    "DELETE FROM encrypted_conversations WHERE user_id = ? AND conversation_id = ?",
                    (user_id, conversation_id),
                )
                self._conn.commit()
                return None
            title, messages = self._decrypt_payload(row)
            created_at, updated_at, expires_at = _row_timestamps(row)
            return ConversationDetail(
                conversation_id=str(row["conversation_id"]),
                title=title,
                messages=messages,
                created_at=created_at,
                updated_at=updated_at,
                expires_at=expires_at,
            )

    def delete_conversation(self, user_id: str, conversation_id: str) -> bool:
        """Delete one conversation row owned by user_id."""
        return (
            self._execute_delete(
                "DELETE FROM encrypted_conversations WHERE user_id = ? AND conversation_id = ?",
                (user_id, conversation_id),
            )
            > 0
        )

    def delete_all_for_user(self, user_id: str) -> int:
        """Delete all conversation rows owned by user_id."""
        return self._execute_delete(
            "DELETE FROM encrypted_conversations WHERE user_id = ?", (user_id,)
        )

    def purge_expired(self) -> int:
        """Delete expired conversation rows and return the row count."""
        return self._execute_delete(
            "DELETE FROM encrypted_conversations WHERE expires_at <= ?", (time.time(),)
        )

    def rotate_keys(self, *, user_id: str | None = None) -> int:
        """Re-encrypt stored rows whose key_id != cipher.active_key_id."""
        active_kid = self._cipher.active_key_id
        with self._lock:
            if user_id is not None:
                rows = self._conn.execute(
                    "SELECT user_id, conversation_id, envelope FROM encrypted_conversations "
                    "WHERE user_id = ? AND key_id != ?",
                    (user_id, active_kid),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT user_id, conversation_id, envelope FROM encrypted_conversations "
                    "WHERE key_id != ?",
                    (active_kid,),
                ).fetchall()

            rotated = 0
            for row in rows:
                uid = str(row["user_id"])
                cid = str(row["conversation_id"])
                env = EncryptedEnvelope.from_blob(bytes(row["envelope"]))
                new_env = self._cipher.reencrypt_envelope(
                    env, user_id=uid, record_id=cid, purpose="chat"
                )
                self._conn.execute(
                    "UPDATE encrypted_conversations SET key_id = ?, envelope = ? "
                    "WHERE user_id = ? AND conversation_id = ?",
                    (new_env.key_id, new_env.to_blob(), uid, cid),
                )
                rotated += 1
            self._conn.commit()
            return rotated
