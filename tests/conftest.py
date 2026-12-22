# SPDX-License-Identifier: Apache-2.0
"""Shared pytest fixtures for ClinicalGPT backend test suites."""

from __future__ import annotations

import base64
import io
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import SecretStr

from clinicalgpt.config.settings import (
    AuthMode,
    ChatPersistenceConfig,
    ExecutionMode,
    OIDCConfig,
    SecurityConfig,
    Settings,
)
from clinicalgpt.main import create_app
from clinicalgpt.providers.registry import ProviderRegistry, build_mock_registry
from clinicalgpt.schemas.auth import Role
from clinicalgpt.security.crypto import EnvelopeCipher
from clinicalgpt.security.stores import (
    InMemorySessionStore,
    SQLiteEncryptedChatStore,
    SQLiteEncryptedSessionStore,
)


def make_test_png_bytes(width: int = 8, height: int = 8) -> bytes:
    """Create a valid minimal PNG image in memory."""
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color=(120, 140, 160)).save(buf, format="PNG")
    return buf.getvalue()


def make_test_pdf_bytes() -> bytes:
    """Create a minimal valid single-page PDF with embedded text using pypdfium2 or raw PDF."""
    content = (
        b"BT /F1 12 Tf 72 720 Td (Clinical laboratory HbA1c value is 5.7 percent today.) Tj ET"
    )
    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            b"5 0 obj\n<< /Length "
            + str(len(content)).encode("ascii")
            + b" >>\nstream\n"
            + content
            + b"\nendstream\nendobj\n"
        ),
    ]
    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(buf.tell())
        buf.write(obj)
    xref_pos = buf.tell()
    buf.write(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for offset in offsets[1:]:
        buf.write(f"{offset:010d} 00000 n \n".encode("ascii"))
    buf.write(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return buf.getvalue()


@pytest.fixture
def sample_png_bytes() -> bytes:
    return make_test_png_bytes()


@pytest.fixture
def sample_pdf_bytes() -> bytes:
    return make_test_pdf_bytes()


@pytest.fixture
def mock_providers() -> ProviderRegistry:
    return build_mock_registry(ready=True)


@pytest.fixture
def unready_providers() -> ProviderRegistry:
    return build_mock_registry(ready=False)


@pytest.fixture
def loopback_settings() -> Settings:
    return Settings(
        execution_mode=ExecutionMode.MOCK,
        auth_mode=AuthMode.LOCAL_LOOPBACK,
        security=SecurityConfig(
            host="127.0.0.1",
            port=8000,
            allowed_hosts=("127.0.0.1", "localhost", "::1"),
            allowed_origins=("http://127.0.0.1:8000", "http://localhost:8000"),
            rate_limit_rpm=600,
        ),
    )


@pytest.fixture
def api_client(
    loopback_settings: Settings, mock_providers: ProviderRegistry
) -> Iterator[TestClient]:
    app = create_app(loopback_settings, providers=mock_providers)
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        yield client


@pytest.fixture
def oidc_env(
    tmp_path: Path, mock_providers: ProviderRegistry
) -> Iterator[tuple[TestClient, SQLiteEncryptedSessionStore, SQLiteEncryptedChatStore, str, str]]:
    """Create an OIDC + encrypted SQLite persistence app with reader and uploader cookies."""
    key_bytes = os.urandom(32)
    key_b64 = base64.urlsafe_b64encode(key_bytes).decode("ascii")
    cipher = EnvelopeCipher(active_key_id="v1", keyring={"v1": key_bytes})
    db_path = tmp_path / "chats.sqlite3"
    session_store = SQLiteEncryptedSessionStore(tmp_path / "sessions.sqlite3", cipher)
    chat_store = SQLiteEncryptedChatStore(db_path, cipher)

    settings = Settings(
        execution_mode=ExecutionMode.MOCK,
        auth_mode=AuthMode.OIDC,
        security=SecurityConfig(
            host="0.0.0.0",  # noqa: S104
            port=8000,
            allowed_hosts=("127.0.0.1", "localhost"),
            allowed_origins=("http://127.0.0.1:8000",),
            rate_limit_rpm=600,
            master_key_id="v1",
            master_key=SecretStr(key_b64),
        ),
        oidc=OIDCConfig(
            issuer_url="https://idp.example.org",
            client_id="clinicalgpt-test",
            redirect_uri="http://127.0.0.1:8000/api/v1/auth/callback",
            cookie_secure=False,
        ),
        chat_persistence=ChatPersistenceConfig(
            enabled=True,
            retention_days=30,
            max_conversations_per_user=10,
            sqlite_path=db_path,
        ),
    )

    app = create_app(
        settings,
        providers=mock_providers,
        session_store=session_store,
        chat_store=chat_store,
    )
    reader_sess = session_store.create(
        user_id="alice-reader",
        roles=frozenset({Role.READER}),
        ttl_seconds=3600,
    )
    uploader_sess = session_store.create(
        user_id="bob-uploader",
        roles=frozenset({Role.UPLOADER}),
        ttl_seconds=3600,
    )
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        yield client, session_store, chat_store, reader_sess.session_id, uploader_sess.session_id


@pytest.fixture
def ephem_session_store() -> InMemorySessionStore:
    return InMemorySessionStore()
