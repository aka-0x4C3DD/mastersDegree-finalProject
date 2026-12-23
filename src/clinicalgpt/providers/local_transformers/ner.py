# SPDX-License-Identifier: Apache-2.0
"""Lazy local BioNER provider backed by pinned safetensors token-classification pipelines."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any

from clinicalgpt.config.defaults import ModelEntry
from clinicalgpt.providers.base import ProviderHealth, ProviderNotReadyError
from clinicalgpt.providers.local_transformers.device import detect_device
from clinicalgpt.providers.local_transformers.runtime import (
    build_safe_load_kwargs,
    build_tokenizer_kwargs,
    is_local_torch_installed,
    require_local_torch,
    validate_model_entry,
)
from clinicalgpt.schemas.medical_terms import MedicalEntity


class LocalBioNERProvider:
    """Runs one or more pinned OpenMed / biomedical token-classification models locally."""

    def __init__(
        self,
        *,
        entries: Sequence[ModelEntry],
        hf_token: str | None = None,
        provider_id: str = "local_transformers_bioner",
    ) -> None:
        """Initialize the lazy local BioNER provider with validated model entries."""
        if not entries:
            raise ValueError("At least one BioNER ModelEntry is required")
        self._entries = [validate_model_entry(entry) for entry in entries]
        self._hf_token = hf_token
        self._provider_id = provider_id
        self._pipelines: list[tuple[ModelEntry, Any]] = []
        self._device_info = detect_device()

    @property
    def provider_id(self) -> str:
        """Return the identifier for this local BioNER provider."""
        return self._provider_id

    def _ensure_loaded(self) -> list[tuple[ModelEntry, Any]]:
        """Lazily load all configured token-classification pipelines together."""
        require_local_torch()
        if self._pipelines:
            return self._pipelines

        from transformers import (
            AutoModelForTokenClassification,
            AutoTokenizer,
            pipeline,
        )

        device_arg: int | str = (
            0 if self._device_info.device == "cuda" else self._device_info.device
        )
        # Publish the full set together so an interrupted load can be retried.
        pipelines: list[tuple[ModelEntry, Any]] = []
        for entry in self._entries:
            tok_kwargs = build_tokenizer_kwargs(entry, hf_token=self._hf_token)
            tok_kwargs.pop("revision", None)
            tok_kwargs.pop("trust_remote_code", None)
            model_kwargs = build_safe_load_kwargs(
                entry,
                hf_token=self._hf_token,
                device_map=None,
                low_cpu_mem_usage=self._device_info.low_cpu_mem_usage,
            )
            model_kwargs.pop("revision", None)
            model_kwargs.pop("trust_remote_code", None)
            model_kwargs.pop("use_safetensors", None)
            tokenizer = AutoTokenizer.from_pretrained(
                entry.repo_id,
                revision=entry.revision,
                trust_remote_code=False,
                **tok_kwargs,
            )
            model = AutoModelForTokenClassification.from_pretrained(
                entry.repo_id,
                revision=entry.revision,
                trust_remote_code=False,
                use_safetensors=True,
                **model_kwargs,
            )
            ner_pipe = pipeline(
                "token-classification",
                model=model,
                tokenizer=tokenizer,
                aggregation_strategy="simple",
                device=device_arg,
            )
            pipelines.append((entry, ner_pipe))
        self._pipelines = pipelines
        return self._pipelines

    def _extract_sync(self, text: str) -> list[MedicalEntity]:
        """Run all loaded BioNER pipelines synchronously and collect entities."""
        entities: list[MedicalEntity] = []
        for entry, ner_pipe in self._ensure_loaded():
            raw_items = ner_pipe(text)
            for item in raw_items:
                word = str(item.get("word", "")).strip()
                label = str(item.get("entity_group") or item.get("entity") or "ENTITY")
                start = int(item.get("start", 0))
                end = int(item.get("end", start + len(word)))
                score = max(0.0, min(1.0, float(item.get("score", 0.0))))
                if word and end >= start:
                    entities.append(
                        MedicalEntity(
                            text=word[:256],
                            label=label[:64],
                            start=max(0, start),
                            end=max(0, end),
                            score=score,
                            source=entry.repo_id,
                        )
                    )
        return entities

    async def extract_entities(self, text: str) -> list[MedicalEntity]:
        """Extract biomedical named entities on a worker thread."""
        if not text.strip():
            return []
        try:
            return await asyncio.to_thread(self._extract_sync, text)
        except ProviderNotReadyError:
            raise
        except Exception as exc:
            raise ProviderNotReadyError("Local BioNER extraction failed") from exc

    async def health(self) -> ProviderHealth:
        """Report local BioNER readiness based on the local-torch extra."""
        installed = is_local_torch_installed()
        return ProviderHealth(
            provider_id=self._provider_id,
            role="bioner",
            ready=installed,
            model_id=",".join(e.repo_id for e in self._entries),
            mode="local_transformers",
            detail=None if installed else "missing_local_torch_extra",
            extra={"revisions": {e.repo_id: e.revision for e in self._entries}},
        )

    async def aclose(self) -> None:
        """Clear cached BioNER pipelines from memory."""
        self._pipelines.clear()
