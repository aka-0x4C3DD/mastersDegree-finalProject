# SPDX-License-Identifier: Apache-2.0
"""Unit tests for showcase config guardrails, PHI detection, startup fallback, and services."""

from __future__ import annotations

import base64
import os
from collections.abc import AsyncIterator, Sequence
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import SecretStr, ValidationError

from clinicalgpt.config.settings import (
    AuthMode,
    ChatPersistenceConfig,
    ExecutionMode,
    OIDCConfig,
    SecurityConfig,
    Settings,
    UploadConfig,
)
from clinicalgpt.providers.base import ProviderNotReadyError
from clinicalgpt.providers.hf_router import HFRouterLLMProvider
from clinicalgpt.providers.mocks import MockBioNERProvider, MockDocumentOCRProvider, MockLLMProvider
from clinicalgpt.providers.registry import build_provider_registry
from clinicalgpt.schemas.auth import Role, UserPrincipal
from clinicalgpt.schemas.chat import ChatMessage, ChatRequest
from clinicalgpt.security.clinical_safety import detect_obvious_phi_markers
from clinicalgpt.security.egress import EgressError
from clinicalgpt.security.uploads import UploadValidationError
from clinicalgpt.services.chat_service import ChatService
from clinicalgpt.services.document_service import DocumentService
from clinicalgpt.services.retrieval.service import RetrievalService
from clinicalgpt.services.term_service import TermService


def _b64_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")


def test_showcase_settings_defaults_and_token_bounds() -> None:
    defaults = Settings(_env_file=None)
    assert defaults.showcase_mode is False
    assert defaults.showcase_allow_uploads is False
    assert defaults.showcase_max_tokens == 512
    assert defaults.showcase_mock_fallback is True

    # Non-showcase mode leaves higher upload limits and persistence rules unchanged
    non_showcase = Settings(
        _env_file=None,
        showcase_mode=False,
        showcase_allow_uploads=True,
        upload=UploadConfig(max_bytes=5_000_000, max_pdf_pages=20),
    )
    assert non_showcase.upload.max_bytes == 5_000_000

    for bad_tokens in (63, 1025):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, showcase_max_tokens=bad_tokens)
    assert Settings(_env_file=None, showcase_max_tokens=64).showcase_max_tokens == 64
    assert Settings(_env_file=None, showcase_max_tokens=1024).showcase_max_tokens == 1024


def test_showcase_mode_rejects_chat_persistence() -> None:
    key = _b64_key()
    with pytest.raises(ValidationError, match=r"chat_persistence\.enabled=True is prohibited"):
        Settings(
            _env_file=None,
            showcase_mode=True,
            auth_mode=AuthMode.OIDC,
            oidc=OIDCConfig(
                issuer_url="https://demo.us.auth0.com/",
                client_id="showcase-client",
                redirect_uri="https://space.hf.space/api/v1/auth/callback",
            ),
            security=SecurityConfig(master_key_id="v1", master_key=SecretStr(key)),
            chat_persistence=ChatPersistenceConfig(enabled=True),
        )


@pytest.mark.parametrize(
    ("field_name", "bad_value"),
    [
        ("max_bytes", 1_048_577),
        ("max_pdf_pages", 6),
        ("max_image_pixels", 4_000_001),
        ("max_csv_rows", 501),
        ("max_text_chars", 20_001),
    ],
)
def test_showcase_mode_enforces_upload_ceilings_when_uploads_enabled(
    field_name: str, bad_value: int
) -> None:
    bounded_upload: dict[str, int] = {
        "max_bytes": 1_048_576,
        "max_pdf_pages": 5,
        "max_image_pixels": 4_000_000,
        "max_csv_rows": 500,
        "max_text_chars": 20_000,
        field_name: bad_value,
    }
    with pytest.raises(ValidationError, match=f"upload\\.{field_name}"):
        Settings(
            _env_file=None,
            showcase_mode=True,
            showcase_allow_uploads=True,
            upload=UploadConfig(**bounded_upload),
        )


