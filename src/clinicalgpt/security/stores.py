# SPDX-License-Identifier: Apache-2.0
"""Pluggable SessionStore and ChatStore interfaces with ephemeral and encrypted SQLite backends."""

from __future__ import annotations

import json
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import ClassVar, Protocol

from clinicalgpt.schemas.auth import Role
from clinicalgpt.schemas.chat import ChatMessage, ConversationDetail, ConversationSummary
from clinicalgpt.security._sqlite_store import (
    SQLiteEncryptedChatStore,
    _open_secure_sqlite,
    _RowMapping,
    _SQLiteEncryptedStoreBase,
)
from clinicalgpt.security.crypto import EncryptedEnvelope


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


def _new_session_record(
    *,
    user_id: str,
    roles: frozenset[Role],
    ttl_seconds: int,
    display_name: str | None = None,
    email: str | None = None,
    persistence_opt_in: bool = False,
) -> SessionRecord:
    """Construct a new SessionRecord with cryptographically random ID and CSRF token."""
    now = time.time()
    return SessionRecord(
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
        record = _new_session_record(
            user_id=user_id,
            roles=roles,
            ttl_seconds=ttl_seconds,
            display_name=display_name,
            email=email,
            persistence_opt_in=persistence_opt_in,
        )
        with self._lock:
            if len(self._sessions) >= self._max_sessions:
                self._purge_expired_locked(record.created_at)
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


class SQLiteEncryptedSessionStore(_SQLiteEncryptedStoreBase):
    """SQLite-backed session store encrypting session payloads with AES-256-GCM."""

    _SCHEMA_STATEMENTS: ClassVar[tuple[str, ...]] = (
        """
        CREATE TABLE IF NOT EXISTS encrypted_sessions (
            session_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            expires_at REAL NOT NULL,
            envelope BLOB NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_sessions_user ON encrypted_sessions (user_id)",
    )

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
        record = _new_session_record(
            user_id=user_id,
            roles=roles,
            ttl_seconds=ttl_seconds,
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
        self._execute_delete("DELETE FROM encrypted_sessions WHERE session_id = ?", (session_id,))

    def delete_all_for_user(self, user_id: str) -> int:
        """Delete all session rows for user_id and return the row count."""
        return self._execute_delete("DELETE FROM encrypted_sessions WHERE user_id = ?", (user_id,))

    def purge_expired(self) -> int:
        """Delete expired session rows and return the row count."""
        return self._execute_delete(
            "DELETE FROM encrypted_sessions WHERE expires_at <= ?", (time.time(),)
        )


__all__ = [
    "ChatStore",
    "EphemeralChatStore",
    "InMemorySessionStore",
    "SQLiteEncryptedChatStore",
    "SQLiteEncryptedSessionStore",
    "SessionRecord",
    "SessionStore",
    "_open_secure_sqlite",
]
