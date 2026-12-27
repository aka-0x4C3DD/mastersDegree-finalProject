# SPDX-License-Identifier: Apache-2.0
"""Lazy local MedSigLIP zero-shot medical image modality classifier."""

from __future__ import annotations

import asyncio
import io
from collections.abc import Sequence
from typing import Any

from clinicalgpt.config.defaults import ModelEntry
from clinicalgpt.providers.base import ProviderHealth, ProviderNotReadyError
from clinicalgpt.providers.local_transformers.device import detect_device
from clinicalgpt.providers.local_transformers.runtime import (
    LazySafetensorsPair,
    require_local_torch,
    validate_model_entry,
)
from clinicalgpt.providers.mocks import DEFAULT_MODALITY_LABELS
from clinicalgpt.schemas.documents import ModalityPrediction


class LocalMedicalVisionProvider:
    """Zero-shot modality classifier backed by pinned safetensors AutoModel + AutoProcessor."""

    def __init__(self, *, entry: ModelEntry, hf_token: str | None = None) -> None:
        """Initialize the lazy local medical vision modality classifier."""
        self._pair = LazySafetensorsPair(
            entry=validate_model_entry(entry),
            hf_token=hf_token,
            device_info=detect_device(),
        )

    @property
    def model_id(self) -> str:
        """Return the configured vision repository identifier."""
        return self._pair.entry.repo_id

    def _ensure_loaded(self) -> tuple[Any, Any]:
        """Lazily load and cache the vision processor and safetensors model."""
        require_local_torch()
        from transformers import AutoModel, AutoProcessor

        return self._pair.get_or_load(AutoProcessor, AutoModel)

    def _classify_sync(
        self,
        image_bytes: bytes,
        labels: list[str],
    ) -> ModalityPrediction:
        """Run zero-shot modality classification synchronously on image bytes."""
        import torch
        from PIL import Image

        processor, model = self._ensure_loaded()
        with Image.open(io.BytesIO(image_bytes)) as img:
            rgb_image = img.convert("RGB")

        inputs = processor(text=labels, images=rgb_image, padding="max_length", return_tensors="pt")
        target_device = next(model.parameters()).device
        inputs = {k: v.to(target_device) for k, v in inputs.items()}

        with torch.inference_mode():
            outputs = model(**inputs)
            logits = outputs.logits_per_image[0]
            probs = torch.softmax(logits, dim=-1).cpu().tolist()

        alternatives = {label: round(float(p), 6) for label, p in zip(labels, probs, strict=True)}
        best_label, best_score = max(alternatives.items(), key=lambda pair: pair[1])
        return ModalityPrediction(
            label=best_label,
            confidence=best_score,
            supported=best_score >= 0.25,
            alternatives=alternatives,
        )

    async def classify_modality(
        self,
        image_bytes: bytes,
        *,
        candidate_labels: Sequence[str] | None = None,
    ) -> ModalityPrediction:
        """Classify medical image modality on a worker thread."""
        labels = list(candidate_labels) if candidate_labels else list(DEFAULT_MODALITY_LABELS)
        try:
            return await asyncio.to_thread(self._classify_sync, image_bytes, labels)
        except ProviderNotReadyError:
            raise
        except Exception as exc:
            raise ProviderNotReadyError("Local medical vision classification failed") from exc

    async def health(self) -> ProviderHealth:
        """Report local vision readiness based on the local-torch extra."""
        return self._pair.health("local_medical_vision", "vision")

    async def aclose(self) -> None:
        """Release references to the loaded vision model and processor."""
        self._pair.clear()
