# SPDX-License-Identifier: Apache-2.0
"""Local OpenAI-compatible LLM adapter reusing structured messages and retries."""

from __future__ import annotations

import openai

from clinicalgpt.providers.hf_router.llm import HFRouterLLMProvider


class LocalOpenAILLMProvider(HFRouterLLMProvider):
    """Mode B LLM provider backed by local vllm / llama-server / SGLang."""

    def __init__(
        self,
        *,
        client: openai.AsyncOpenAI,
        model_id: str,
        owns_client: bool = True,
        max_attempts: int = 2,
    ) -> None:
        """Initialize the local OpenAI-compatible LLM provider."""
        super().__init__(
            client=client,
            model_id=model_id,
            backend_mode="local_openai",
            owns_client=owns_client,
            max_attempts=max_attempts,
        )
