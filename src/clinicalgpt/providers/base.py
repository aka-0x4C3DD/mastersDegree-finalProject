# SPDX-License-Identifier: Apache-2.0
"""Typed runtime Protocols for all ClinicalGPT model provider roles."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from clinicalgpt.schemas.chat import ChatMessage
from clinicalgpt.schemas.documents import ExtractedTable, ModalityPrediction
from clinicalgpt.schemas.medical_terms import MedicalEntity


class ProviderNotReadyError(RuntimeError):
    """Raised when a requested model provider cannot serve requests."""


@dataclass(frozen=True)
class ProviderHealth:
    """Safe provider readiness and metadata snapshot (never includes secrets)."""

    provider_id: str
    role: str
    ready: bool
    model_id: str
    mode: str
    detail: str | None = None
    extra: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class OCRPageResult:
    """Result of parsing or OCR-ing a single document page."""

    page_number: int
    text: str
    ocr_used: bool
    tables: list[ExtractedTable] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@runtime_checkable
class LLMProvider(Protocol):
    """Structured chat-completions LLM provider (never concatenates flat prompts)."""

    @property
    def model_id(self) -> str: ...

    @property
    def backend_mode(self) -> str: ...

    async def generate(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int = 1024,
        temperature: float = 0.2,
    ) -> str: ...

    def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int = 1024,
        temperature: float = 0.2,
    ) -> AsyncIterator[str]: ...

    async def health(self) -> ProviderHealth: ...

    async def aclose(self) -> None: ...


@runtime_checkable
class DocumentOCRProvider(Protocol):
    """PDF/document text extraction and scanned-page VLM OCR provider."""

    @property
    def model_id(self) -> str: ...

    async def extract_pdf(
        self,
        pdf_bytes: bytes,
        *,
        max_pages: int = 20,
        dpi: int = 150,
    ) -> list[OCRPageResult]: ...

    async def ocr_image(
        self,
        image_bytes: bytes,
        *,
        page_number: int = 1,
    ) -> OCRPageResult: ...

    async def health(self) -> ProviderHealth: ...

    async def aclose(self) -> None: ...


@runtime_checkable
class MedicalVisionProvider(Protocol):
    """Zero-shot medical image modality classification provider."""

    @property
    def model_id(self) -> str: ...

    async def classify_modality(
        self,
        image_bytes: bytes,
        *,
        candidate_labels: Sequence[str] | None = None,
    ) -> ModalityPrediction: ...

    async def health(self) -> ProviderHealth: ...

    async def aclose(self) -> None: ...


@runtime_checkable
class BioNERProvider(Protocol):
    """Biomedical named-entity recognition provider."""

    @property
    def provider_id(self) -> str: ...

    async def extract_entities(self, text: str) -> list[MedicalEntity]: ...

    async def health(self) -> ProviderHealth: ...

    async def aclose(self) -> None: ...


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Dense text embedding provider for vector retrieval."""

    @property
    def model_id(self) -> str: ...

    async def embed(self, texts: Sequence[str], *, is_query: bool = False) -> list[list[float]]: ...

    async def health(self) -> ProviderHealth: ...

    async def aclose(self) -> None: ...


@runtime_checkable
class RerankerProvider(Protocol):
    """Cross-encoder passage reranker provider."""

    @property
    def model_id(self) -> str: ...

    async def rerank(
        self,
        query: str,
        documents: Sequence[str],
        *,
        top_k: int | None = None,
    ) -> list[tuple[int, float]]: ...

    async def health(self) -> ProviderHealth: ...

    async def aclose(self) -> None: ...
