# SPDX-License-Identifier: Apache-2.0
"""OpenAI-compatible LLM provider for HF Router (Mode A) and Dedicated Endpoints (Mode C)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from typing import Any

import openai

from clinicalgpt.providers.base import ProviderHealth, ProviderNotReadyError
from clinicalgpt.providers.hf_router.client import retry_async
from clinicalgpt.schemas.chat import ChatMessage
from clinicalgpt.security.logging import get_logger

logger = get_logger("providers.hf_router.llm")


def messages_to_openai_payload(messages: Sequence[ChatMessage]) -> list[dict[str, str]]:
    """Convert structured ChatMessage sequence into OpenAI chat completions messages array."""
    if not messages:
        raise ValueError("messages must not be empty")
    return [{"role": msg.role, "content": msg.content} for msg in messages]


class HFRouterLLMProvider:
    """AsyncOpenAI chat-completions provider with retries, timeouts, and zero prompt echo."""

    def __init__(
        self,
        *,
        client: openai.AsyncOpenAI,
        model_id: str,
        backend_mode: str = "hf_router",
        owns_client: bool = True,
        max_attempts: int = 3,
    ) -> None:
        """Initialize the OpenAI-compatible LLM adapter with client and retry settings."""
        self._client = client
        self._model_id = model_id
        self._backend_mode = backend_mode
        self._owns_client = owns_client
        self._max_attempts = max_attempts

    @property
    def model_id(self) -> str:
        """Return the configured LLM model identifier."""
        return self._model_id

    @property
    def backend_mode(self) -> str:
        """Return the backend mode identifier for this LLM provider."""
        return self._backend_mode

    async def generate(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int = 1024,
        temperature: float = 0.2,
    ) -> str:
        """Generate a non-streaming completion from structured chat messages."""
        payload = messages_to_openai_payload(messages)

        async def _call() -> Any:
            """Send a non-streaming chat completion request."""
            return await self._client.chat.completions.create(
                model=self._model_id,
                messages=payload,  # type: ignore[arg-type]
                max_tokens=max_tokens,
                temperature=temperature,
                stream=False,
            )

        try:
            response = await retry_async(
                _call, max_attempts=self._max_attempts, operation_name="llm_generate"
            )
        except Exception as exc:
            logger.error(
                "llm_generate_failed",
                extra={"model_id": self._model_id, "error_type": type(exc).__name__},
            )
            raise ProviderNotReadyError("LLM provider request failed") from exc

        choices = getattr(response, "choices", None) or []
        if not choices or getattr(choices[0], "message", None) is None:
            raise ProviderNotReadyError("LLM provider returned empty completion choices")
        content = choices[0].message.content
        if not isinstance(content, str):
            raise ProviderNotReadyError("LLM provider returned non-text completion content")
        return content

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int = 1024,
        temperature: float = 0.2,
    ) -> AsyncIterator[str]:
        """Yield incremental text deltas from a streaming chat completion."""
        payload = messages_to_openai_payload(messages)

        async def _open_stream() -> Any:
            """Open a streaming chat completion response."""
            return await self._client.chat.completions.create(
                model=self._model_id,
                messages=payload,  # type: ignore[arg-type]
                max_tokens=max_tokens,
                temperature=temperature,
                stream=True,
            )

        try:
            stream_obj = await retry_async(
                _open_stream, max_attempts=self._max_attempts, operation_name="llm_stream"
            )
            async for chunk in stream_obj:
                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                delta = getattr(choices[0], "delta", None)
                text = getattr(delta, "content", None)
                if isinstance(text, str) and text:
                    yield text
        except Exception as exc:
            logger.error(
                "llm_stream_failed",
                extra={"model_id": self._model_id, "error_type": type(exc).__name__},
            )
            raise ProviderNotReadyError("LLM streaming request failed") from exc

    async def health(self) -> ProviderHealth:
        """Probe the /models endpoint and return LLM readiness metadata."""
        try:
            await self._client.models.list()
            return ProviderHealth(
                provider_id=f"{self._backend_mode}_llm",
                role="llm",
                ready=True,
                model_id=self._model_id,
                mode=self._backend_mode,
            )
        except Exception as exc:
            return ProviderHealth(
                provider_id=f"{self._backend_mode}_llm",
                role="llm",
                ready=False,
                model_id=self._model_id,
                mode=self._backend_mode,
                detail=type(exc).__name__,
            )

    async def aclose(self) -> None:
        """Close the underlying client if owned by this provider."""
        if self._owns_client:
            await self._client.close()
