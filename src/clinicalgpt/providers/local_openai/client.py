# SPDX-License-Identifier: Apache-2.0
"""AsyncOpenAI client configured for local vllm / llama-server / SGLang servers."""

from __future__ import annotations

import httpx2
import openai

from clinicalgpt.providers.hf_router.client import build_openai_client


def build_local_openai_client(
    *,
    base_url: str = "http://127.0.0.1:8080/v1",
    api_key: str | None = None,
    timeout_s: float = 60.0,
    http_client: httpx2.AsyncClient | None = None,
) -> openai.AsyncOpenAI:
    """Build AsyncOpenAI pointed at a local or private-network OpenAI-compatible server."""
    return build_openai_client(
        base_url=base_url,
        api_key=api_key,
        timeout_s=timeout_s,
        require_https=False,
        http_client=http_client,
    )
