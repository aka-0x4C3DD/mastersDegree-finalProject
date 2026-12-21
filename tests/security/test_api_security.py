# SPDX-License-Identifier: Apache-2.0
"""Security tests for RBAC, CSRF, per-user isolation, logout wipe, sanitized 500s, and logging."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi.testclient import TestClient

from clinicalgpt.config.settings import Settings
from clinicalgpt.main import create_app
from clinicalgpt.providers.registry import ProviderRegistry
from clinicalgpt.security.logging import PHIRedactionFilter, RedactingJsonFormatter
from clinicalgpt.security.stores import SQLiteEncryptedChatStore, SQLiteEncryptedSessionStore


def _auth_headers_and_cookies(
    session_store: SQLiteEncryptedSessionStore, session_id: str
) -> tuple[dict[str, str], dict[str, str]]:
    sess = session_store.get(session_id)
    assert sess is not None
    cookies = {"clinicalgpt_session": session_id, "clinicalgpt_csrf": sess.csrf_token}
    headers = {"X-CSRF-Token": sess.csrf_token, "Origin": "http://127.0.0.1:8000"}
    return headers, cookies


def test_security_headers_and_no_store_on_api_routes(api_client: TestClient) -> None:
    resp = api_client.get("/api/v1/health/live")
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"
    assert "default-src 'self'" in resp.headers["content-security-policy"]
    assert "unsafe-inline" not in resp.headers["content-security-policy"]


def test_invalid_host_rejected(api_client: TestClient) -> None:
    resp = api_client.get("/api/v1/health/live", headers={"Host": "evil.example.com"})
    assert resp.status_code == 400
    assert resp.headers["x-content-type-options"] == "nosniff"


def test_oidc_rbac_csrf_isolation_and_logout_wipe(
    oidc_env: tuple[TestClient, SQLiteEncryptedSessionStore, SQLiteEncryptedChatStore, str, str],
    sample_pdf_bytes: bytes,
) -> None:
    client, session_store, chat_store, reader_sid, uploader_sid = oidc_env

    # Unauthenticated access rejected
    assert client.post("/api/v1/chat", json={"query": "hello"}).status_code == 401
    assert client.get("/api/v1/conversations").status_code == 401

    reader_headers, reader_cookies = _auth_headers_and_cookies(session_store, reader_sid)
    uploader_headers, uploader_cookies = _auth_headers_and_cookies(session_store, uploader_sid)

    # Missing CSRF rejected on POST and DELETE
    assert (
        client.post(
            "/api/v1/chat",
            json={"query": "hello"},
            cookies={"clinicalgpt_session": reader_sid},
        ).status_code
        == 403
    )
    assert (
        client.delete(
            "/api/v1/conversations",
            cookies={"clinicalgpt_session": reader_sid},
        ).status_code
        == 403
    )

    # RBAC: reader cannot upload documents, uploader can
    assert (
        client.post(
            "/api/v1/documents",
            files={"file": ("doc.pdf", sample_pdf_bytes, "application/pdf")},
            headers=reader_headers,
            cookies=reader_cookies,
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/documents",
            files={"file": ("doc.pdf", sample_pdf_bytes, "application/pdf")},
            headers=uploader_headers,
            cookies=uploader_cookies,
        ).status_code
        == 200
    )

    # Per-user encrypted persistence isolation
    chat_resp = client.post(
        "/api/v1/chat",
        json={"query": "What is asthma?", "persist": True},
        headers=reader_headers,
        cookies=reader_cookies,
    )
    assert chat_resp.status_code == 200
    conv_id = chat_resp.json()["conversation_id"]
    assert chat_resp.json()["persisted"] is True

    # Bob cannot read or delete Alice's conversation
    assert (
        client.get(f"/api/v1/conversations/{conv_id}", cookies=uploader_cookies).status_code == 404
    )
    assert (
        client.delete(
            f"/api/v1/conversations/{conv_id}",
            headers=uploader_headers,
            cookies=uploader_cookies,
        ).status_code
        == 404
    )

    # Logout with wipe_history=true revokes session and deletes Alice's encrypted records
    logout_resp = client.post(
        "/api/v1/auth/logout?wipe_history=true",
        headers=reader_headers,
        cookies=reader_cookies,
    )
    assert logout_resp.status_code == 200
    assert logout_resp.json()["wiped_conversations"] == 1
    assert session_store.get(reader_sid) is None
    assert chat_store.list_conversations("alice-reader") == []


def test_sanitized_500_leaks_no_raw_exception_message(
    loopback_settings: Settings,
    mock_providers: ProviderRegistry,
) -> None:
    app = create_app(loopback_settings, providers=mock_providers)

    @app.get("/api/v1/boom")
    async def _boom() -> dict[str, str]:
        raise RuntimeError("PHI_SENTINEL_MRN_987654321")

    with TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False) as client:
        resp = client.get("/api/v1/boom")
    assert resp.status_code == 500
    assert "PHI_SENTINEL_MRN_987654321" not in resp.text
    assert resp.json()["code"] == "internal_error"


def test_phi_sentinel_absent_from_request_logs(
    loopback_settings: Settings,
    mock_providers: ProviderRegistry,
    tmp_path: Path,
) -> None:
    del tmp_path
    sentinel = "UNIQUE_PATIENT_ZEBRA_SENTINEL_42"
    logger = logging.getLogger("clinicalgpt")
    captured: list[str] = []

    class _CaptureHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured.append(self.format(record))

    handler = _CaptureHandler()
    handler.setFormatter(RedactingJsonFormatter())
    handler.addFilter(PHIRedactionFilter())
    logger.addHandler(handler)
    try:
        app = create_app(loopback_settings, providers=mock_providers)
        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            resp = client.post(
                "/api/v1/chat",
                json={"query": f"Educational question mentioning {sentinel} MRN=12345"},
            )
            assert resp.status_code == 200
    finally:
        logger.removeHandler(handler)

    joined = "\n".join(captured)
    assert sentinel not in joined
    assert "12345" not in joined
