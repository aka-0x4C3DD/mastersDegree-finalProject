# SPDX-License-Identifier: Apache-2.0
"""Local OpenAI-compatible multimodal image OCR/captioning adapter."""

from __future__ import annotations

import base64
from typing import Any

import openai

from clinicalgpt.providers.base import OCRPageResult, ProviderHealth, ProviderNotReadyError
from clinicalgpt.providers.hf_router.client import retry_async
from clinicalgpt.security.logging import get_logger

logger = get_logger("providers.local_openai.vision")


class LocalOpenAIVisionProvider:
    """Sends base64 data-URI images to a local multimodal OpenAI-compatible server."""

    def __init__(
        self,
        *,
        client: openai.AsyncOpenAI,
        model_id: str,
        owns_client: bool = False,
        max_attempts: int = 2,
    ) -> None:
        """Initialize the local multimodal OpenAI-compatible OCR provider."""
        self._client = client
        self._model_id = model_id
        self._owns_client = owns_client
        self._max_attempts = max_attempts

    @property
    def model_id(self) -> str:
        """Return the configured vision model identifier."""
        return self._model_id

    async def ocr_image(
        self,
        image_bytes: bytes,
        *,
        page_number: int = 1,
        mime_type: str = "image/png",
    ) -> OCRPageResult:
        """Extract text from image bytes via a base64 data-URI chat completion."""
        encoded = base64.b64encode(image_bytes).decode("ascii")
        messages = [
            {
                "role": "system",
                "content": (
                    "Transcribe visible text and markdown tables accurately. Preserve all "
                    "numbers, decimal points, units, and dosages verbatim."
                ),
            },
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Extract all text from this page image."},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{mime_type};base64,{encoded}"},
                    },
                ],
            },
        ]

        async def _call() -> Any:
            """Send the multimodal OCR chat completion request."""
            return await self._client.chat.completions.create(
                model=self._model_id,
                messages=messages,  # type: ignore[arg-type]
                max_tokens=2048,
                temperature=0.0,
                stream=False,
            )

        try:
            response = await retry_async(
                _call, max_attempts=self._max_attempts, operation_name="local_vlm_ocr"
            )
        except Exception as exc:
            logger.error(
                "local_vlm_ocr_failed",
                extra={"model_id": self._model_id, "error_type": type(exc).__name__},
            )
            raise ProviderNotReadyError("Local VLM OCR request failed") from exc

        choices = getattr(response, "choices", None) or []
        text = (
            str(getattr(getattr(choices[0], "message", None), "content", "") or "")
            if choices
            else ""
        )
        return OCRPageResult(
            page_number=page_number,
            text=text.strip(),
            ocr_used=True,
            warnings=["Verify OCR-extracted numbers and dosages against the original document."],
        )

    async def health(self) -> ProviderHealth:
        """Probe the local /models endpoint and return vision readiness metadata."""
        try:
            await self._client.models.list()
            return ProviderHealth(
                provider_id="local_openai_vision",
                role="vision",
                ready=True,
                model_id=self._model_id,
                mode="local_openai",
            )
        except Exception as exc:
            return ProviderHealth(
                provider_id="local_openai_vision",
                role="vision",
                ready=False,
                model_id=self._model_id,
                mode="local_openai",
                detail=type(exc).__name__,
            )

    async def aclose(self) -> None:
        """Close the underlying client if owned by this provider."""
        if self._owns_client:
            await self._client.close()
