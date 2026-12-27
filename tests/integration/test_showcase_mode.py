# SPDX-License-Identifier: Apache-2.0
"""Integration tests for Layer 2 showcase_mode APIs, PHI rejection, fallback, and rate limits."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from clinicalgpt.config.settings import (
    AuthMode,
    ExecutionMode,
    OIDCConfig,
    SecurityConfig,
    Settings,
    UploadConfig,
)
from clinicalgpt.main import create_app
from clinicalgpt.providers.base import ProviderNotReadyError
from clinicalgpt.providers.mocks import (
    MockBioNERProvider,
    MockDocumentOCRProvider,
    MockEmbeddingProvider,
    MockLLMProvider,
    MockMedicalVisionProvider,
    MockRerankerProvider,
)
from clinicalgpt.providers.registry import ProviderRegistry, build_mock_registry
from clinicalgpt.schemas.auth import Role
from clinicalgpt.schemas.chat import ChatMessage
from clinicalgpt.security.stores import InMemorySessionStore


def _make_showcase_settings(
    tmp_path: Path,
    *,
    execution_mode: ExecutionMode = ExecutionMode.HF_ROUTER,
    showcase_mode: bool = True,
    showcase_allow_uploads: bool = False,
    showcase_max_tokens: int = 256,
    showcase_mock_fallback: bool = True,
    rate_limit_rpm: int = 120,
    trust_proxy_headers: bool = True,
) -> Settings:
    return Settings(
        _env_file=None,
        execution_mode=execution_mode,
        model_profile="remote_hf_router" if execution_mode == ExecutionMode.HF_ROUTER else "mock",
        lancedb_path=tmp_path / "lancedb",
        auth_mode=AuthMode.OIDC,
        showcase_mode=showcase_mode,
        showcase_allow_uploads=showcase_allow_uploads,
        showcase_max_tokens=showcase_max_tokens,
        showcase_mock_fallback=showcase_mock_fallback,
        upload=(
            UploadConfig(
                max_bytes=1_048_576,
                max_pdf_pages=5,
                max_image_pixels=4_000_000,
                max_csv_rows=500,
                max_text_chars=20_000,
            )
            if showcase_allow_uploads
            else UploadConfig()
        ),
        oidc=OIDCConfig(
            issuer_url="https://demo.us.auth0.com/",
            client_id="showcase-client",
            redirect_uri="https://space.hf.space/api/v1/auth/callback",
            cookie_secure=False,
        ),
        security=SecurityConfig(
            host="0.0.0.0",  # noqa: S104
            port=8000,
            allowed_hosts=("127.0.0.1", "localhost", "space.hf.space"),
            allowed_origins=("http://127.0.0.1:8000", "https://space.hf.space"),
            rate_limit_rpm=rate_limit_rpm,
            trust_proxy_headers=trust_proxy_headers,
        ),
    )


def _sign_in_client(
    client: TestClient,
    session_store: InMemorySessionStore,
    *,
    role: Role = Role.UPLOADER,
) -> dict[str, str]:
    session = session_store.create(
        user_id="showcase-user", roles=frozenset({role}), ttl_seconds=3600
    )
    client.cookies.set("clinicalgpt_session", session.session_id)
    client.cookies.set("clinicalgpt_csrf", session.csrf_token)
    return {
        "X-CSRF-Token": session.csrf_token,
        "Origin": "http://127.0.0.1:8000",
    }


def _parse_sse_frames(body: str) -> list[tuple[str, dict[str, object]]]:
    frames: list[tuple[str, dict[str, object]]] = []
    for block in body.strip().split("\n\n"):
        if not block.strip():
            continue
        lines = block.splitlines()
        event = lines[0].removeprefix("event: ")
        payload = json.loads(lines[1].removeprefix("data: "))
        frames.append((event, payload))
    return frames


def test_showcase_auth_me_health_info_and_capabilities_disclosure(tmp_path: Path) -> None:
    settings = _make_showcase_settings(tmp_path, execution_mode=ExecutionMode.HF_ROUTER)
    session_store = InMemorySessionStore()
    app = create_app(settings, session_store=session_store)
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        unauth_me = client.get("/api/v1/auth/me")
        assert unauth_me.status_code == 200
        assert unauth_me.json()["authenticated"] is False
        assert unauth_me.json()["auth_mode"] == "oidc"
        assert unauth_me.json()["persistence_available"] is False
        assert unauth_me.json()["showcase_mode"] is True

        ready = client.get("/api/v1/health/ready")
        assert ready.status_code == 200
        assert ready.json()["status"] == "ready"

        _sign_in_client(client, session_store, role=Role.READER)
        auth_me = client.get("/api/v1/auth/me")
        assert auth_me.status_code == 200
        assert auth_me.json()["authenticated"] is True
        assert auth_me.json()["showcase_mode"] is True

        info = client.get("/api/v1/health/info")
        assert info.status_code == 200
        assert info.json()["showcase_mode"] is True
        assert info.json()["simulated_fallback"] is True
        assert info.json()["persistence_enabled"] is False

        caps = client.get("/api/v1/health/capabilities")
        assert caps.status_code == 200
        assert caps.json()["showcase_mode"] is True
        assert caps.json()["simulated_fallback"] is True


def test_health_ready_matrix_for_showcase_and_hf_router(tmp_path: Path) -> None:
    # 1. Showcase + mock fallback returns 200 degraded even when providers report unready
    showcase_settings = _make_showcase_settings(tmp_path)
    unready = build_mock_registry(ready=False, phi_safe_local=False, showcase_simulated=True)
    with TestClient(
        create_app(showcase_settings, providers=unready), base_url="http://127.0.0.1:8000"
    ) as client:
        resp = client.get("/api/v1/health/ready")
        assert resp.status_code == 200
        assert resp.json()["status"] == "degraded"

    # 2. Non-showcase HF_ROUTER treats missing OCR as optional (200 degraded / 503 if llm down)
    non_showcase_hf = _make_showcase_settings(tmp_path, showcase_mode=False)
    llm_only_ready = ProviderRegistry(
        llm=MockLLMProvider(ready=True, backend_mode="hf_router"),
        ocr=MockDocumentOCRProvider(ready=False),
        vision=None,
        bioner=MockBioNERProvider(ready=True),
        embedding=MockEmbeddingProvider(ready=True),
        reranker=MockRerankerProvider(ready=True),
        phi_safe_local=False,
    )
    with TestClient(
        create_app(non_showcase_hf, providers=llm_only_ready), base_url="http://127.0.0.1:8000"
    ) as client:
        degraded = client.get("/api/v1/health/ready")
        assert degraded.status_code == 200
        assert degraded.json()["status"] == "degraded"

    llm_down = ProviderRegistry(
        llm=MockLLMProvider(ready=False, backend_mode="hf_router"),
        ocr=MockDocumentOCRProvider(ready=True),
        vision=None,
        bioner=MockBioNERProvider(ready=True),
        embedding=MockEmbeddingProvider(ready=True),
        reranker=MockRerankerProvider(ready=True),
        phi_safe_local=False,
    )
    with TestClient(
        create_app(non_showcase_hf, providers=llm_down), base_url="http://127.0.0.1:8000"
    ) as client:
        not_ready = client.get("/api/v1/health/ready")
        assert not_ready.status_code == 503
        assert not_ready.json()["status"] == "not_ready"

    # 3. Local non-showcase mode still returns 503 if OCR is unready
    local_mock = _make_showcase_settings(
        tmp_path, execution_mode=ExecutionMode.MOCK, showcase_mode=False
    )
    local_ocr_down = ProviderRegistry(
        llm=MockLLMProvider(ready=True),
        ocr=MockDocumentOCRProvider(ready=False),
        vision=MockMedicalVisionProvider(ready=True),
        bioner=MockBioNERProvider(ready=True),
        embedding=MockEmbeddingProvider(ready=True),
        reranker=MockRerankerProvider(ready=True),
        phi_safe_local=True,
    )
    with TestClient(
        create_app(local_mock, providers=local_ocr_down), base_url="http://127.0.0.1:8000"
    ) as client:
        local_resp = client.get("/api/v1/health/ready")
        assert local_resp.status_code == 503
        assert local_resp.json()["status"] == "not_ready"


def test_showcase_documents_disabled_and_phi_rejection_when_enabled(tmp_path: Path) -> None:
    disabled_settings = _make_showcase_settings(tmp_path, showcase_allow_uploads=False)
    sessions_disabled = InMemorySessionStore()
    with TestClient(
        create_app(
            disabled_settings, providers=build_mock_registry(), session_store=sessions_disabled
        ),
        base_url="http://127.0.0.1:8000",
    ) as client:
        headers = _sign_in_client(client, sessions_disabled, role=Role.UPLOADER)
        blocked = client.post(
            "/api/v1/documents",
            files={"file": ("note.txt", b"Synthetic note ALPHA-47", "text/plain")},
            headers=headers,
        )
        assert blocked.status_code == 403
        assert blocked.json()["code"] == "http_403"
        assert "disabled in public showcase mode" in blocked.json()["message"]

    enabled_settings = _make_showcase_settings(tmp_path, showcase_allow_uploads=True)
    sessions_enabled = InMemorySessionStore()
    with TestClient(
        create_app(
            enabled_settings, providers=build_mock_registry(), session_store=sessions_enabled
        ),
        base_url="http://127.0.0.1:8000",
    ) as client:
        headers = _sign_in_client(client, sessions_enabled, role=Role.UPLOADER)
        phi_upload = client.post(
            "/api/v1/documents",
            files={"file": ("phi.txt", b"MRN: A12345 HbA1c 5.7%", "text/plain")},
            headers=headers,
        )
        assert phi_upload.status_code == 400
        assert "prohibited in showcase mode" in phi_upload.json()["message"]

        ok_upload = client.post(
            "/api/v1/documents",
            files={"file": ("clean.txt", b"Synthetic note ALPHA-47 HbA1c 5.7%", "text/plain")},
            headers=headers,
        )
        assert ok_upload.status_code == 200
        assert "ALPHA-47" in ok_upload.json()["extracted_text"]


def test_showcase_terms_rejects_phi_before_calling_bioner(tmp_path: Path) -> None:
    settings = _make_showcase_settings(tmp_path)
    sessions = InMemorySessionStore()
    providers = build_mock_registry()
    with (
        TestClient(
            create_app(settings, providers=providers, session_store=sessions),
            base_url="http://127.0.0.1:8000",
        ) as client,
        patch.object(
            providers.bioner, "extract_entities", wraps=providers.bioner.extract_entities
        ) as spy,
    ):
        headers = _sign_in_client(client, sessions, role=Role.READER)
        rejected = client.post(
            "/api/v1/terms",
            json={"text": "Patient phone: 555-123-4567 with Colitis"},
            headers=headers,
        )
        assert rejected.status_code == 400
        assert "prohibited in showcase mode" in rejected.json()["message"]
        spy.assert_not_awaited()

        accepted = client.post(
            "/api/v1/terms",
            json={"text": "Infliximab for synthetic ulcerative Colitis case"},
            headers=headers,
        )
        assert accepted.status_code == 200
        assert accepted.json()["entity_count"] >= 1


class _RuntimeFallbackTestLLM(MockLLMProvider):
    """Configurable primary LLM to test runtime hf_router -> mock fallback via FastAPI."""

    def __init__(self, mode: str) -> None:
        super().__init__(model_id="Qwen/Qwen3.5-9B:deepinfra", backend_mode="hf_router")
        self._mode = mode
        self.last_max_tokens: int | None = None

    async def generate(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int = 1024,
        temperature: float = 0.2,
    ) -> str:
        self.last_max_tokens = max_tokens
        if self._mode == "pre_fail":
            raise ProviderNotReadyError("router timeout")
        return await super().generate(messages, max_tokens=max_tokens, temperature=temperature)

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int = 1024,
        temperature: float = 0.2,
    ) -> AsyncIterator[str]:
        self.last_max_tokens = max_tokens
        self.last_messages = list(messages)
        if self._mode == "pre_fail":
            raise ProviderNotReadyError("router timeout")
        if self._mode == "mid_fail":
            yield "Partial primary "
            raise ProviderNotReadyError("upstream reset")
        yield "Primary OK"


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "payload",
    [
        {"query": "SSN 123-45-6789 summary"},
        {"query": "Summarize note", "document_context": "DOB: 1984-07-04"},
        {"query": "Follow up", "history": [{"role": "user", "content": "Email: a@b.org"}]},
    ],
)
def test_showcase_chat_eagerly_rejects_phi_with_http_400(
    tmp_path: Path, stream: bool, payload: dict[str, object]
) -> None:
    settings = _make_showcase_settings(tmp_path)
    sessions = InMemorySessionStore()
    with TestClient(
        create_app(settings, providers=build_mock_registry(), session_store=sessions),
        base_url="http://127.0.0.1:8000",
    ) as client:
        headers = _sign_in_client(client, sessions, role=Role.READER)
        resp = client.post(
            "/api/v1/chat",
            json={**payload, "stream": stream},
            headers=headers,
        )
        assert resp.status_code == 400
        assert resp.json()["code"] == "http_400"
        assert "prohibited in showcase mode" in resp.json()["message"]


def test_showcase_chat_clamps_tokens_and_handles_runtime_mock_fallback(tmp_path: Path) -> None:
    settings = _make_showcase_settings(tmp_path, showcase_max_tokens=192)
    sessions = InMemorySessionStore()

    # 1. Primary succeeds and receives clamped max_tokens
    ok_llm = _RuntimeFallbackTestLLM("ok")
    ok_providers = build_mock_registry(phi_safe_local=False)
    ok_providers.llm = ok_llm
    with TestClient(
        create_app(settings, providers=ok_providers, session_store=sessions),
        base_url="http://127.0.0.1:8000",
    ) as client:
        headers = _sign_in_client(client, sessions, role=Role.READER)
        resp = client.post(
            "/api/v1/chat",
            json={"query": "Explain HbA1c 5.7% in 62-year-old.", "max_tokens": 2048},
            headers=headers,
        )
        assert resp.status_code == 200
        assert ok_llm.last_max_tokens == 192

    # 2. Primary fails pre-delta -> JSON and SSE both fall back cleanly to mock_fallback
    fail_providers = build_mock_registry(phi_safe_local=False)
    fail_providers.llm = _RuntimeFallbackTestLLM("pre_fail")
    with TestClient(
        create_app(settings, providers=fail_providers, session_store=sessions),
        base_url="http://127.0.0.1:8000",
    ) as client:
        headers = _sign_in_client(client, sessions, role=Role.READER)
        json_resp = client.post(
            "/api/v1/chat",
            json={"query": "Explain HbA1c.", "stream": False},
            headers=headers,
        )
        assert json_resp.status_code == 200
        data = json_resp.json()
        assert data["backend_mode"] == "mock_fallback"
        assert data["model_id"] == "mock/clinicalgpt-llm"
        assert any("simulated mock" in w for w in data["capability_warnings"])

        sse_resp = client.post(
            "/api/v1/chat",
            json={"query": "Explain HbA1c.", "stream": True},
            headers=headers,
        )
        assert sse_resp.status_code == 200
        frames = _parse_sse_frames(sse_resp.text)
        assert frames[0][0] == "meta"
        assert frames[0][1]["backend_mode"] == "mock_fallback"
        assert frames[0][1]["model_id"] == "mock/clinicalgpt-llm"
        assert frames[-1][0] == "done"
        done_warnings = frames[-1][1]["capability_warnings"]
        assert isinstance(done_warnings, list)
        assert any("simulated mock" in str(w) for w in done_warnings)

    # 3. Primary fails mid-stream -> emits event: error without mixing mock output
    mid_providers = build_mock_registry(phi_safe_local=False)
    mid_providers.llm = _RuntimeFallbackTestLLM("mid_fail")
    with TestClient(
        create_app(settings, providers=mid_providers, session_store=sessions),
        base_url="http://127.0.0.1:8000",
    ) as client:
        headers = _sign_in_client(client, sessions, role=Role.READER)
        mid_resp = client.post(
            "/api/v1/chat",
            json={"query": "Explain HbA1c.", "stream": True},
            headers=headers,
        )
        assert mid_resp.status_code == 200
        mid_frames = _parse_sse_frames(mid_resp.text)
        assert [name for name, _ in mid_frames] == ["meta", "safety", "delta", "error"]
        assert mid_frames[0][1]["backend_mode"] == "hf_router"
        assert "interrupted" in str(mid_frames[-1][1]["message"])


def test_showcase_rate_limit_enforced_per_forwarded_client_ip(tmp_path: Path) -> None:
    settings = _make_showcase_settings(tmp_path, rate_limit_rpm=2, trust_proxy_headers=True)
    with TestClient(
        create_app(settings, providers=build_mock_registry()),
        base_url="http://127.0.0.1:8000",
    ) as client:
        ip_one = {"X-Forwarded-For": "203.0.113.10"}
        ip_two = {"X-Forwarded-For": "203.0.113.20"}

        assert client.get("/api/v1/auth/me", headers=ip_one).status_code == 200
        assert client.get("/api/v1/auth/me", headers=ip_one).status_code == 200
        throttled = client.get("/api/v1/auth/me", headers=ip_one)
        assert throttled.status_code == 429
        assert throttled.json()["code"] == "rate_limit_exceeded"

        # Different client IP has an independent bucket, and /health/live stays exempt
        assert client.get("/api/v1/auth/me", headers=ip_two).status_code == 200
        assert client.get("/api/v1/health/live", headers=ip_one).status_code == 200
