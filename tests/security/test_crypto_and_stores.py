# SPDX-License-Identifier: Apache-2.0
"""Security tests for AES-256-GCM envelope encryption and encrypted SQLite stores."""

from __future__ import annotations

import os
import stat
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from clinicalgpt.schemas.auth import Role
from clinicalgpt.schemas.chat import ChatMessage
from clinicalgpt.security.crypto import EncryptedEnvelope, EnvelopeCipher, KeyringError
from clinicalgpt.security.stores import (
    EphemeralChatStore,
    InMemorySessionStore,
    SQLiteEncryptedChatStore,
    SQLiteEncryptedSessionStore,
)


def test_envelope_encryption_roundtrip_aad_binding_and_rotation() -> None:
    k1 = os.urandom(32)
    k2 = os.urandom(32)
    cipher_v1 = EnvelopeCipher(active_key_id="v1", keyring={"v1": k1})

    secret = b"Patient discussed metformin 500mg twice daily"
    env = cipher_v1.encrypt(secret, user_id="user-alice", record_id="conv-1")
    blob = env.to_blob()
    assert b"metformin" not in blob

    parsed = EncryptedEnvelope.from_blob(blob)
    assert cipher_v1.decrypt(parsed, user_id="user-alice", record_id="conv-1") == secret

    # Cross-user transplant must fail
    with pytest.raises(KeyringError, match="authentication failed"):
        cipher_v1.decrypt(parsed, user_id="user-bob", record_id="conv-1")

    # Cross-record transplant must fail
    with pytest.raises(KeyringError, match="authentication failed"):
        cipher_v1.decrypt(parsed, user_id="user-alice", record_id="conv-2")

    # Rotate to v2
    cipher_v2 = EnvelopeCipher(active_key_id="v2", keyring={"v1": k1, "v2": k2})
    rotated = cipher_v2.reencrypt_envelope(parsed, user_id="user-alice", record_id="conv-1")
    assert rotated.key_id == "v2"
    cipher_v2_only = EnvelopeCipher(active_key_id="v2", keyring={"v2": k2})
    assert cipher_v2_only.decrypt(rotated, user_id="user-alice", record_id="conv-1") == secret


def test_sqlite_encrypted_chat_store_isolation_no_plaintext_and_purge(tmp_path: Path) -> None:
    db_path = tmp_path / "secure" / "chats.sqlite3"
    k1 = os.urandom(32)
    k2 = os.urandom(32)
    cipher_v1 = EnvelopeCipher(active_key_id="v1", keyring={"v1": k1})
    store = SQLiteEncryptedChatStore(db_path, cipher_v1)
    assert store.is_persistent is True
    assert stat.S_IMODE(db_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(db_path.parent.stat().st_mode) == 0o700

    sentinel_text = "UNIQUE_PHI_SENTINEL_HYPERTENSION_991122"
    sentinel_title = "UNIQUE_TITLE_SENTINEL_7733"
    store.save_conversation(
        user_id="alice",
        conversation_id="c1",
        title=sentinel_title,
        messages=[ChatMessage(role="user", content=sentinel_text)],
        retention_days=30,
    )
    store.save_conversation(
        user_id="bob",
        conversation_id="c2",
        title="Bob Private",
        messages=[ChatMessage(role="user", content="Bob note")],
        retention_days=30,
    )

    # Zero plaintext bytes anywhere in DB or WAL/SHM files
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(f"{db_path}{suffix}")
        if candidate.exists():
            raw = candidate.read_bytes()
            assert sentinel_text.encode() not in raw
            assert sentinel_title.encode() not in raw

    # Strict user isolation
    assert store.get_conversation("bob", "c1") is None
    assert len(store.list_conversations("alice")) == 1
    assert store.delete_conversation("bob", "c1") is False

    # Key rotation re-encrypts rows cleanly
    store.close()
    cipher_v2 = EnvelopeCipher(active_key_id="v2", keyring={"v1": k1, "v2": k2})
    store_v2 = SQLiteEncryptedChatStore(db_path, cipher_v2)
    assert store_v2.rotate_keys() == 2
    detail = store_v2.get_conversation("alice", "c1")
    assert detail is not None and detail.messages[0].content == sentinel_text

    # Force expiry and purge
    store_v2._conn.execute(
        "UPDATE encrypted_conversations SET expires_at = ? WHERE user_id = 'alice'",
        (time.time() - 10,),
    )
    store_v2._conn.commit()
    assert store_v2.get_conversation("alice", "c1") is None

    store_v2.save_conversation(
        user_id="alice",
        conversation_id="c3",
        title="ExpiredSoon",
        messages=[ChatMessage(role="user", content="temp")],
        retention_days=0,
    )
    assert store_v2.purge_expired() >= 1
    assert store_v2.delete_all_for_user("bob") == 1
    store_v2.close()


def test_atomic_chat_appends_across_connections_and_expiry(tmp_path: Path) -> None:
    db = tmp_path / "history.sqlite3"
    cipher = EnvelopeCipher(active_key_id="v1", keyring={"v1": os.urandom(32)})
    with (
        SQLiteEncryptedChatStore(db, cipher) as first,
        SQLiteEncryptedChatStore(db, cipher) as second,
    ):
        first.save_conversation(
            user_id="alice",
            conversation_id="shared-id",
            title="Expired",
            messages=[ChatMessage(role="user", content="Expired message")],
            retention_days=0,
        )

        def append(i: int) -> None:
            user = "alice" if i % 2 else "bob"
            store = first if i % 4 < 2 else second
            store.save_conversation(
                user_id=user,
                conversation_id="shared-id",
                title=user,
                messages=[
                    ChatMessage(role="user", content=f"Question {i}"),
                    ChatMessage(role="assistant", content=f"Answer {i}"),
                ],
                append=True,
            )

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(append, range(40)))
        for name, start in (("alice", 1), ("bob", 0)):
            saved = first.get_conversation(name, "shared-id")
            assert saved is not None and saved.title == name
            assert len(saved.messages) == 40
            assert {
                (q.content, a.content)
                for q, a in zip(saved.messages[::2], saved.messages[1::2], strict=True)
            } == {(f"Question {i}", f"Answer {i}") for i in range(start, 40, 2)}