def test_showcase_mode_allows_exact_upload_ceilings_and_disabled_upload_defaults() -> None:
    disabled_uploads = Settings(
        _env_file=None,
        showcase_mode=True,
        showcase_allow_uploads=False,
        upload=UploadConfig(max_bytes=10 * 1024 * 1024, max_pdf_pages=20),
    )
    assert disabled_uploads.showcase_allow_uploads is False

    bounded_uploads = Settings(
        _env_file=None,
        showcase_mode=True,
        showcase_allow_uploads=True,
        upload=UploadConfig(
            max_bytes=1_048_576,
            max_pdf_pages=5,
            max_image_pixels=4_000_000,
            max_csv_rows=500,
            max_text_chars=20_000,
        ),
    )
    assert bounded_uploads.upload.max_bytes == 1_048_576
    assert bounded_uploads.upload.max_text_chars == 20_000


@pytest.mark.parametrize(
    ("text", "expected_marker"),
    [
        ("Patient SSN 123-45-6789 on chart", "ssn"),
        ("MRN: A1B2C3 admitted yesterday", "mrn"),
        ("Medical Record Number #99887", "mrn"),
        ("medical record no=XY123", "mrn"),
        ("Patient ID: ABCD", "mrn"),
        ("patient id 12345", "mrn"),
        ("DOB: 05/12/1980", "dob"),
        ("Date of Birth=1975-01-01", "dob"),
        ("Reply to jane.doe+clinic@example.org", "email"),
        ("Phone: +1 (555) 123-4567", "phone"),
        ("tel=555-867-5309", "phone"),
        ("Mobile: 9876543210", "phone"),
    ],
)
def test_detect_obvious_phi_markers_catches_direct_identifiers(
    text: str, expected_marker: str
) -> None:
    hits = detect_obvious_phi_markers(text)
    assert expected_marker in hits


@pytest.mark.parametrize(
    "synthetic_text",
    [
        "62-year-old adult with HbA1c 5.7% and blood pressure 148/92 mmHg.",
        "Synthetic study record ALPHA-47 with fasting glucose 138 mg/dL.",
        "What does MRN mean in clinical informatics?",
        "Explain patient id anonymization and de-identification workflows.",
        "A DOB field should never be entered in public demos.",
        "Metformin 500 mg twice daily; eGFR 82 mL/min/1.73m2.",
    ],
)
def test_detect_obvious_phi_markers_avoids_synthetic_false_positives(synthetic_text: str) -> None:
    assert detect_obvious_phi_markers(synthetic_text) == []


@pytest.mark.asyncio
async def test_build_provider_registry_showcase_startup_fallback_variants() -> None:
    # Missing or blank hf_token in showcase HF_ROUTER + fallback -> simulated mock registry
    for token in (None, SecretStr("   ")):
        settings = Settings(
            _env_file=None,
            execution_mode=ExecutionMode.HF_ROUTER,
            model_profile="remote_hf_router",
            showcase_mode=True,
            showcase_mock_fallback=True,
            hf_token=token,
        )
        reg = build_provider_registry(settings)
        try:
            assert isinstance(reg.llm, MockLLMProvider)
            assert reg.llm.backend_mode == "mock_fallback"
            assert reg.phi_safe_local is False
            assert reg.showcase_simulated is True
        finally:
            await reg.aclose()

    # Fallback disabled -> builds remote HFRouterLLMProvider
    no_fallback = build_provider_registry(
        Settings(
            _env_file=None,
            execution_mode=ExecutionMode.HF_ROUTER,
            model_profile="remote_hf_router",
            showcase_mode=True,
            showcase_mock_fallback=False,
            hf_token=None,
        )
    )
    try:
        assert isinstance(no_fallback.llm, HFRouterLLMProvider)
        assert no_fallback.showcase_simulated is False
    finally:
        await no_fallback.aclose()

    # Token present -> builds remote HFRouterLLMProvider even with showcase_mock_fallback=True
    with_token = build_provider_registry(
        Settings(
            _env_file=None,
            execution_mode=ExecutionMode.HF_ROUTER,
            model_profile="remote_hf_router",
            showcase_mode=True,
            showcase_mock_fallback=True,
            hf_token=SecretStr("hf_synthetic_token"),
        )
    )
    try:
        assert isinstance(with_token.llm, HFRouterLLMProvider)
        assert with_token.showcase_simulated is False
    finally:
        await with_token.aclose()


