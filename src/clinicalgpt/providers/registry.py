# SPDX-License-Identifier: Apache-2.0
"""Mode-driven lazy provider factory, readiness probing, and clean async shutdown."""

from __future__ import annotations

from dataclasses import dataclass, field

from clinicalgpt.config.defaults import ModelEntry, ModelProfile, load_models_manifest
from clinicalgpt.config.settings import ExecutionMode, Settings
from clinicalgpt.providers.base import (
    BioNERProvider,
    DocumentOCRProvider,
    EmbeddingProvider,
    LLMProvider,
    MedicalVisionProvider,
    ProviderHealth,
    RerankerProvider,
)
from clinicalgpt.providers.hf_router import (
    HFRouterBioNERProvider,
    HFRouterEmbeddingProvider,
    HFRouterLLMProvider,
    HFRouterRerankerProvider,
    HFRouterVisionProvider,
    build_hf_inference_client,
    build_openai_client,
)
from clinicalgpt.providers.local_openai import LocalOpenAILLMProvider, build_local_openai_client
from clinicalgpt.providers.local_transformers import (
    LocalBioNERProvider,
    LocalDocumentOCRProvider,
    LocalEmbeddingProvider,
    LocalMedicalVisionProvider,
    LocalRerankerProvider,
    LocalTransformersLLMProvider,
)
from clinicalgpt.providers.mocks import (
    MockBioNERProvider,
    MockDocumentOCRProvider,
    MockEmbeddingProvider,
    MockLLMProvider,
    MockMedicalVisionProvider,
    MockRerankerProvider,
)


def _secret_str_or_none(value: object) -> str | None:
    """Extract a stripped secret string or return None when absent or blank."""
    if value is None:
        return None
    getter = getattr(value, "get_secret_value", None)
    raw = getter() if callable(getter) else str(value)
    return raw.strip() if isinstance(raw, str) and raw.strip() else None


def _select_model_id(entry: ModelEntry) -> str:
    """Return the router-specific model ID when set, otherwise the repo ID."""
    return entry.router_model_id or entry.repo_id


def _load_profile(settings: Settings) -> ModelProfile:
    """Load the configured models.toml manifest and return the active profile."""
    manifest = load_models_manifest(settings.models_manifest)
    return manifest.get_profile(settings.model_profile)


@dataclass
class ProviderRegistry:
    """Holds all 6 provider roles with readiness probing and clean shutdown."""

    llm: LLMProvider
    ocr: DocumentOCRProvider
    vision: MedicalVisionProvider | None
    bioner: BioNERProvider
    embedding: EmbeddingProvider
    reranker: RerankerProvider | None
    phi_safe_local: bool = True
    _extra_closers: list[object] = field(default_factory=list)

    async def probe_health(self) -> dict[str, ProviderHealth]:
        """Probe readiness across configured providers without leaking secrets."""
        results: dict[str, ProviderHealth] = {}
        results["llm"] = await self.llm.health()
        results["ocr"] = await self.ocr.health()
        if self.vision is not None:
            results["vision"] = await self.vision.health()
        results["bioner"] = await self.bioner.health()
        results["embedding"] = await self.embedding.health()
        if self.reranker is not None:
            results["reranker"] = await self.reranker.health()
        return results

    async def aclose(self) -> None:
        """Close all providers and shared underlying clients cleanly."""
        seen: set[int] = set()
        candidates: list[object] = [
            self.llm,
            self.ocr,
            self.vision,
            self.bioner,
            self.embedding,
            self.reranker,
            *self._extra_closers,
        ]
        for obj in candidates:
            if obj is None or id(obj) in seen:
                continue
            seen.add(id(obj))
            closer = getattr(obj, "aclose", None) or getattr(obj, "close", None)
            if callable(closer):
                res = closer()
                if hasattr(res, "__await__"):
                    await res


def build_mock_registry(*, ready: bool = True) -> ProviderRegistry:
    """Build deterministic zero-network/zero-GPU mock registry."""
    return ProviderRegistry(
        llm=MockLLMProvider(ready=ready),
        ocr=MockDocumentOCRProvider(ready=ready),
        vision=MockMedicalVisionProvider(ready=ready),
        bioner=MockBioNERProvider(ready=ready),
        embedding=MockEmbeddingProvider(ready=ready),
        reranker=MockRerankerProvider(ready=ready),
        phi_safe_local=True,
    )