def test_sqlite_encrypted_session_store_and_ephemeral_chat_store(tmp_path: Path) -> None:
    ephemeral = EphemeralChatStore()
    assert ephemeral.is_persistent is False
    assert ephemeral.list_conversations("alice") == []
    assert ephemeral.get_conversation("alice", "c1") is None

    cipher = EnvelopeCipher(active_key_id="v1", keyring={"v1": os.urandom(32)})
    sessions = SQLiteEncryptedSessionStore(tmp_path / "sessions.sqlite3", cipher)
    rec = sessions.create(
        user_id="alice",
        roles=frozenset({Role.UPLOADER}),
        ttl_seconds=3600,
        display_name="Alice Clinician",
    )
    raw = (tmp_path / "sessions.sqlite3").read_bytes()
    assert b"Alice Clinician" not in raw

    loaded = sessions.get(rec.session_id)
    assert loaded is not None and loaded.user_id == "alice"
    assert sessions.update_persistence_opt_in(rec.session_id, True) is True
    loaded2 = sessions.get(rec.session_id)
    assert loaded2 is not None and loaded2.persistence_opt_in is True
    sessions.delete(rec.session_id)
    assert sessions.get(rec.session_id) is None
    sessions.close()


def test_sqlite_store_rejects_symlink_and_enforces_session_expiry(tmp_path: Path) -> None:
    real_db = tmp_path / "real.sqlite3"
    real_db.write_bytes(b"")
    link_db = tmp_path / "link.sqlite3"
    link_db.symlink_to(real_db)

    cipher = EnvelopeCipher(active_key_id="v1", keyring={"v1": os.urandom(32)})
    with pytest.raises(ValueError, match="symlink"):
        SQLiteEncryptedChatStore(link_db, cipher)
    with pytest.raises(ValueError, match="symlink"):
        SQLiteEncryptedSessionStore(link_db, cipher)

    session_db = tmp_path / "exp_sessions.sqlite3"
    with SQLiteEncryptedSessionStore(session_db, cipher) as sessions:
        rec = sessions.create(user_id="alice", roles=frozenset({Role.READER}), ttl_seconds=1)
        sessions._conn.execute(
            "UPDATE encrypted_sessions SET expires_at = ? WHERE session_id = ?",
            (time.time() - 5, rec.session_id),
        )
        sessions._conn.commit()
        assert sessions.get(rec.session_id) is None
        assert sessions.update_persistence_opt_in(rec.session_id, True) is False


