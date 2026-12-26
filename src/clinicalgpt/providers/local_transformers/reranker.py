# SPDX-License-Identifier: Apache-2.0
"""Lazy local cross-encoder reranker backed by pinned safetensors sequence classification."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any

from clinicalgpt.config.defaults import ModelEntry
from clinicalgpt.providers.base import ProviderHealth, ProviderNotReadyError
from clinicalgpt.providers.local_transformers.device import detect_device
from clinicalgpt.providers.local_transformers.runtime import (
    is_local_torch_installed,
    load_pinned_safetensors_pair,
    require_local_torch,
    validate_model_entry,
)


class LocalRerankerProvider:
    """Cross-encoder passage reranker enforcing safetensors, SHA pin, no remote code."""

    def __init__(self, *, entry: ModelEntry, hf_token: str | None = None) -> None:
        """Initialize the lazy local cross-encoder reranker provider."""
        self._entry = validate_model_entry(entry)
        self._hf_token = hf_token
        self._tokenizer: Any = None
        self._model: Any = None
        self._device_info = detect_device()

    @property
    def model_id(self) -> str:
        """Return the configured reranker repository identifier."""
        return self._entry.repo_id

    def _ensure_loaded(self) -> tuple[Any, Any]:
        """Lazily load and cache the tokenizer and sequence-classification model."""
        require_local_torch()
        if self._tokenizer is not None and self._model is not None:
            return self._tokenizer, self._model

        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        self._tokenizer, self._model = load_pinned_safetensors_pair(
            self._entry,
            hf_token=self._hf_token,
            device_info=self._device_info,
            loader_cls=AutoTokenizer,
            model_cls=AutoModelForSequenceClassification,
        )
        return self._tokenizer, self._model

    def _rerank_sync(
        self,
        query: str,
        documents: list[str],
        top_k: int | None,
    ) -> list[tuple[int, float]]:
        """Score and sort query-document pairs synchronously on the loaded model."""
        import torch

        tokenizer, model = self._ensure_loaded()
        pairs = [[query, doc] for doc in documents]
        encoded = tokenizer(
            pairs,
            padding=True,
            truncation=True,
            max_length=512,
            return_tensors="pt",
        )
        target_device = next(model.parameters()).device
        encoded = {k: v.to(target_device) for k, v in encoded.items()}

        with torch.inference_mode():
            logits = model(**encoded).logits
            scores = logits.squeeze(-1).cpu().tolist()
        if isinstance(scores, float):
            scores = [scores]

        ranked = [(idx, float(score)) for idx, score in enumerate(scores)]
        ranked.sort(key=lambda item: (-item[1], item[0]))
        return ranked[:top_k] if top_k is not None else ranked

    async def rerank(
        self,
        query: str,
        documents: Sequence[str],
        *,
        top_k: int | None = None,
    ) -> list[tuple[int, float]]:
        """Rerank candidate documents against a query on a worker thread."""
        if not documents:
            return []
        try:
            return await asyncio.to_thread(self._rerank_sync, query, list(documents), top_k)
        except ProviderNotReadyError:
            raise
        except Exception as exc:
            raise ProviderNotReadyError("Local reranker failed") from exc

    async def health(self) -> ProviderHealth:
        """Report local reranker readiness based on the local-torch extra."""
        installed = is_local_torch_installed()
        return ProviderHealth(
            provider_id="local_reranker",
            role="reranker",
            ready=installed,
            model_id=self._entry.repo_id,
            mode="local_transformers",
            detail=None if installed else "missing_local_torch_extra",
            extra={"revision": self._entry.revision},
        )

    async def aclose(self) -> None:
        """Release references to the loaded reranker model and tokenizer."""
        self._model = None
        self._tokenizer = None
