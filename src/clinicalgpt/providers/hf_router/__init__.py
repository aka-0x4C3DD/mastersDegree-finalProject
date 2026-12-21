# SPDX-License-Identifier: Apache-2.0
"""Hugging Face Router (Mode A) and Dedicated Inference Endpoint (Mode C) providers."""

from clinicalgpt.providers.hf_router.client import (
    HFRouterClients,
    build_hf_inference_client,
    build_openai_client,
    retry_async,
    validate_service_base_url,
)
from clinicalgpt.providers.hf_router.embeddings import (
    HFRouterEmbeddingProvider,
    HFRouterRerankerProvider,
)
from clinicalgpt.providers.hf_router.llm import HFRouterLLMProvider
from clinicalgpt.providers.hf_router.vision import HFRouterBioNERProvider, HFRouterVisionProvider

__all__ = [
    "HFRouterBioNERProvider",
    "HFRouterClients",
    "HFRouterEmbeddingProvider",
    "HFRouterLLMProvider",
    "HFRouterRerankerProvider",
    "HFRouterVisionProvider",
    "build_hf_inference_client",
    "build_openai_client",
    "retry_async",
    "validate_service_base_url",
]
