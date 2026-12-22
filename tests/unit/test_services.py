# SPDX-License-Identifier: Apache-2.0
"""Unit tests for TermService, DocumentService, and ChatService."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from clinicalgpt.config.settings import UploadConfig
from clinicalgpt.providers.mocks import (
    MockBioNERProvider,
    MockDocumentOCRProvider,
    MockEmbeddingProvider,
    MockLLMProvider,
    MockMedicalVisionProvider,
    MockRerankerProvider,
)
from clinicalgpt.schemas.auth import Role, UserPrincipal
from clinicalgpt.schemas.chat import ChatRequest
from clinicalgpt.schemas.medical_terms import MedicalEntity
from clinicalgpt.services.chat_service import ChatService
from clinicalgpt.services.document_service import DocumentService
from clinicalgpt.services.retrieval.service import RetrievalService
from clinicalgpt.services.retrieval.vector_store import InMemoryVectorStore
from clinicalgpt.services.term_service import TermService, deduplicate_entities


def test_deduplicate_entities_keeps_highest_score() -> None:
    ents = [
        MedicalEntity(text="Aspirin", label="drug", start=0, end=7, score=0.7),
        MedicalEntity(text="Aspirin", label="DRUG", start=0, end=7, score=0.95),
    ]
    deduped = deduplicate_entities(ents)
    assert len(deduped) == 1 and deduped[0].score == 0.95


@pytest.mark.asyncio
async def test_document_service_pdf_image_csv_and_ocr_warning(
    sample_pdf_bytes: bytes, sample_png_bytes: bytes
) -> None:
    term_service = TermService(MockBioNERProvider())
    doc_service = DocumentService(
        upload_config=UploadConfig(),
        ocr_provider=MockDocumentOCRProvider(),
        vision_provider=MockMedicalVisionProvider(),
        term_service=term_service,
    )

    pdf_res = await doc_service.process_upload(filename="note.pdf", data=sample_pdf_bytes)
    assert pdf_res.metadata.ocr_used is True
    assert pdf_res.safety.requires_ocr_verification is True
    assert pdf_res.tables

    img_res = await doc_service.process_upload(filename="scan.png", data=sample_png_bytes)
    assert img_res.modality is not None
    assert img_res.metadata.dimensions == (8, 8)

    csv_res = await doc_service.process_upload(filename="labs.csv", data=b"test,value\nHbA1c,5.7\n")
    assert csv_res.metadata.row_count == 1 and csv_res.metadata.column_count == 2


@pytest.mark.asyncio
async def test_chat_service_search_web_default_false_and_emergency_short_circuit() -> None:
    llm = MockLLMProvider(canned_answer="Answer citing [PMID:99999999] unverified.")
    retrieval = RetrievalService(
        connectors=(),
        vector_store=InMemoryVectorStore(),
        embedding_provider=MockEmbeddingProvider(),
        reranker_provider=MockRerankerProvider(),
    )
    service = ChatService(
        llm=llm, retrieval_service=retrieval, term_service=TermService(MockBioNERProvider())
    )
    principal = UserPrincipal(user_id="local", roles=frozenset({Role.READER}))

    req = ChatRequest(query="Explain metformin side effects.")
    assert req.search_web is False
    resp = await service.handle_chat(req, principal=principal)
    assert resp.search_keywords == []
    assert "99999999" in resp.unverified_citation_ids

    emerg_resp = await service.handle_chat(
        ChatRequest(query="I have severe chest pain radiating to my left arm"),
        principal=principal,
    )
    assert emerg_resp.safety.is_emergency_red_flag is True
    assert emerg_resp.safety.emergency_guidance is not None
    assert emerg_resp.answer == emerg_resp.safety.emergency_guidance


async def test_minimal_providers_handle_blank_ocr_and_blank_entities(
    sample_png_bytes: bytes,
) -> None:
    from clinicalgpt.providers.base import OCRPageResult

    term_service = TermService(MockBioNERProvider())
    assert await term_service.extract_entities("  ") == []
    entity = MedicalEntity(text="Aspirin", label="Drug", start=0, end=7)
    assert deduplicate_entities(
        [
            entity,
            entity.model_copy(update={"score": 0.1}),
            entity.model_copy(update={"text": "   "}),
        ]
    ) == [entity.model_copy(update={"label": "DRUG"})]
    provider = MockDocumentOCRProvider()
    docs = DocumentService(upload_config=UploadConfig(), ocr_provider=provider)
    with patch.object(
        provider,
        "ocr_image",
        AsyncMock(return_value=OCRPageResult(page_number=1, text="", ocr_used=True)),
    ):
        page = await docs.process_upload(filename="blank.png", data=sample_png_bytes)
    assert page.modality is None and page.chunks == [] and page.metadata.ocr_used
    chat = ChatService(llm=MockLLMProvider())
    reply = await chat.handle_chat(
        ChatRequest(query="What is a study cohort?"),
        principal=UserPrincipal(user_id="local", roles=frozenset({Role.READER})),
    )
    assert reply.medical_terms == []
