# SPDX-License-Identifier: Apache-2.0
"""Regression tests for showcase PHI phone-marker detection across backend and API."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from clinicalgpt.config.settings import (
    AuthMode,
    ExecutionMode,
    OIDCConfig,
    SecurityConfig,
    Settings,
)
from clinicalgpt.main import create_app
from clinicalgpt.providers.registry import build_mock_registry
from clinicalgpt.schemas.auth import Role
from clinicalgpt.security.clinical_safety import detect_obvious_phi_markers
from clinicalgpt.security.stores import InMemorySessionStore


@pytest.mark.parametrize(
    "phone_text",
    [
        "Phone: (555) 123-4567",
        "tel: (555) 123-4567",
        "mobile (555) 123-4567",
        "cell: (800) 555-0199",
    ],
)
def test_detect_obvious_phi_markers_catches_parenthesized_phone_numbers(phone_text: str) -> None:
    """Parenthesized phone numbers without +country code must still trigger PHI rejection."""
    hits = detect_obvious_phi_markers(phone_text)
    assert "phone" in hits


def test_showcase_chat_rejects_parenthesized_phone_phi_eagerly(tmp_path: Path) -> None:
    """POST /api/v1/chat in showcase_mode must eagerly return HTTP 400 on Phone: (555) 123-4567."""
    settings = Settings(
        _env_file=None,
        execution_mode=ExecutionMode.HF_ROUTER,
        model_profile="remote_hf_router",
        lancedb_path=tmp_path / "lancedb",
        auth_mode=AuthMode.OIDC,
        showcase_mode=True,
        showcase_allow_uploads=False,
        showcase_mock_fallback=True,
        oidc=OIDCConfig(
            issuer_url="https://demo.us.auth0.com/",
            client_id="showcase-client",
            redirect_uri="https://space.hf.space/api/v1/auth/callback",
            cookie_secure=False,
        ),
        security=SecurityConfig(
            host="0.0.0.0",  # noqa: S104
            port=8000,
            allowed_hosts=("127.0.0.1", "localhost"),
            allowed_origins=("http://127.0.0.1:8000",),
        ),
    )
    sessions = InMemorySessionStore()
    with TestClient(
        create_app(settings, providers=build_mock_registry(), session_store=sessions),
        base_url="http://127.0.0.1:8000",
    ) as client:
        session = sessions.create(user_id="u1", roles=frozenset({Role.READER}), ttl_seconds=600)
        client.cookies.set("clinicalgpt_session", session.session_id)
        client.cookies.set("clinicalgpt_csrf", session.csrf_token)
        resp = client.post(
            "/api/v1/chat",
            json={"query": "Callback Phone: (555) 123-4567", "stream": True},
            headers={
                "X-CSRF-Token": session.csrf_token,
                "Origin": "http://127.0.0.1:8000",
            },
        )
    assert resp.status_code == 400
    assert resp.json()["code"] == "http_400"