def build_provider_registry(settings: Settings) -> ProviderRegistry:
    """Construct mode-driven lazy ProviderRegistry from validated Settings + models.toml."""
    if settings.execution_mode == ExecutionMode.MOCK:
        return build_mock_registry()

    profile = _load_profile(settings)
    hf_token = _secret_str_or_none(settings.hf_token)
    local_api_key = _secret_str_or_none(settings.local_openai_api_key)
    models = profile.models

    llm_entry = models.get("llm")
    if llm_entry is None:
        raise ValueError(f"Profile {settings.model_profile!r} is missing required 'llm' entry")

    ocr_entry = models.get("ocr")
    vision_entry = models.get("vision")
    emb_entry = models.get("embedding") or models.get("embedding_query")
    emb_article_entry = models.get("embedding_article")
    reranker_entry = models.get("reranker")
    ner_entries = [
        entry
        for key, entry in models.items()
        if key in {"ner_disease", "ner_pharma", "ner_general"}
    ]

    closers: list[object] = []

    if settings.execution_mode in {ExecutionMode.HF_ROUTER, ExecutionMode.HF_ENDPOINT}:
        is_endpoint = settings.execution_mode == ExecutionMode.HF_ENDPOINT
        base_url = settings.hf_endpoint_url if is_endpoint else settings.hf_router_base_url
        if not base_url:
            raise ValueError("HF_ENDPOINT execution mode requires CLINICALGPT_HF_ENDPOINT_URL")
        openai_client = build_openai_client(
            base_url=base_url,
            api_key=hf_token,
            require_https=True,
        )
        hf_client = build_hf_inference_client(token=hf_token, provider="hf-inference")
        closers.extend([openai_client, hf_client])

        mode_label = settings.execution_mode.value
        llm: LLMProvider = HFRouterLLMProvider(
            client=openai_client,
            model_id=_select_model_id(llm_entry),
            backend_mode=mode_label,
            owns_client=False,
        )
        ocr: DocumentOCRProvider = (
            LocalDocumentOCRProvider(entry=ocr_entry, hf_token=hf_token)
            if ocr_entry is not None
            else MockDocumentOCRProvider(ready=False)
        )
        vision: MedicalVisionProvider | None = (
            HFRouterVisionProvider(
                client=hf_client,
                model_id=vision_entry.repo_id,
                owns_client=False,
            )
            if vision_entry is not None
            else None
        )
        bioner: BioNERProvider = (
            HFRouterBioNERProvider(
                client=hf_client,
                model_id=ner_entries[0].repo_id,
                owns_client=False,
            )
            if ner_entries
            else MockBioNERProvider(ready=False)
        )
        embedding: EmbeddingProvider = (
            HFRouterEmbeddingProvider(
                client=openai_client,
                model_id=_select_model_id(emb_entry),
                backend_mode=mode_label,
                owns_client=False,
            )
            if emb_entry is not None
            else MockEmbeddingProvider(ready=False)
        )
        reranker: RerankerProvider | None = (
            HFRouterRerankerProvider(
                client=hf_client,
                model_id=reranker_entry.repo_id,
                owns_client=False,
            )
            if reranker_entry is not None
            else None
        )
        return ProviderRegistry(
            llm=llm,
            ocr=ocr,
            vision=vision,
            bioner=bioner,
            embedding=embedding,
            reranker=reranker,
            phi_safe_local=False,
            _extra_closers=closers,
        )

    # Local modes: Mode B default (LOCAL_OPENAI) or LOCAL_TRANSFORMERS
    if settings.execution_mode == ExecutionMode.LOCAL_OPENAI:
        local_client = build_local_openai_client(
            base_url=settings.local_openai_base_url,
            api_key=local_api_key,
        )
        closers.append(local_client)
        llm = LocalOpenAILLMProvider(
            client=local_client,
            model_id=llm_entry.repo_id,
            owns_client=False,
        )
    else:
        llm = LocalTransformersLLMProvider(entry=llm_entry, hf_token=hf_token)

    ocr = (
        LocalDocumentOCRProvider(entry=ocr_entry, hf_token=hf_token)
        if ocr_entry is not None
        else MockDocumentOCRProvider(ready=False)
    )
    vision = (
        LocalMedicalVisionProvider(entry=vision_entry, hf_token=hf_token)
        if vision_entry is not None
        else None
    )
    bioner = (
        LocalBioNERProvider(entries=ner_entries, hf_token=hf_token)
        if ner_entries
        else MockBioNERProvider(ready=False)
    )
    embedding = (
        LocalEmbeddingProvider(
            entry=emb_entry,
            article_entry=emb_article_entry,
            hf_token=hf_token,
        )
        if emb_entry is not None
        else MockEmbeddingProvider(ready=False)
    )
    reranker = (
        LocalRerankerProvider(entry=reranker_entry, hf_token=hf_token)
        if reranker_entry is not None
        else None
    )

    return ProviderRegistry(
        llm=llm,
        ocr=ocr,
        vision=vision,
        bioner=bioner,
        embedding=embedding,
        reranker=reranker,
        phi_safe_local=profile.phi_safe_local,
        _extra_closers=closers,
    )