class _PrimaryFailingLLM(MockLLMProvider):
    """Test LLM that fails before or after emitting deltas and captures max_tokens."""

    def __init__(
        self,
        *,
        fail_generate: bool = False,
        stream_chunks: tuple[str, ...] = (),
        stream_exc: Exception | None = None,
    ) -> None:
        super().__init__(model_id="Qwen/Qwen3.5-9B:deepinfra", backend_mode="hf_router")
        self._fail_generate = fail_generate
        self._stream_chunks = stream_chunks
        self._stream_exc = stream_exc
        self.last_max_tokens: int | None = None

    async def generate(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int = 1024,
        temperature: float = 0.2,
    ) -> str:
        self.last_max_tokens = max_tokens
        if self._fail_generate:
            raise ProviderNotReadyError("hf_router unavailable")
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
        for chunk in self._stream_chunks:
            yield chunk
        if self._stream_exc is not None:
            raise self._stream_exc


@pytest.mark.asyncio
async def test_chat_service_showcase_validation_and_token_clamping() -> None:
    llm = _PrimaryFailingLLM()
    svc = ChatService(llm=llm, showcase_mode=True, showcase_max_tokens=128)
    principal = UserPrincipal(user_id="alice", roles=frozenset({Role.READER}))

    for bad_req in (
        ChatRequest(query="SSN 123-45-6789"),
        ChatRequest(query="Summarize", document_context="DOB: 1990-01-01"),
        ChatRequest(query="Continue", history=[ChatMessage(role="user", content="MRN: AB1234")]),
    ):
        with pytest.raises(ValueError, match="prohibited in showcase mode"):
            svc.validate_showcase_input(bad_req)

    resp = await svc.handle_chat(
        ChatRequest(query="Explain HbA1c.", max_tokens=1024),
        principal=principal,
    )
    assert resp.backend_mode == "hf_router"
    assert llm.last_max_tokens == 128

    # Non-showcase leaves max_tokens unclamped and permits any text
    non_showcase = ChatService(llm=llm, showcase_mode=False, showcase_max_tokens=128)
    await non_showcase.handle_chat(
        ChatRequest(query="Explain SSN 123-45-6789", max_tokens=1024),
        principal=principal,
    )
    assert llm.last_max_tokens == 1024


@pytest.mark.asyncio
async def test_chat_service_retrieval_degradation_and_handle_chat_fallback() -> None:
    principal = UserPrincipal(user_id="alice", roles=frozenset({Role.READER}))
    retrieval = RetrievalService()
    failing_llm = _PrimaryFailingLLM(fail_generate=True)
    svc = ChatService(
        llm=failing_llm,
        retrieval_service=retrieval,
        showcase_mode=True,
        showcase_mock_fallback=True,
    )

    with (
        patch.object(svc, "_rewrite_keywords", AsyncMock(return_value=["diabetes"])),
        patch.object(retrieval, "retrieve", AsyncMock(side_effect=EgressError("egress blocked"))),
    ):
        resp = await svc.handle_chat(
            ChatRequest(query="Explain HbA1c.", search_web=True),
            principal=principal,
        )

    assert resp.backend_mode == "mock_fallback"
    assert resp.model_id == "mock/clinicalgpt-llm"
    assert any("retrieval is temporarily unavailable" in w for w in resp.capability_warnings)
    assert any("simulated mock demonstration output" in w for w in resp.capability_warnings)

    # Without fallback enabled, retrieval EgressError and LLM ProviderNotReadyError propagate
    strict_svc = ChatService(
        llm=failing_llm,
        retrieval_service=retrieval,
        showcase_mode=True,
        showcase_mock_fallback=False,
    )
    with (
        patch.object(strict_svc, "_rewrite_keywords", AsyncMock(return_value=["diabetes"])),
        patch.object(retrieval, "retrieve", AsyncMock(side_effect=EgressError("egress blocked"))),
        pytest.raises(EgressError),
    ):
        await strict_svc.handle_chat(
            ChatRequest(query="Explain HbA1c.", search_web=True),
            principal=principal,
        )

    with pytest.raises(ProviderNotReadyError):
        await strict_svc.handle_chat(ChatRequest(query="Explain HbA1c."), principal=principal)


