# SPDX-License-Identifier: Apache-2.0
"""Pluggable SessionStore and ChatStore interfaces with ephemeral and encrypted SQLite backends."""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from clinicalgpt.schemas.auth import Role
from clinicalgpt.schemas.chat import ChatMessage, ConversationDetail, ConversationSummary
from clinicalgpt.security.crypto import EncryptedEnvelope, EnvelopeCipher


@dataclass
class SessionRecord:
    """Server-side authenticated session record."""

    session_id: str
    user_id: str
    roles: frozenset[Role]
    csrf_token: str
    created_at: float
    expires_at: float
    display_name: str | None = None
    email: str | None = None
    persistence_opt_in: bool = False
    extra: dict[str, str] = field(default_factory=dict)

    def is_expired(self, *, now: float | None = None) -> bool:
        """Return True when the session expiry timestamp has been reached."""
        current = time.time() if now is None else now
        return current >= self.expires_at


class SessionStore(Protocol):
    """Protocol for server-side session persistence (in-memory, SQLite, Redis, etc.)."""

    def create(
        self,
        *,
        user_id: str,
        roles: frozenset[Role],
        ttl_seconds: int,
        display_name: str | None = None,
        email: str | None = None,
        persistence_opt_in: bool = False,
    ) -> SessionRecord:
        """Create and persist a new authenticated session record."""
        ...

    def get(self, session_id: str) -> SessionRecord | None:
        """Retrieve an unexpired session record by ID, or None if absent."""
        ...

    def update_persistence_opt_in(self, session_id: str, opt_in: bool) -> bool:
        """Update a session's chat persistence opt-in flag."""
        ...

    def delete(self, session_id: str) -> None:
        """Delete a single session record by ID."""
        ...

    def delete_all_for_user(self, user_id: str) -> int:
        """Delete all sessions belonging to a user and return the count removed."""
        ...

    def purge_expired(self) -> int:
        """Remove all expired sessions and return the count purged."""
        ...


class ChatStore(Protocol):
    """Protocol for optional per-user encrypted conversation persistence."""

    @property
    def is_persistent(self) -> bool:
        """Return True when conversations are durably persisted."""
        ...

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
        """Persist or append messages for a user-owned conversation."""
        ...

    def list_conversations(self, user_id: str) -> list[ConversationSummary]:
        """List unexpired conversation summaries owned by a user."""
        ...

    def get_conversation(self, user_id: str, conversation_id: str) -> ConversationDetail | None:
        """Return full conversation details owned by a user, or None."""
        ...

    def delete_conversation(self, user_id: str, conversation_id: str) -> bool:
        """Delete a single user-owned conversation and return True if removed."""
        ...

    def delete_all_for_user(self, user_id: str) -> int:
        """Delete all conversations belonging to a user and return the count removed."""
        ...

    def purge_expired(self) -> int:
        """Remove all expired conversations and return the count purged."""
        ...


class _RowMapping(Protocol):
    """Structural lookup protocol for sqlite3.Row keyed column access."""

    def __getitem__(self, key: str) -> Any:
        """Return the column value associated with key."""
        ...


class InMemorySessionStore:
    """Default ephemeral session store (zero disk persistence)."""

    def __init__(self, *, max_sessions: int = 4096) -> None:
        """Initialize the bounded in-memory session dictionary and lock."""
        self._sessions: dict[str, SessionRecord] = {}
        self._max_sessions = max(1, max_sessions)
        self._lock = threading.Lock()

    def _purge_expired_locked(self, now: float) -> int:
        """Purge expired in-memory sessions while holding self._lock."""
        expired = [sid for sid, rec in self._sessions.items() if rec.is_expired(now=now)]
        for sid in expired:
            self._sessions.pop(sid, None)
        return len(expired)

    def create(
        self,
        *,
        user_id: str,
        roles: frozenset[Role],
        ttl_seconds: int,
        display_name: str | None = None,
        email: str | None = None,
        persistence_opt_in: bool = False,
    ) -> SessionRecord:
        """Create and store a new in-memory session, evicting oldest if full."""
        now = time.time()
        record = SessionRecord(
            session_id=secrets.token_urlsafe(32),
            user_id=user_id,
            roles=roles,
            csrf_token=secrets.token_urlsafe(32),
            created_at=now,
            expires_at=now + ttl_seconds,
            display_name=display_name,
            email=email,
            persistence_opt_in=persistence_opt_in,
        )
        with self._lock:
            if len(self._sessions) >= self._max_sessions:
                self._purge_expired_locked(now)
                if len(self._sessions) >= self._max_sessions:
                    self._sessions.pop(next(iter(self._sessions)))
            self._sessions[record.session_id] = record
        return record

    def get(self, session_id: str) -> SessionRecord | None:
        """Fetch an active session from memory, deleting it if expired."""
        with self._lock:
            record = self._sessions.get(session_id)
            if record is None:
                return None
            if record.is_expired():
                self._sessions.pop(session_id, None)
                return None
            return record

    def update_persistence_opt_in(self, session_id: str, opt_in: bool) -> bool:
        """Update the persistence opt-in flag on an active in-memory session."""
        with self._lock:
            record = self._sessions.get(session_id)
            if record is None or record.is_expired():
                return False
            record.persistence_opt_in = opt_in
            return True

    def delete(self, session_id: str) -> None:
        """Delete an in-memory session by ID if present."""
        with self._lock:
            self._sessions.pop(session_id, None)

    def delete_all_for_user(self, user_id: str) -> int:
        """Delete all in-memory sessions owned by user_id."""
        with self._lock:
            to_delete = [sid for sid, rec in self._sessions.items() if rec.user_id == user_id]
            for sid in to_delete:
                self._sessions.pop(sid, None)
            return len(to_delete)

    def purge_expired(self) -> int:
        """Purge expired sessions from memory and return the count removed."""
        now = time.time()
        with self._lock:
            return self._purge_expired_locked(now)


