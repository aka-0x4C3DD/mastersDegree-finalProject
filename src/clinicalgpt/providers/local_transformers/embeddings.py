# SPDX-License-Identifier: Apache-2.0
"""Lazy local dense embedding provider supporting symmetric or MedCPT query/article pairs."""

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


class LocalEmbeddingProvider:
    """Mean-pooled normalized embeddings loaded strictly via pinned safetensors."""

    def __init__(
        self,
        *,
        entry: ModelEntry,
        article_entry: ModelEntry | None = None,
        hf_token: str | None = None,
    ) -> None:
        """Initialize the lazy local embedding provider with validated model entries."""
        self._query_entry = validate_model_entry(entry)
        self._article_entry = (
            validate_model_entry(article_entry) if article_entry is not None else self._query_entry
        )
        self._hf_token = hf_token
        self._loaded: dict[tuple[str, str], tuple[Any, Any]] = {}
        self._device_info = detect_device()

    @property
    def model_id(self) -> str:
        """Return the query embedding repository identifier."""
        return self._query_entry.repo_id

    def _ensure_entry_loaded(self, entry: ModelEntry) -> tuple[Any, Any]:
        """Lazily load and cache the tokenizer and safetensors model for an entry."""
        require_local_torch()
        key = (entry.repo_id, entry.revision)
        cached = self._loaded.get(key)
        if cached is not None:
            return cached

        from transformers import AutoModel, AutoTokenizer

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
        model = AutoModel.from_pretrained(
            entry.repo_id,
            revision=entry.revision,
            trust_remote_code=False,
            use_safetensors=True,
            **model_kwargs,
        )
        if self._device_info.device != "cpu":
            model = model.to(self._device_info.device)
        model.eval()
        self._loaded[key] = (tokenizer, model)
        return tokenizer, model

    def _embed_sync(self, texts: list[str], *, is_query: bool) -> list[list[float]]:
        """Compute L2-normalized mean-pooled embeddings synchronously."""
        import torch
        import torch.nn.functional as functional

        entry = self._query_entry if is_query else self._article_entry
        tokenizer, model = self._ensure_entry_loaded(entry)
        encoded = tokenizer(
            texts,
            padding=True,
            truncation=True,
            max_length=512,
            return_tensors="pt",
        )
        target_device = next(model.parameters()).device
        encoded = {k: v.to(target_device) for k, v in encoded.items()}

        with torch.inference_mode():
            outputs = model(**encoded)
            hidden = outputs.last_hidden_state
            mask = encoded["attention_mask"].unsqueeze(-1).expand(hidden.size()).float()
            pooled = (hidden * mask).sum(dim=1) / torch.clamp(mask.sum(dim=1), min=1e-9)
            normalized = functional.normalize(pooled, p=2, dim=-1)
            return [[float(v) for v in row] for row in normalized.cpu().tolist()]

    async def embed(self, texts: Sequence[str], *, is_query: bool = False) -> list[list[float]]:
        """Embed a sequence of texts on a worker thread."""
        if not texts:
            return []
        try:
            return await asyncio.to_thread(self._embed_sync, list(texts), is_query=is_query)
        except ProviderNotReadyError:
            raise
        except Exception as exc:
            raise ProviderNotReadyError("Local embedding generation failed") from exc

    async def health(self) -> ProviderHealth:
        """Report local embedding readiness based on the local-torch extra."""
        installed = is_local_torch_installed()
        return ProviderHealth(
            provider_id="local_embedding",
            role="embedding",
            ready=installed,
            model_id=self._query_entry.repo_id,
            mode="local_transformers",
            detail=None if installed else "missing_local_torch_extra",
            extra={"revision": self._query_entry.revision},
        )

    async def aclose(self) -> None:
        """Drop cached tokenizers and models from memory."""
        self._loaded.clear()