@pytest.mark.asyncio
async def test_chat_service_stream_fallback_and_interruption_branches() -> None:
    principal = UserPrincipal(user_id="alice", roles=frozenset({Role.READER}))

    # 1. Pre-delta ProviderNotReadyError -> fallback stream with mock_fallback meta + done notice
    pre_delta_llm = _PrimaryFailingLLM(stream_exc=ProviderNotReadyError("router down"))
    svc_fallback = ChatService(llm=pre_delta_llm, showcase_mode=True, showcase_mock_fallback=True)
    events = [
        ev
        async for ev in svc_fallback.stream_chat(
            ChatRequest(query="Explain metformin.", stream=True),
            principal=principal,
        )
    ]
    assert [e.event for e in events[:2]] == ["meta", "safety"]
    assert events[0].data["backend_mode"] == "mock_fallback"
    assert events[0].data["model_id"] == "mock/clinicalgpt-llm"
    assert any(e.event == "delta" for e in events)
    assert events[-1].event == "done"
    done_warnings = events[-1].data["capability_warnings"]
    assert isinstance(done_warnings, list)
    assert any("simulated mock demonstration output" in str(w) for w in done_warnings)

    # 2. Pre-delta ProviderNotReadyError when fallback disabled -> error event
    svc_no_fallback = ChatService(
        llm=pre_delta_llm, showcase_mode=True, showcase_mock_fallback=False
    )
    no_fb_events = [
        ev
        async for ev in svc_no_fallback.stream_chat(
            ChatRequest(query="Explain metformin.", stream=True),
            principal=principal,
        )
    ]
    assert len(no_fb_events) == 1
    assert no_fb_events[0].event == "error"
    assert no_fb_events[0].data["message"] == "Streaming response failed"

    # 3. Mid-stream ProviderNotReadyError -> emits error, never mixes mock deltas
    mid_fail_llm = _PrimaryFailingLLM(
        stream_chunks=("Real partial ",),
        stream_exc=ProviderNotReadyError("upstream reset"),
    )
    svc_mid = ChatService(llm=mid_fail_llm, showcase_mode=True, showcase_mock_fallback=True)
    mid_events = [
        ev
        async for ev in svc_mid.stream_chat(
            ChatRequest(query="Explain metformin.", stream=True),
            principal=principal,
        )
    ]
    assert [e.event for e in mid_events] == ["meta", "safety", "delta", "error"]
    assert mid_events[0].data["backend_mode"] == "hf_router"
    assert mid_events[2].data["text"] == "Real partial "
    assert "interrupted" in str(mid_events[3].data["message"])

    # 4. Empty stream without error -> still emits meta + safety before citations + done
    empty_llm = _PrimaryFailingLLM(stream_chunks=(), stream_exc=None)
    svc_empty = ChatService(llm=empty_llm, showcase_mode=True, showcase_mock_fallback=True)
    empty_events = [
        ev
        async for ev in svc_empty.stream_chat(
            ChatRequest(query="Explain metformin.", stream=True),
            principal=principal,
        )
    ]
    assert [e.event for e in empty_events] == ["meta", "safety", "citations", "done"]


@pytest.mark.asyncio
async def test_document_and_term_service_showcase_phi_guards() -> None:
    doc_service = DocumentService(
        upload_config=UploadConfig(max_bytes=1_048_576, max_text_chars=20_000),
        ocr_provider=MockDocumentOCRProvider(),
        showcase_mode=True,
    )
    with pytest.raises(UploadValidationError, match="prohibited in showcase mode"):
        await doc_service.process_upload(
            filename="phi.txt",
            data=b"Patient SSN 123-45-6789",
            declared_content_type="text/plain",
        )

    ok_doc = await doc_service.process_upload(
        filename="synthetic.txt",
        data=b"Synthetic study ALPHA-47 HbA1c 5.7%",
        declared_content_type="text/plain",
    )
    assert "ALPHA-47" in ok_doc.extracted_text

    bioner = MockBioNERProvider()
    term_svc = TermService(bioner, showcase_mode=True)
    with (
        patch.object(bioner, "extract_entities", wraps=bioner.extract_entities) as extract_spy,
        pytest.raises(ValueError, match="prohibited in showcase mode"),
    ):
        await term_svc.analyze("Contact patient@example.org about Colitis")
    extract_spy.assert_not_awaited()
