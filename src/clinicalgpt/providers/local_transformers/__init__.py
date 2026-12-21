# SPDX-License-Identifier: Apache-2.0
"""Optional local transformers adapters (lazy [local-torch] imports only)."""

from clinicalgpt.providers.local_transformers.device import DeviceSelection, detect_device
from clinicalgpt.providers.local_transformers.embeddings import LocalEmbeddingProvider
from clinicalgpt.providers.local_transformers.llm import LocalTransformersLLMProvider
from clinicalgpt.providers.local_transformers.ner import LocalBioNERProvider
from clinicalgpt.providers.local_transformers.ocr_vlm import (
    LocalDocumentOCRProvider,
    extract_pdf_text_fast_path,
    render_pdf_page_png,
)
from clinicalgpt.providers.local_transformers.reranker import LocalRerankerProvider
from clinicalgpt.providers.local_transformers.runtime import (
    build_safe_load_kwargs,
    validate_model_entry,
)
from clinicalgpt.providers.local_transformers.vision import LocalMedicalVisionProvider

__all__ = [
    "DeviceSelection",
    "LocalBioNERProvider",
    "LocalDocumentOCRProvider",
    "LocalEmbeddingProvider",
    "LocalMedicalVisionProvider",
    "LocalRerankerProvider",
    "LocalTransformersLLMProvider",
    "build_safe_load_kwargs",
    "detect_device",
    "extract_pdf_text_fast_path",
    "render_pdf_page_png",
    "validate_model_entry",
]
