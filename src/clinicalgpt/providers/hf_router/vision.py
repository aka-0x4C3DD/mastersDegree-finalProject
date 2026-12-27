# SPDX-License-Identifier: Apache-2.0
"""HF Inference Providers adapters for BioNER and zero-shot medical vision."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from huggingface_hub import AsyncInferenceClient

from clinicalgpt.providers.base import ProviderHealth, ProviderNotReadyError
from clinicalgpt.providers.hf_router.client import retry_async
from clinicalgpt.providers.mocks import DEFAULT_MODALITY_LABELS
from clinicalgpt.schemas.documents import ModalityPrediction
from clinicalgpt.schemas.medical_terms import MedicalEntity
from clinicalgpt.security.logging import get_logger

logger = get_logger("providers.hf_router.vision")


def _normalize_hf_ner_item(item: object, source: str) -> MedicalEntity | None:
    """Convert a remote token-classification item into a MedicalEntity when valid."""
    word = str(getattr(item, "word", "") or "").strip()
    label = str(getattr(item, "entity_group", None) or getattr(item, "entity", "ENTITY"))
    start = int(getattr(item, "start", 0) or 0)
    end = int(getattr(item, "end", start + len(word)) or start)
    score = max(0.0, min(1.0, float(getattr(item, "score", 0.0) or 0.0)))
    if not (word and end >= start):
        return None
    return MedicalEntity(
        text=word[:256],
        label=label[:64],
        start=max(0, start),
        end=max(0, end),
        score=score,
        source=source,
    )


class HFRouterBioNERProvider:
    """BioNER adapter backed by huggingface_hub.AsyncInferenceClient.token_classification."""

    def __init__(
        self,
        *,
        client: AsyncInferenceClient,
        model_id: str,
        provider_id: str = "hf_inference_bioner",
        owns_client: bool = False,
        max_attempts: int = 3,
    ) -> None:
        """Initialize the HF Inference BioNER adapter."""
        self._client = client
        self._model_id = model_id
        self._provider_id = provider_id
        self._owns_client = owns_client
        self._max_attempts = max_attempts

    @property
    def provider_id(self) -> str:
        """Return the identifier reported on extracted entities and health checks."""
        return self._provider_id

    async def extract_entities(self, text: str) -> list[MedicalEntity]:
        """Run remote token classification and map spans to MedicalEntity records."""
        if not text.strip():
            return []

        async def _call() -> Any:
            """Invoke the remote token_classification endpoint."""
            return await self._client.token_classification(
                text,
                model=self._model_id,
                aggregation_strategy="simple",
            )

        try:
            raw_items = await retry_async(
                _call, max_attempts=self._max_attempts, operation_name="bioner_extract"
            )
        except Exception as exc:
            logger.error(
                "bioner_extract_failed",
                extra={"model_id": self._model_id, "error_type": type(exc).__name__},
            )
            raise ProviderNotReadyError("BioNER provider request failed") from exc

        entities: list[MedicalEntity] = []
        for item in raw_items or []:
            entity = _normalize_hf_ner_item(item, self._provider_id)
            if entity is not None:
                entities.append(entity)
        return entities

    async def health(self) -> ProviderHealth:
        """Return readiness metadata for the BioNER provider."""
        return ProviderHealth(
            provider_id=self._provider_id,
            role="bioner",
            ready=bool(self._model_id),
            model_id=self._model_id,
            mode="hf_router",
        )

    async def aclose(self) -> None:
        """Close the underlying client if owned by this provider."""
        if self._owns_client:
            await self._client.close()  # type: ignore[no-untyped-call]


class HFRouterVisionProvider:
    """Zero-shot modality classification via AsyncInferenceClient."""

    def __init__(
        self,
        *,
        client: AsyncInferenceClient,
        model_id: str,
        owns_client: bool = False,
        max_attempts: int = 3,
    ) -> None:
        """Initialize the HF Inference zero-shot medical vision adapter."""
        self._client = client
        self._model_id = model_id
        self._owns_client = owns_client
        self._max_attempts = max_attempts

    @property
    def model_id(self) -> str:
        """Return the configured vision model identifier."""
        return self._model_id

    async def classify_modality(
        self,
        image_bytes: bytes,
        *,
        candidate_labels: Sequence[str] | None = None,
    ) -> ModalityPrediction:
        """Classify image bytes against candidate medical imaging modality labels."""
        labels = list(candidate_labels) if candidate_labels else list(DEFAULT_MODALITY_LABELS)

        async def _call() -> Any:
            """Invoke the remote zero_shot_image_classification endpoint."""
            return await self._client.zero_shot_image_classification(
                image_bytes,
                candidate_labels=labels,
                model=self._model_id,
            )

        try:
            raw_items = await retry_async(
                _call, max_attempts=self._max_attempts, operation_name="vision_classify"
            )
        except Exception as exc:
            logger.error(
                "vision_classify_failed",
                extra={"model_id": self._model_id, "error_type": type(exc).__name__},
            )
            raise ProviderNotReadyError("Vision provider request failed") from exc

        if not raw_items:
            raise ProviderNotReadyError("Vision provider returned empty predictions")

        alternatives: dict[str, float] = {}
        for item in raw_items:
            label = str(getattr(item, "label", "unknown"))
            score = max(0.0, min(1.0, float(getattr(item, "score", 0.0) or 0.0)))
            alternatives[label] = score

        best_label, best_score = max(alternatives.items(), key=lambda pair: pair[1])
        return ModalityPrediction(
            label=best_label,
            confidence=best_score,
            supported=best_score >= 0.25,
            alternatives=alternatives,
        )

    async def health(self) -> ProviderHealth:
        """Return readiness metadata for the vision provider."""
        return ProviderHealth(
            provider_id="hf_inference_vision",
            role="vision",
            ready=bool(self._model_id),
            model_id=self._model_id,
            mode="hf_router",
        )

    async def aclose(self) -> None:
        """Close the underlying client if owned by this provider."""
        if self._owns_client:
            await self._client.close()  # type: ignore[no-untyped-call]
