# SPDX-License-Identifier: Apache-2.0
"""Shared AsyncOpenAI and AsyncInferenceClient factory with retries and strict timeouts."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
import httpx2
import openai
from huggingface_hub import AsyncInferenceClient

from clinicalgpt.security.logging import get_logger

logger = get_logger("providers.hf_router")

_RETRYABLE_STATUS = frozenset({408, 429, 500, 502, 503, 504})
_RETRYABLE_TRANSPORT_ERRORS = (
    openai.APIConnectionError,
    openai.APITimeoutError,
    httpx.TransportError,
    httpx2.TransportError,
)


def _should_retry_exception(exc: Exception) -> bool:
    """Return True when an exception represents a transient retryable provider failure."""
    if isinstance(exc, openai.APIStatusError):
        return exc.status_code in _RETRYABLE_STATUS
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in _RETRYABLE_STATUS
    return isinstance(exc, _RETRYABLE_TRANSPORT_ERRORS)


def _jittered_backoff_delay(attempt: int, *, base_delay_s: float, max_delay_s: float) -> float:
    """Compute bounded exponential backoff delay with cryptographic multiplicative jitter."""
    delay = min(max_delay_s, base_delay_s * (2 ** (attempt - 1)))
    return delay + (secrets.randbelow(1000) / 1000.0) * (delay * 0.25)


def validate_service_base_url(base_url: str, *, require_https: bool = True) -> str:
    """Validate OpenAI-compatible base URL scheme and forbid embedded credentials."""
    cleaned = base_url.strip().rstrip("/")
    parts = urlsplit(cleaned)
    scheme = parts.scheme.lower()
    if not parts.hostname or parts.username is not None or parts.password is not None:
        raise ValueError("Invalid provider base URL")
    if require_https and scheme != "https":
        raise ValueError(f"Remote provider base URL must use https://, got {scheme!r}")
    if scheme not in {"http", "https"}:
        raise ValueError(f"Unsupported provider URL scheme: {scheme!r}")
    return cleaned


def build_openai_client(
    *,
    base_url: str,
    api_key: str | None,
    timeout_s: float = 30.0,
    require_https: bool = True,
    http_client: httpx2.AsyncClient | None = None,
) -> openai.AsyncOpenAI:
    """Construct AsyncOpenAI with strict timeout and retries managed by our wrapper."""
    safe_url = validate_service_base_url(base_url, require_https=require_https)
    resolved_key = api_key if (api_key and api_key.strip()) else "not-required"
    return openai.AsyncOpenAI(
        base_url=safe_url,
        api_key=resolved_key,
        timeout=httpx2.Timeout(connect=10.0, read=timeout_s, write=15.0, pool=10.0),
        max_retries=0,
        http_client=http_client,
    )


def build_hf_inference_client(
    *,
    token: str | None,
    provider: str = "hf-inference",
    timeout_s: float = 30.0,
) -> AsyncInferenceClient:
    """Construct AsyncInferenceClient ensuring token is strictly str | None (never bool)."""
    safe_token: str | None = token.strip() if isinstance(token, str) and token.strip() else None
    return AsyncInferenceClient(
        provider=provider,
        token=safe_token,
        timeout=timeout_s,
    )


async def retry_async[T](
    operation: Callable[[], Awaitable[T]],
    *,
    max_attempts: int = 3,
    base_delay_s: float = 0.25,
    max_delay_s: float = 4.0,
    operation_name: str = "provider_call",
) -> T:
    """Execute async operation with bounded exponential backoff + jitter on transient errors."""
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")
    attempt = 0
    while True:
        attempt += 1
        try:
            return await operation()
        except Exception as exc:
            if attempt == max_attempts or not _should_retry_exception(exc):
                raise
            delay = _jittered_backoff_delay(
                attempt,
                base_delay_s=base_delay_s,
                max_delay_s=max_delay_s,
            )
            logger.warning(
                "provider_retrying",
                extra={
                    "event": operation_name,
                    "error_type": type(exc).__name__,
                    "count": attempt,
                },
            )
            await asyncio.sleep(delay)


@dataclass
class HFRouterClients:
    """Container holding AsyncOpenAI + AsyncInferenceClient for clean shutdown."""

    openai_client: openai.AsyncOpenAI
    inference_client: AsyncInferenceClient

    async def aclose(self) -> None:
        """Close both the OpenAI and Hugging Face inference async clients."""
        await self.openai_client.close()
        await self.inference_client.close()  # type: ignore[no-untyped-call]
