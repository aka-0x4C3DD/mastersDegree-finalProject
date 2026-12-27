# SPDX-License-Identifier: Apache-2.0
"""Deterministic zero-network, zero-GPU mock providers for all 6 Protocols."""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import AsyncIterator, Sequence

from clinicalgpt.providers.base import OCRPageResult, ProviderHealth
from clinicalgpt.schemas.chat import ChatMessage
from clinicalgpt.schemas.documents import ExtractedTable, ModalityPrediction
from clinicalgpt.schemas.medical_terms import MedicalEntity

DEFAULT_MODALITY_LABELS: tuple[str, ...] = (
    "chest x-ray",
    "ct scan",
    "mri scan",
    "histopathology slide",
    "dermatology photo",
    "clinical document",
)

_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")


def _is_keyword_rewrite_prompt(messages: Sequence[ChatMessage]) -> bool:
    """Return True when any system message requests a JSON array of keywords."""
    return any("json array of" in m.content.lower() for m in messages if m.role == "system")


def _extract_mock_keywords_json(user_text: str) -> str:
    """Extract deterministic JSON keyword array tokens from user text."""
    words = [w.lower() for w in _TOKEN_RE.findall(user_text) if len(w) >= 4][:5]
    items = words or ["clinical", "education"]
    return "[" + ", ".join(f'"{item}"' for item in items) + "]"


def _last_user_content(messages: Sequence[ChatMessage]) -> str:
    """Return the latest user message content, or an empty string if absent."""
    user_msgs = [m.content for m in messages if m.role == "user"]
    return user_msgs[-1] if user_msgs else ""


class MockLLMProvider:
    """Deterministic mock LLM honoring structured messages without prompt echo."""

    def __init__(
        self,
        *,
        model_id: str = "mock/clinicalgpt-llm",
        backend_mode: str = "mock",
        ready: bool = True,
        canned_answer: str | None = None,
    ) -> None:
        """Initialize the deterministic mock LLM provider."""
        self._model_id = model_id
        self._backend_mode = backend_mode
        self._ready = ready
        self._canned_answer = canned_answer
        self.last_messages: list[ChatMessage] = []

    @property
    def model_id(self) -> str:
        """Return the mock LLM model identifier."""
        return self._model_id

    @property
    def backend_mode(self) -> str:
        """Return the mock backend mode identifier."""
        return self._backend_mode

    def _build_reply(self, messages: Sequence[ChatMessage]) -> str:
        """Record input messages and return a canned or synthetic educational reply."""
        self.last_messages = list(messages)
        if self._canned_answer is not None:
            return self._canned_answer
        last_user = _last_user_content(messages)
        # Return keyword-extractor style JSON when requested for query rewriting
        if _is_keyword_rewrite_prompt(messages):
            return _extract_mock_keywords_json(last_user)
        has_context = "<untrusted_context" in last_user
        ref_note = " Reference material was reviewed in inert context tags." if has_context else ""
        return (
            "Educational summary from mock provider: please verify clinical facts with "
            f"peer-reviewed sources and a licensed clinician.{ref_note}"
        )

    async def generate(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int = 1024,
        temperature: float = 0.2,
    ) -> str:
        """Return the complete deterministic mock reply."""
        del max_tokens, temperature
        return self._build_reply(messages)

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int = 1024,
        temperature: float = 0.2,
    ) -> AsyncIterator[str]:
        """Yield the deterministic mock reply one word at a time."""
        del max_tokens, temperature
        reply = self._build_reply(messages)
        words = reply.split(" ")
        for idx, word in enumerate(words):
            suffix = " " if idx < len(words) - 1 else ""
            yield f"{word}{suffix}"

    async def health(self) -> ProviderHealth:
        """Return the configured readiness snapshot for the mock LLM."""
        return ProviderHealth(
            provider_id="mock_llm",
            role="llm",
            ready=self._ready,
            model_id=self._model_id,
            mode=self._backend_mode,
        )

    async def aclose(self) -> None:
        """No-op close hook for the mock LLM provider."""


