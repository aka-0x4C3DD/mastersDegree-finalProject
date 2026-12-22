# SPDX-License-Identifier: Apache-2.0
"""Exercise the assembled API, including degraded and interrupted requests."""

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

import clinicalgpt.main as main_mod
from clinicalgpt.config import Settings
from clinicalgpt.main import _build_retrieval_service, create_app
from clinicalgpt.providers.mocks import MockBioNERProvider
from clinicalgpt.providers.registry import ProviderRegistry
from clinicalgpt.schemas.retrieval import RetrievalQuery
from clinicalgpt.security.auth import verify_csrf_and_origin

BASE = "http://127.0.0.1:8000"


def test_loopback_auth_and_ephemeral_history(api_client: TestClient) -> None:
    auth = "/api/v1/auth"
    assert api_client.get(f"{auth}/me").json()["user_id"] == "local-loopback"
    assert api_client.get(f"{auth}/login").status_code == 404
    assert api_client.get(f"{auth}/callback?code=test&state=test").status_code == 404
    assert api_client.post(f"{auth}/logout").json()["wiped_conversations"] == 0
    assert api_client.delete("/api/v1/conversations/missing").status_code == 404
    assert api_client.delete("/api/v1/conversations").json()["deleted_count"] == 0
    assert api_client.get("/api/v1/health/info", headers={"host": "[::1]:8000"}).status_code == 200
    verify_csrf_and_origin(Request({"type": "http", "method": "GET"}))
    for headers in [{"origin": "null"}, {"sec-fetch-site": "cross-site"}]:
        result = api_client.post("/api/v1/chat", json={"query": "test"}, headers=headers)
        assert result.status_code == 403


def test_remote_client_cannot_use_loopback_auth(loopback_settings: Settings) -> None:
    with TestClient(
        create_app(loopback_settings), base_url=BASE, client=("192.0.2.4", 1234)
    ) as client:
        assert client.get("/api/v1/health/info").status_code == 403


def test_forwarded_rate_limit_and_unlimited_liveness() -> None:
    settings = Settings(execution_mode="mock", rate_limit_rpm=1, trust_proxy_headers=True)
    with TestClient(create_app(settings), base_url=BASE) as client:
        url = "/api/v1/health/info"
        assert client.get(url).status_code == 200
        blocked = client.get(url)
        assert blocked.status_code == 429
        assert blocked.json()["code"] == "rate_limit_exceeded"
        assert blocked.headers["x-request-id"] == blocked.json()["request_id"]
        assert int(blocked.headers["retry-after"]) > 0
        assert client.get("/api/v1/health/live").status_code == 200
        proxy = {"x-forwarded-for": "192.0.2.10, 192.0.2.5"}
        assert client.get(url, headers=proxy).status_code == 200
        assert client.get(url, headers={"x-forwarded-for": "192.0.2.10"}).status_code == 429


def test_optional_provider_failure_and_headless_static_dir(
    mock_providers: ProviderRegistry, tmp_path: Path
) -> None:
    mock_providers.bioner = MockBioNERProvider(ready=False)
    settings = Settings(execution_mode="local_openai", lancedb_path=tmp_path / "vectors")
    for directory in [tmp_path, tmp_path / "missing"]:
        app = create_app(settings, providers=mock_providers, static_dir=directory)
        with TestClient(app, base_url=BASE) as client:
            assert client.get("/").status_code == 404
            status = client.get("/api/v1/health/ready")
            assert status.status_code == 200 and status.json()["status"] == "degraded"
            assert not status.json()["providers"]["bioner"]


async def test_local_retrieval_without_outbound_connections(
    mock_providers: ProviderRegistry,
    tmp_path: Path,
) -> None:
    settings = Settings(execution_mode="local_openai", lancedb_path=tmp_path / "vectors")
    retrieval = _build_retrieval_service(settings, mock_providers, egress=None)
    assert await retrieval.retrieve(RetrievalQuery(keywords=["example"])) == []


def test_logout_is_safe_when_session_expires_during_request(
    oidc_env: tuple[TestClient, Any, Any, str, str],
) -> None:
    client, sessions, _, sid, _ = oidc_env
    session = sessions.get(sid)
    client.cookies.set("clinicalgpt_session", sid)
    client.cookies.set("clinicalgpt_csrf", session.csrf_token)
    headers = {"X-CSRF-Token": session.csrf_token}
    with patch.object(sessions, "get", side_effect=[session, None]):
        response = client.post("/api/v1/auth/logout?wipe_history=true", headers=headers)
    assert response.status_code == 200 and response.json()["wiped_conversations"] == 0
    assert "Max-Age=0" in response.headers["set-cookie"]


def test_lazy_default_app_attribute(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main_mod, "_default_app", None)
    first = main_mod.app
    second = main_mod.app
    assert first is second
    with pytest.raises(AttributeError):
        _ = main_mod.nonexistent_attr
