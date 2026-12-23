# SPDX-License-Identifier: Apache-2.0
"""HF Router embedding (AsyncOpenAI) and reranker (AsyncInferenceClient) adapters."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import openai
from huggingface_hub import AsyncInferenceClient

from clinicalgpt.providers.base import ProviderHealth, ProviderNotReadyError
from clinicalgpt.providers.hf_router.client import retry_async
from clinicalgpt.security.logging import get_logger

logger = get_logger("providers.hf_router.embeddings")


class HFRouterEmbeddingProvider:
    """OpenAI-compatible embeddings provider against HF Router / Dedicated Endpoint."""

    def __init__(
        self,
        *,
        client: openai.AsyncOpenAI,
        model_id: str,
        backend_mode: str = "hf_router",
        owns_client: bool = False,
        max_attempts: int = 3,
    ) -> None:
        """Initialize the HF Router embedding adapter with client and model metadata."""
        self._client = client
        self._model_id = model_id
        self._backend_mode = backend_mode
        self._owns_client = owns_client
        self._max_attempts = max_attempts

    @property
    def model_id(self) -> str:
        """Return the configured embedding model identifier."""
        return self._model_id

    async def embed(self, texts: Sequence[str], *, is_query: bool = False) -> list[list[float]]:
        """Request dense embeddings for a batch of texts from the remote endpoint."""
        del is_query
        if not texts:
            return []
        batch = list(texts)

        async def _call() -> Any:
            """Issue the OpenAI-compatible embeddings.create API request."""
            return await self._client.embeddings.create(model=self._model_id, input=batch)

        try:
            response = await retry_async(
                _call, max_attempts=self._max_attempts, operation_name="embedding_create"
            )
        except Exception as exc:
            logger.error(
                "embedding_create_failed",
                extra={"model_id": self._model_id, "error_type": type(exc).__name__},
            )
            raise ProviderNotReadyError("Embedding provider request failed") from exc

        ordered = sorted(response.data, key=lambda item: int(item.index))
        return [[float(v) for v in item.embedding] for item in ordered]

    async def health(self) -> ProviderHealth:
        """Return readiness metadata for the embedding provider."""
        return ProviderHealth(
            provider_id=f"{self._backend_mode}_embedding",
            role="embedding",
            ready=bool(self._model_id),
            model_id=self._model_id,
            mode=self._backend_mode,
        )

    async def aclose(self) -> None:
        """Close the underlying client if owned by this provider."""
        if self._owns_client:
            await self._client.close()


class HFRouterRerankerProvider:
    """Passage similarity reranker backed by AsyncInferenceClient.sentence_similarity."""

    def __init__(
        self,
        *,
        client: AsyncInferenceClient,
        model_id: str,
        owns_client: bool = False,
        max_attempts: int = 3,
    ) -> None:
        """Initialize the HF Inference sentence-similarity reranker adapter."""
        self._client = client
        self._model_id = model_id
        self._owns_client = owns_client
        self._max_attempts = max_attempts

    @property
    def model_id(self) -> str:
        """Return the configured reranker model identifier."""
        return self._model_id

    async def rerank(
        self,
        query: str,
        documents: Sequence[str],
        *,
        top_k: int | None = None,
    ) -> list[tuple[int, float]]:
        """Score and sort documents by similarity to the query."""
        if not documents:
            return []
        docs = list(documents)

        async def _call() -> Any:
            """Invoke the remote sentence_similarity endpoint."""
            return await self._client.sentence_similarity(
                sentence=query,
                other_sentences=docs,
                model=self._model_id,
            )

        try:
            raw_scores = await retry_async(
                _call, max_attempts=self._max_attempts, operation_name="rerank"
            )
        except Exception as exc:
            logger.error(
                "rerank_failed",
                extra={"model_id": self._model_id, "error_type": type(exc).__name__},
            )
            raise ProviderNotReadyError("Reranker provider request failed") from exc

        scored = [(idx, float(score)) for idx, score in enumerate(raw_scores)]
        scored.sort(key=lambda item: (-item[1], item[0]))
        return scored[:top_k] if top_k is not None else scored

    async def health(self) -> ProviderHealth:
        """Return readiness metadata for the reranker provider."""
        return ProviderHealth(
            provider_id="hf_inference_reranker",
            role="reranker",
            ready=bool(self._model_id),
            model_id=self._model_id,
            mode="hf_router",
        )

    async def aclose(self) -> None:
        """Close the underlying client if owned by this provider."""
        if self._owns_client:
            await self._client.close()  # type: ignore[no-untyped-call]