def test_invalid_record_formats_and_unavailable_key_are_rejected() -> None:
    for blob in (b'{"v":2}', b"not json"):
        with pytest.raises(KeyringError, match="Malformed"):
            EncryptedEnvelope.from_blob(blob)
    for keys in ({}, {"a": b"short"}):
        with pytest.raises(KeyringError):
            EnvelopeCipher(active_key_id="a", keyring=keys)
    cipher = EnvelopeCipher(active_key_id="a", keyring={"a": os.urandom(32)})
    for key_id, reason in [("b", "Unknown key_id"), ("a", "nonce length")]:
        record = EncryptedEnvelope(key_id=key_id, nonce=b"", ciphertext=b"")
        with pytest.raises(KeyringError, match=reason):
            cipher.decrypt(record, user_id="alice", record_id="demo")


@pytest.mark.parametrize("encrypted", [True, False])
def test_session_stores_expiry_and_user_scoped_revocation(tmp_path: Path, encrypted: bool) -> None:
    from contextlib import nullcontext

    from clinicalgpt.security.stores import InMemorySessionStore

    cipher = EnvelopeCipher(active_key_id="v1", keyring={"v1": os.urandom(32)})
    with (
        SQLiteEncryptedSessionStore(tmp_path / "sessions.db", cipher)
        if encrypted
        else nullcontext(InMemorySessionStore())
    ) as store:

        def create(user: str, ttl: int) -> str:
            return store.create(
                user_id=user, roles=frozenset({Role.READER}), ttl_seconds=ttl
            ).session_id

        expired = create("alice", 0)
        assert not store.update_persistence_opt_in(expired, True)
        assert store.get(expired) is None
        create("bob", 0)
        alice = create("alice", 300)
        create("alice", 300)
        bob = create("bob", 300)
        assert store.update_persistence_opt_in(alice, True)
        alice_rec = store.get(alice)
        assert alice_rec is not None and alice_rec.persistence_opt_in
        assert store.purge_expired() == 1
        assert store.delete_all_for_user("alice") == 2
        assert store.get(alice) is None and store.get(bob) is not None


def test_ephemeral_store_never_retains_content() -> None:
    store = EphemeralChatStore()
    summary = store.save_conversation(
        user_id="alice",
        conversation_id="c",
        title="case",
        messages=[ChatMessage(role="user", content="synthetic")],
    )
    assert summary.message_count == 1 and summary.expires_at == summary.created_at
    assert store.get_conversation("alice", "c") is None
    assert not store.delete_conversation("alice", "c")
    assert store.delete_all_for_user("alice") == store.purge_expired() == 0


def test_user_scoped_key_rotation_on_platform_without_nofollow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = {"before": os.urandom(32), "after": os.urandom(32)}
    db = tmp_path / "rotation.sqlite"
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    with SQLiteEncryptedChatStore(
        db, EnvelopeCipher(active_key_id="before", keyring=keys)
    ) as store:
        for user in ("a", "b"):
            store.save_conversation(
                user_id=user,
                conversation_id="shared",
                title=user,
                messages=[ChatMessage(role="user", content=user)],
            )
    with SQLiteEncryptedChatStore(db, EnvelopeCipher(active_key_id="after", keyring=keys)) as store:
        assert store.rotate_keys(user_id="a") == 1
        assert store.rotate_keys(user_id="a") == 0
        assert store.rotate_keys() == 1
    only_new = EnvelopeCipher(active_key_id="after", keyring={"after": keys["after"]})
    with SQLiteEncryptedChatStore(db, only_new) as store:
        for user in ("a", "b"):
            conv = store.get_conversation(user, "shared")
            assert conv is not None and conv.messages[0].content == user


def test_in_memory_session_store_bounds_capacity_and_prunes_expired() -> None:
    store = InMemorySessionStore(max_sessions=2)
    expired = store.create(user_id="exp", roles=frozenset({Role.READER}), ttl_seconds=0)
    first = store.create(user_id="u1", roles=frozenset({Role.READER}), ttl_seconds=300)
    # Expired entry is purged to make room without evicting live session.
    second = store.create(user_id="u2", roles=frozenset({Role.READER}), ttl_seconds=300)
    assert store.get(expired.session_id) is None
    assert store.get(first.session_id) is not None
    assert store.get(second.session_id) is not None
    # When all slots hold live sessions, the oldest live session is evicted.
    third = store.create(user_id="u3", roles=frozenset({Role.READER}), ttl_seconds=300)
    assert store.get(first.session_id) is None
    assert store.get(second.session_id) is not None
    assert store.get(third.session_id) is not None