class EphemeralChatStore:
    """Default no-op chat store ensuring zero chat content persists on disk."""

    @property
    def is_persistent(self) -> bool:
        """Return False because this store never writes conversations to disk."""
        return False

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
        """Return a transient summary without persisting conversation data."""
        now = datetime.now(UTC)
        return ConversationSummary(
            conversation_id=conversation_id,
            title=title[:200],
            message_count=len(messages),
            created_at=now,
            updated_at=now,
            expires_at=now,
        )

    def list_conversations(self, user_id: str) -> list[ConversationSummary]:
        """Return an empty list because no conversations are stored."""
        return []

    def get_conversation(self, user_id: str, conversation_id: str) -> ConversationDetail | None:
        """Always return None because no conversations are stored."""
        return None

    def delete_conversation(self, user_id: str, conversation_id: str) -> bool:
        """Always return False because no conversations are stored."""
        return False

    def delete_all_for_user(self, user_id: str) -> int:
        """Always return 0 because no conversations are stored."""
        return 0

    def purge_expired(self) -> int:
        """Always return 0 because no conversations are stored."""
        return 0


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


class SQLiteEncryptedSessionStore:
    """SQLite-backed session store encrypting session payloads with AES-256-GCM."""

    def __init__(self, db_path: Path, cipher: EnvelopeCipher) -> None:
        """Open the encrypted session database and initialize its schema."""
        self._db_path = Path(db_path)
        self._cipher = cipher
        self._lock = threading.Lock()
        self._conn = _open_secure_sqlite(self._db_path)
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS encrypted_sessions (
                session_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                expires_at REAL NOT NULL,
                envelope BLOB NOT NULL
            )
            """
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_sessions_user ON encrypted_sessions (user_id)"
        )
        self._conn.commit()
        # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions
        os.chmod(self._db_path, 0o600)

    def close(self) -> None:
        """Close the SQLite session store connection under lock."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> SQLiteEncryptedSessionStore:
        """Enter the context manager and return this session store."""
        return self

    def __exit__(self, *_: object) -> None:
        """Exit the context manager and close the database connection."""
        self.close()

    def _serialize(self, record: SessionRecord) -> bytes:
        """Encrypt a SessionRecord into a serialized envelope blob."""
        payload = {
            "roles": sorted(r.value for r in record.roles),
            "csrf_token": record.csrf_token,
            "created_at": record.created_at,
            "expires_at": record.expires_at,
            "display_name": record.display_name,
            "email": record.email,
            "persistence_opt_in": record.persistence_opt_in,
        }
        return self._cipher.encrypt(
            json.dumps(payload, separators=(",", ":")).encode(),
            user_id=record.user_id,
            record_id=record.session_id,
            purpose="session",
        ).to_blob()

    def _deserialize(self, row: _RowMapping) -> SessionRecord:
        """Decrypt a SQLite session row back into a SessionRecord."""
        envelope = EncryptedEnvelope.from_blob(bytes(row["envelope"]))
        plaintext = self._cipher.decrypt(
            envelope,
            user_id=str(row["user_id"]),
            record_id=str(row["session_id"]),
            purpose="session",
        )
        data = json.loads(plaintext.decode("utf-8"))
        return SessionRecord(
            session_id=str(row["session_id"]),
            user_id=str(row["user_id"]),
            roles=frozenset(Role(r) for r in data["roles"]),
            csrf_token=str(data["csrf_token"]),
            created_at=float(data["created_at"]),
            expires_at=float(data["expires_at"]),
            display_name=data.get("display_name"),
            email=data.get("email"),
            persistence_opt_in=bool(data.get("persistence_opt_in", False)),
        )

    def create(
        self,
        *,
        user_id: str,
        roles: frozenset[Role],
        ttl_seconds: int,
        display_name: str | None = None,
        email: str | None = None,
        persistence_opt_in: bool = False,
    ) -> SessionRecord:
        """Encrypt and insert a new session row into SQLite."""
        now = time.time()
        record = SessionRecord(
            session_id=secrets.token_urlsafe(32),
            user_id=user_id,
            roles=roles,
            csrf_token=secrets.token_urlsafe(32),
            created_at=now,
            expires_at=now + ttl_seconds,
            display_name=display_name,
            email=email,
            persistence_opt_in=persistence_opt_in,
        )
        blob = self._serialize(record)
        with self._lock:
            self._conn.execute(
                "INSERT INTO encrypted_sessions (session_id, user_id, expires_at, envelope) "
                "VALUES (?, ?, ?, ?)",
                (record.session_id, record.user_id, record.expires_at, blob),
            )
            self._conn.commit()
        return record

    def get(self, session_id: str) -> SessionRecord | None:
        """Fetch and decrypt an unexpired session row, purging it if expired."""
        with self._lock:
            row = self._conn.execute(
                "SELECT session_id, user_id, expires_at, envelope "
                "FROM encrypted_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if row is None:
                return None
            if float(row["expires_at"]) <= time.time():
                self._conn.execute(
                    "DELETE FROM encrypted_sessions WHERE session_id = ?", (session_id,)
                )
                self._conn.commit()
                return None
            return self._deserialize(row)

    def update_persistence_opt_in(self, session_id: str, opt_in: bool) -> bool:
        """Re-encrypt an active session row with an updated persistence opt-in flag."""
        with self._lock:
            row = self._conn.execute(
                "SELECT session_id, user_id, expires_at, envelope "
                "FROM encrypted_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if row is None or float(row["expires_at"]) <= time.time():
                return False
            record = self._deserialize(row)
            record.persistence_opt_in = opt_in
            blob = self._serialize(record)
            self._conn.execute(
                "UPDATE encrypted_sessions SET envelope = ? WHERE session_id = ? AND user_id = ?",
                (blob, session_id, record.user_id),
            )
            self._conn.commit()
            return True

    def delete(self, session_id: str) -> None:
        """Delete a single session row from SQLite."""
        with self._lock:
            self._conn.execute("DELETE FROM encrypted_sessions WHERE session_id = ?", (session_id,))
            self._conn.commit()

    def delete_all_for_user(self, user_id: str) -> int:
        """Delete all session rows for user_id and return the row count."""
        with self._lock:
            cur = self._conn.execute("DELETE FROM encrypted_sessions WHERE user_id = ?", (user_id,))
            self._conn.commit()
            return cur.rowcount

    def purge_expired(self) -> int:
        """Delete expired session rows and return the row count."""
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM encrypted_sessions WHERE expires_at <= ?", (time.time(),)
            )
            self._conn.commit()
            return cur.rowcount


class SQLiteEncryptedChatStore:
    """SQLite WAL chat store with AES-256-GCM envelope encryption (zero plaintext on disk)."""

    def __init__(self, db_path: Path, cipher: EnvelopeCipher) -> None:
        """Open the encrypted conversation database and initialize its schema."""
        self._db_path = Path(db_path)
        self._cipher = cipher
        self._lock = threading.Lock()
        self._conn = _open_secure_sqlite(self._db_path)
        self._conn.execute(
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
            """
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_conv_expires ON encrypted_conversations (expires_at)"
        )
        self._conn.commit()
        # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions
        os.chmod(self._db_path, 0o600)

    @property
    def is_persistent(self) -> bool:
        """Return True because conversations are persisted in encrypted SQLite."""
        return True

    def close(self) -> None:
        """Close the SQLite chat store connection under lock."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> SQLiteEncryptedChatStore:
        """Enter the context manager and return this chat store."""
        return self

    def __exit__(self, *_: object) -> None:
        """Exit the context manager and close the database connection."""
        self.close()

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
            safe_title = title[:200]
            existing = self._conn.execute(
                "SELECT user_id, conversation_id, created_at, envelope "
                "FROM encrypted_conversations "
                "WHERE user_id = ? AND conversation_id = ? AND expires_at > ?",
                (user_id, conversation_id, now_ts),
            ).fetchone()
            created_ts = float(existing["created_at"]) if existing else now_ts
            if append and existing is not None:
                safe_title, saved = self._decrypt_payload(existing)
                messages = saved + messages

            payload = {
                "title": safe_title,
                "messages": [msg.model_dump(mode="json") for msg in messages],
            }
            envelope = self._cipher.encrypt(
                json.dumps(payload, separators=(",", ":")).encode(),
                user_id=user_id,
                record_id=conversation_id,
                purpose="chat",
            )
            self._conn.execute(
                """
                INSERT INTO encrypted_conversations
                    (user_id, conversation_id, key_id, created_at, updated_at, expires_at,
                     message_count, envelope)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (user_id, conversation_id) DO UPDATE SET
                    key_id = excluded.key_id,
                    created_at = excluded.created_at,
                    updated_at = excluded.updated_at,
                    expires_at = excluded.expires_at,
                    message_count = excluded.message_count,
                    envelope = excluded.envelope
                """,
                (
                    user_id,
                    conversation_id,
                    envelope.key_id,
                    created_ts,
                    now_ts,
                    expires_dt.timestamp(),
                    len(messages),
                    envelope.to_blob(),
                ),
            )
            # Enforce per-user cap by pruning oldest conversations
            self._conn.execute(
                """
                DELETE FROM encrypted_conversations
                WHERE user_id = ? AND conversation_id NOT IN (
                    SELECT conversation_id FROM encrypted_conversations
                    WHERE user_id = ?
                    ORDER BY updated_at DESC
                    LIMIT ?
                )
                """,
                (user_id, user_id, max_conversations),
            )

        return ConversationSummary(
            conversation_id=conversation_id,
            title=safe_title,
            message_count=len(messages),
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
                """
                SELECT user_id, conversation_id, created_at, updated_at, expires_at,
                       message_count, envelope
                FROM encrypted_conversations
                WHERE user_id = ? AND expires_at > ?
                ORDER BY updated_at DESC
                """,
                (user_id, now_ts),
            ).fetchall()
            summaries: list[ConversationSummary] = []
            for row in rows:
                title, _ = self._decrypt_payload(row)
                summaries.append(
                    ConversationSummary(
                        conversation_id=str(row["conversation_id"]),
                        title=title,
                        message_count=int(row["message_count"]),
                        created_at=datetime.fromtimestamp(float(row["created_at"]), tz=UTC),
                        updated_at=datetime.fromtimestamp(float(row["updated_at"]), tz=UTC),
                        expires_at=datetime.fromtimestamp(float(row["expires_at"]), tz=UTC),
                    )
                )
            return summaries

    def get_conversation(self, user_id: str, conversation_id: str) -> ConversationDetail | None:
        """Fetch and decrypt a user-owned conversation, deleting it if expired."""
        now_ts = time.time()
        with self._lock:
            row = self._conn.execute(
                """
                SELECT user_id, conversation_id, created_at, updated_at, expires_at,
                       message_count, envelope
                FROM encrypted_conversations
                WHERE user_id = ? AND conversation_id = ?
                """,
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
            return ConversationDetail(
                conversation_id=str(row["conversation_id"]),
                title=title,
                messages=messages,
                created_at=datetime.fromtimestamp(float(row["created_at"]), tz=UTC),
                updated_at=datetime.fromtimestamp(float(row["updated_at"]), tz=UTC),
                expires_at=datetime.fromtimestamp(float(row["expires_at"]), tz=UTC),
            )

    def delete_conversation(self, user_id: str, conversation_id: str) -> bool:
        """Delete one conversation row owned by user_id."""
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM encrypted_conversations WHERE user_id = ? AND conversation_id = ?",
                (user_id, conversation_id),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def delete_all_for_user(self, user_id: str) -> int:
        """Delete all conversation rows owned by user_id."""
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM encrypted_conversations WHERE user_id = ?", (user_id,)
            )
            self._conn.commit()
            return cur.rowcount

    def purge_expired(self) -> int:
        """Delete expired conversation rows and return the row count."""
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM encrypted_conversations WHERE expires_at <= ?", (time.time(),)
            )
            self._conn.commit()
            return cur.rowcount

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