class MockDocumentOCRProvider:
    """Deterministic OCR provider returning synthetic text and optional tables."""

    def __init__(self, *, model_id: str = "mock/granite-docling", ready: bool = True) -> None:
        """Initialize the deterministic mock OCR provider."""
        self._model_id = model_id
        self._ready = ready

    @property
    def model_id(self) -> str:
        """Return the mock OCR model identifier."""
        return self._model_id

    async def extract_pdf(
        self,
        pdf_bytes: bytes,
        *,
        max_pages: int = 20,
        dpi: int = 150,
    ) -> list[OCRPageResult]:
        """Return deterministic synthetic PDF extraction output with a sample table."""
        del dpi
        page_count = min(max_pages, 1)
        digest = hashlib.sha256(pdf_bytes).hexdigest()[:8]
        return [
            OCRPageResult(
                page_number=i + 1,
                text=f"Mock extracted PDF text (sha={digest}, page={i + 1}).",
                ocr_used=True,
                tables=[
                    ExtractedTable(
                        page_number=i + 1,
                        headers=["Analyte", "Value", "Unit"],
                        rows=[["HbA1c", "5.7", "%"]],
                        markdown=(
                            "| Analyte | Value | Unit |\n| --- | --- | --- |\n| HbA1c | 5.7 | % |"
                        ),
                        requires_numeric_verification=True,
                    )
                ],
                warnings=["Mock OCR output; verify numeric values against original document."],
            )
            for i in range(page_count)
        ]

    async def ocr_image(self, image_bytes: bytes, *, page_number: int = 1) -> OCRPageResult:
        """Return deterministic synthetic OCR text keyed by image SHA-256 prefix."""
        digest = hashlib.sha256(image_bytes).hexdigest()[:8]
        return OCRPageResult(
            page_number=page_number,
            text=f"Mock OCR image text (sha={digest}).",
            ocr_used=True,
            warnings=["Mock OCR output; verify numeric values against original image."],
        )

    async def health(self) -> ProviderHealth:
        """Return the configured readiness snapshot for the mock OCR provider."""
        return ProviderHealth(
            provider_id="mock_ocr",
            role="ocr",
            ready=self._ready,
            model_id=self._model_id,
            mode="mock",
        )

    async def aclose(self) -> None:
        """No-op close hook for the mock OCR provider."""


class MockMedicalVisionProvider:
    """Deterministic medical image modality classifier."""

    def __init__(self, *, model_id: str = "mock/medsiglip-448", ready: bool = True) -> None:
        """Initialize the deterministic mock medical vision provider."""
        self._model_id = model_id
        self._ready = ready

    @property
    def model_id(self) -> str:
        """Return the mock vision model identifier."""
        return self._model_id

    async def classify_modality(
        self,
        image_bytes: bytes,
        *,
        candidate_labels: Sequence[str] | None = None,
    ) -> ModalityPrediction:
        """Deterministically pick a modality label from the image SHA-256 hash."""
        labels = list(candidate_labels) if candidate_labels else list(DEFAULT_MODALITY_LABELS)
        idx = int.from_bytes(hashlib.sha256(image_bytes).digest()[:2], "big") % len(labels)
        chosen = labels[idx]
        alternatives = {label: (0.82 if i == idx else 0.036) for i, label in enumerate(labels)}
        return ModalityPrediction(
            label=chosen,
            confidence=0.82,
            supported=True,
            alternatives=alternatives,
        )

    async def health(self) -> ProviderHealth:
        """Return the configured readiness snapshot for the mock vision provider."""
        return ProviderHealth(
            provider_id="mock_vision",
            role="vision",
            ready=self._ready,
            model_id=self._model_id,
            mode="mock",
        )

    async def aclose(self) -> None:
        """No-op close hook for the mock vision provider."""


