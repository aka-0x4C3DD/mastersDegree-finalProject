# SPDX-License-Identifier: Apache-2.0
"""Local loopback OpenAI-compatible providers (Mode B: vllm / llama-server / SGLang)."""

from __future__ import annotations

from clinicalgpt.providers.local_openai.client import build_local_openai_client
from clinicalgpt.providers.local_openai.llm import LocalOpenAILLMProvider
from clinicalgpt.providers.local_openai.vision import LocalOpenAIVisionProvider

__all__ = [
    "LocalOpenAILLMProvider",
    "LocalOpenAIVisionProvider",
    "build_local_openai_client",
]
