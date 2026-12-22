# SPDX-License-Identifier: Apache-2.0
"""Opt-in real-backend verification suite (refuses mock execution mode!).

Run manually against a live local/remote backend:
  CLINICALGPT_EXECUTION_MODE=local_openai uv run pytest -m live tests/live
"""

from __future__ import annotations

import pytest

from clinicalgpt.config.settings import AuthMode, ExecutionMode, Settings
from clinicalgpt.providers.registry import build_provider_registry
from clinicalgpt.schemas.auth import UserPrincipal
from clinicalgpt.schemas.chat import ChatMessage, ChatRequest
from clinicalgpt.schemas.retrieval import SourceType
from clinicalgpt.security.egress import SafeEgressClient
from clinicalgpt.services.chat_service import ChatService
from clinicalgpt.services.document_service import DocumentService
from clinicalgpt.services.retrieval.connectors import PubMedConnector
from conftest import make_test_pdf_bytes


def _require_non_mock_settings() -> Settings:
    settings = Settings()
    if settings.execution_mode == ExecutionMode.MOCK:
        pytest.fail(
            "tests/live refuses CLINICALGPT_EXECUTION_MODE=mock; configure a real backend first."
        )
    return settings


@pytest.mark.live
async def test_live_chat_json_multiturn_stream_and_emergency() -> None:
    settings = _require_non_mock_settings()
    registry = build_provider_registry(settings)
    svc = ChatService(
        llm=registry.llm,
        is_remote_mode=not registry.phi_safe_local,
        search_web_default=False,
    )
    principal = UserPrincipal(user_id="live-synthetic", auth_method=AuthMode.LOCAL_LOOPBACK.value)
    try:
        health = await registry.probe_health()
        assert health["llm"].ready is True, f"LLM not ready: {health['llm'].detail}"

        r1 = await svc.handle_chat(
            ChatRequest(query="In one sentence, define hypertension."),
            principal=principal,
        )
        assert r1.answer.strip()
        assert r1.safety.disclaimer

        r2 = await svc.handle_chat(
            ChatRequest(
                query="Summarize that in five words or fewer.",
                history=[
                    ChatMessage(role="user", content="In one sentence, define hypertension."),
                    ChatMessage(role="assistant", content=r1.answer),
                ],
            ),
            principal=principal,
        )
        assert r2.answer.strip()

        events = [
            ev.event
            async for ev in svc.stream_chat(
                ChatRequest(query="Give two common causes of anemia.", stream=True),
                principal=principal,
            )
        ]
        assert "delta" in events and "done" in events

        emerg = await svc.handle_chat(
            ChatRequest(query="I have crushing chest pain radiating to my left arm."),
            principal=principal,
        )
        assert emerg.safety.is_emergency_red_flag is True
    finally:
        await registry.aclose()


@pytest.mark.live
async def test_live_synthetic_document_extraction_and_citation_check() -> None:
    settings = _require_non_mock_settings()
    registry = build_provider_registry(settings)
    doc_svc = DocumentService(
        upload_config=settings.upload,
        ocr_provider=registry.ocr,
        vision_provider=registry.vision,
        term_service=None,
        is_remote_mode=not registry.phi_safe_local,
    )
    try:
        txt_resp = await doc_svc.process_upload(
            filename="synthetic_lab.txt",
            data=b"SYNTH_MARKER_2026-12-22 HbA1c 5.7% fasting glucose 94 mg/dL",
        )
        assert "SYNTH_MARKER_2026-12-22" in txt_resp.extracted_text
        assert "5.7%" in txt_resp.extracted_text

        pdf_resp = await doc_svc.process_upload(
            filename="synthetic_lab.pdf",
            data=make_test_pdf_bytes(),
        )
        assert "HbA1c" in pdf_resp.extracted_text
        assert "5.7" in pdf_resp.extracted_text
    finally:
        await registry.aclose()


@pytest.mark.live
async def test_live_pubmed_official_api_connectivity() -> None:
    settings = _require_non_mock_settings()
    api_key = (
        settings.retrieval.ncbi_api_key.get_secret_value()
        if settings.retrieval.ncbi_api_key is not None
        else None
    )
    async with SafeEgressClient(
        allowed_hosts=settings.retrieval.allowed_hosts,
        connect_timeout_s=settings.retrieval.connect_timeout_s,
        read_timeout_s=settings.retrieval.read_timeout_s,
        max_response_bytes=settings.retrieval.max_response_bytes,
    ) as egress:
        connector = PubMedConnector(
            egress,
            tool=settings.retrieval.ncbi_tool,
            email=settings.retrieval.ncbi_email,
            api_key=api_key,
        )
        passages = await connector.search(
            ["hypertension", "guidelines"],
            max_results=2,
        )
        assert len(passages) >= 1
        assert passages[0].pmid is not None
        assert passages[0].source_type == SourceType.PUBMED