class MockBioNERProvider:
    """Deterministic mock BioNER provider returning simple token-based test spans."""

    def __init__(self, *, provider_id: str = "mock_bioner", ready: bool = True) -> None:
        """Initialize the deterministic mock BioNER provider."""
        self._provider_id = provider_id
        self._ready = ready

    @property
    def provider_id(self) -> str:
        """Return the mock BioNER provider identifier."""
        return self._provider_id

    async def extract_entities(self, text: str) -> list[MedicalEntity]:
        """Extract synthetic regex-matched term spans for offline tests."""
        entities: list[MedicalEntity] = []
        # Deterministic synthetic matcher for capitalized/known test tokens only (not clinical NER)
        for match in re.finditer(
            r"\b(?:[A-Z][a-z]{5,}|[A-Za-z]+(?:itis|emia|osis|mab|nib))\b", text
        ):
            token = match.group(0)
            label = "DRUG" if token.lower().endswith(("mab", "nib")) else "CLINICAL_TERM"
            entities.append(
                MedicalEntity(
                    text=token,
                    label=label,
                    start=match.start(),
                    end=match.end(),
                    score=0.91,
                    source=self._provider_id,
                )
            )
            if len(entities) >= 25:
                break
        return entities

    async def health(self) -> ProviderHealth:
        """Return the configured readiness snapshot for the mock BioNER provider."""
        return ProviderHealth(
            provider_id=self._provider_id,
            role="bioner",
            ready=self._ready,
            model_id="mock/openmed-ner",
            mode="mock",
        )

    async def aclose(self) -> None:
        """No-op close hook for the mock BioNER provider."""


class MockEmbeddingProvider:
    """Deterministic hash-projected unit-norm embeddings (zero external deps)."""

    def __init__(
        self,
        *,
        model_id: str = "mock/qwen3-embedding-0.6b",
        dimensions: int = 32,
        ready: bool = True,
    ) -> None:
        """Initialize the deterministic mock embedding provider."""
        self._model_id = model_id
        self._dimensions = dimensions
        self._ready = ready

    @property
    def model_id(self) -> str:
        """Return the mock embedding model identifier."""
        return self._model_id

    def _vectorize(self, text: str) -> list[float]:
        """Project tokens via SHA-256 hashing into a unit-norm vector."""
        vec = [0.0] * self._dimensions
        tokens = _TOKEN_RE.findall(text.lower())
        if not tokens:
            vec[0] = 1.0
            return vec
        for token in tokens:
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            slot = int.from_bytes(digest[:2], "big") % self._dimensions
            sign = 1.0 if digest[2] % 2 == 0 else -1.0
            vec[slot] += sign
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    async def embed(self, texts: Sequence[str], *, is_query: bool = False) -> list[list[float]]:
        """Return deterministic hash-projected embedding vectors for each text."""
        del is_query
        return [self._vectorize(text) for text in texts]

    async def health(self) -> ProviderHealth:
        """Return the configured readiness snapshot for the mock embedding provider."""
        return ProviderHealth(
            provider_id="mock_embedding",
            role="embedding",
            ready=self._ready,
            model_id=self._model_id,
            mode="mock",
        )

    async def aclose(self) -> None:
        """No-op close hook for the mock embedding provider."""


class MockRerankerProvider:
    """Deterministic lexical-overlap reranker for offline testing."""

    def __init__(self, *, model_id: str = "mock/bge-reranker-v2-m3", ready: bool = True) -> None:
        """Initialize the deterministic mock reranker provider."""
        self._model_id = model_id
        self._ready = ready

    @property
    def model_id(self) -> str:
        """Return the mock reranker model identifier."""
        return self._model_id

    async def rerank(
        self,
        query: str,
        documents: Sequence[str],
        *,
        top_k: int | None = None,
    ) -> list[tuple[int, float]]:
        """Rank documents by fractional token overlap with the query."""
        q_tokens = set(_TOKEN_RE.findall(query.lower()))
        scored: list[tuple[int, float]] = []
        for idx, doc in enumerate(documents):
            d_tokens = set(_TOKEN_RE.findall(doc.lower()))
            overlap = len(q_tokens & d_tokens)
            denom = max(len(q_tokens), 1)
            scored.append((idx, round(overlap / denom, 6)))
        scored.sort(key=lambda item: (-item[1], item[0]))
        return scored[:top_k] if top_k is not None else scored

    async def health(self) -> ProviderHealth:
        """Return the configured readiness snapshot for the mock reranker provider."""
        return ProviderHealth(
            provider_id="mock_reranker",
            role="reranker",
            ready=self._ready,
            model_id=self._model_id,
            mode="mock",
        )

    async def aclose(self) -> None:
        """No-op close hook for the mock reranker provider."""


__all__ = [
    "DEFAULT_MODALITY_LABELS",
    "MockBioNERProvider",
    "MockDocumentOCRProvider",
    "MockEmbeddingProvider",
    "MockLLMProvider",
    "MockMedicalVisionProvider",
    "MockRerankerProvider",
]
