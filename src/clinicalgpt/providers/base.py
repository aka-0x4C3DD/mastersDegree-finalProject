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
    def model_id(self) -> str:
        """Return the identifier of the backing LLM model."""
        ...

    @property
    def backend_mode(self) -> str:
        """Return the execution backend mode name."""
        ...

    async def generate(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int = 1024,
        temperature: float = 0.2,
    ) -> str:
        """Generate a complete response from structured chat messages."""
        ...

    def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int = 1024,
        temperature: float = 0.2,
    ) -> AsyncIterator[str]:
        """Stream response text chunks from structured chat messages."""
        ...

    async def health(self) -> ProviderHealth:
        """Probe provider readiness and return safe status metadata."""
        ...

    async def aclose(self) -> None:
        """Release resources held by the LLM provider."""
        ...


@runtime_checkable
class DocumentOCRProvider(Protocol):
    """PDF/document text extraction and scanned-page VLM OCR provider."""

    @property
    def model_id(self) -> str:
        """Return the identifier of the backing OCR model."""
        ...

    async def extract_pdf(
        self,
        pdf_bytes: bytes,
        *,
        max_pages: int = 20,
        dpi: int = 150,
    ) -> list[OCRPageResult]:
        """Extract text and tables from PDF bytes with OCR fallback for scanned pages."""
        ...

    async def ocr_image(
        self,
        image_bytes: bytes,
        *,
        page_number: int = 1,
    ) -> OCRPageResult:
        """Run OCR on a single image page and return its extracted content."""
        ...

    async def health(self) -> ProviderHealth:
        """Probe provider readiness and return safe status metadata."""
        ...

    async def aclose(self) -> None:
        """Release resources held by the OCR provider."""
        ...


@runtime_checkable
class MedicalVisionProvider(Protocol):
    """Zero-shot medical image modality classification provider."""

    @property
    def model_id(self) -> str:
        """Return the identifier of the backing vision model."""
        ...

    async def classify_modality(
        self,
        image_bytes: bytes,
        *,
        candidate_labels: Sequence[str] | None = None,
    ) -> ModalityPrediction:
        """Classify the imaging modality of an uploaded medical image."""
        ...

    async def health(self) -> ProviderHealth:
        """Probe provider readiness and return safe status metadata."""
        ...

    async def aclose(self) -> None:
        """Release resources held by the vision provider."""
        ...


@runtime_checkable
class BioNERProvider(Protocol):
    """Biomedical named-entity recognition provider."""

    @property
    def provider_id(self) -> str:
        """Return the identifier of the backing BioNER provider."""
        ...

    async def extract_entities(self, text: str) -> list[MedicalEntity]:
        """Extract biomedical named entities from input text."""
        ...

    async def health(self) -> ProviderHealth:
        """Probe provider readiness and return safe status metadata."""
        ...

    async def aclose(self) -> None:
        """Release resources held by the BioNER provider."""
        ...


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Dense text embedding provider for vector retrieval."""

    @property
    def model_id(self) -> str:
        """Return the identifier of the backing embedding model."""
        ...

    async def embed(self, texts: Sequence[str], *, is_query: bool = False) -> list[list[float]]:
        """Encode input texts into dense float embedding vectors."""
        ...

    async def health(self) -> ProviderHealth:
        """Probe provider readiness and return safe status metadata."""
        ...

    async def aclose(self) -> None:
        """Release resources held by the embedding provider."""
        ...


@runtime_checkable
class RerankerProvider(Protocol):
    """Cross-encoder passage reranker provider."""

    @property
    def model_id(self) -> str:
        """Return the identifier of the backing reranker model."""
        ...

    async def rerank(
        self,
        query: str,
        documents: Sequence[str],
        *,
        top_k: int | None = None,
    ) -> list[tuple[int, float]]:
        """Score and rank candidate documents against a query."""
        ...

    async def health(self) -> ProviderHealth:
        """Probe provider readiness and return safe status metadata."""
        ...

    async def aclose(self) -> None:
        """Release resources held by the reranker provider."""
        ...
