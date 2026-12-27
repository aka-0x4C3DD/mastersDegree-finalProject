# SPDX-License-Identifier: Apache-2.0
"""Mode-driven lazy provider factory, readiness probing, and clean async shutdown."""

from __future__ import annotations

from dataclasses import dataclass, field

from huggingface_hub import AsyncInferenceClient
from openai import AsyncOpenAI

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
    showcase_simulated: bool = False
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


def build_mock_registry(
    *,
    ready: bool = True,
    phi_safe_local: bool = True,
    showcase_simulated: bool = False,
) -> ProviderRegistry:
    """Build deterministic zero-network/zero-GPU mock registry."""
    backend_mode = "mock_fallback" if showcase_simulated else "mock"
    return ProviderRegistry(
        llm=MockLLMProvider(ready=ready, backend_mode=backend_mode),
        ocr=MockDocumentOCRProvider(ready=ready),
        vision=MockMedicalVisionProvider(ready=ready),
        bioner=MockBioNERProvider(ready=ready),
        embedding=MockEmbeddingProvider(ready=ready),
        reranker=MockRerankerProvider(ready=ready),
        phi_safe_local=phi_safe_local,
        showcase_simulated=showcase_simulated,
    )


@dataclass(frozen=True)
class _ResolvedProfileEntries:
    """Validated model entries resolved from a single profile in models.toml."""

    llm: ModelEntry
    ocr: ModelEntry | None
    vision: ModelEntry | None
    embedding: ModelEntry | None
    embedding_article: ModelEntry | None
    reranker: ModelEntry | None
    ner_entries: list[ModelEntry]


def _resolve_profile_entries(settings: Settings, profile: ModelProfile) -> _ResolvedProfileEntries:
    """Extract required and optional model entries for the active profile."""
    models = profile.models
    llm_entry = models.get("llm")
    if llm_entry is None:
        raise ValueError(f"Profile {settings.model_profile!r} is missing required 'llm' entry")
    return _ResolvedProfileEntries(
        llm=llm_entry,
        ocr=models.get("ocr"),
        vision=models.get("vision"),
        embedding=models.get("embedding") or models.get("embedding_query"),
        embedding_article=models.get("embedding_article"),
        reranker=models.get("reranker"),
        ner_entries=[
            entry
            for key, entry in models.items()
            if key in {"ner_disease", "ner_pharma", "ner_general"}
        ],
    )


def _build_local_ocr(entry: ModelEntry | None, hf_token: str | None) -> DocumentOCRProvider:
    """Build local VLM OCR provider when configured, or an unready mock fallback."""
    return (
        LocalDocumentOCRProvider(entry=entry, hf_token=hf_token)
        if entry is not None
        else MockDocumentOCRProvider(ready=False)
    )


def _build_remote_vision_and_ner(
    entries: _ResolvedProfileEntries,
    hf_client: AsyncInferenceClient,
) -> tuple[MedicalVisionProvider | None, BioNERProvider]:
    """Build optional remote HF Inference vision and BioNER providers."""
    vision = (
        HFRouterVisionProvider(
            client=hf_client,
            model_id=entries.vision.repo_id,
            owns_client=False,
        )
        if entries.vision is not None
        else None
    )
    bioner: BioNERProvider = (
        HFRouterBioNERProvider(
            client=hf_client,
            model_id=entries.ner_entries[0].repo_id,
            owns_client=False,
        )
        if entries.ner_entries
        else MockBioNERProvider(ready=False)
    )
    return vision, bioner


def _build_remote_rag(
    entries: _ResolvedProfileEntries,
    openai_client: AsyncOpenAI,
    hf_client: AsyncInferenceClient,
    mode_label: str,
) -> tuple[EmbeddingProvider, RerankerProvider | None]:
    """Build remote embedding and optional reranker providers."""
    embedding: EmbeddingProvider = (
        HFRouterEmbeddingProvider(
            client=openai_client,
            model_id=_select_model_id(entries.embedding),
            backend_mode=mode_label,
            owns_client=False,
        )
        if entries.embedding is not None
        else MockEmbeddingProvider(ready=False)
    )
    reranker = (
        HFRouterRerankerProvider(
            client=hf_client,
            model_id=entries.reranker.repo_id,
            owns_client=False,
        )
        if entries.reranker is not None
        else None
    )
    return embedding, reranker


def _build_remote_hf_registry(
    settings: Settings,
    entries: _ResolvedProfileEntries,
    *,
    hf_token: str | None,
) -> ProviderRegistry:
    """Build a non-PHI remote HF Router or HF Endpoint ProviderRegistry."""
    is_endpoint = settings.execution_mode == ExecutionMode.HF_ENDPOINT
    base_url = settings.hf_endpoint_url if is_endpoint else settings.hf_router_base_url
    if not base_url:
        raise ValueError("HF_ENDPOINT execution mode requires CLINICALGPT_HF_ENDPOINT_URL")
    openai_client = build_openai_client(base_url=base_url, api_key=hf_token, require_https=True)
    hf_client = build_hf_inference_client(token=hf_token, provider="hf-inference")
    mode_label = settings.execution_mode.value
    vision, bioner = _build_remote_vision_and_ner(entries, hf_client)
    embedding, reranker = _build_remote_rag(entries, openai_client, hf_client, mode_label)
    return ProviderRegistry(
        llm=HFRouterLLMProvider(
            client=openai_client,
            model_id=_select_model_id(entries.llm),
            backend_mode=mode_label,
            owns_client=False,
        ),
        ocr=_build_local_ocr(entries.ocr, hf_token),
        vision=vision,
        bioner=bioner,
        embedding=embedding,
        reranker=reranker,
        phi_safe_local=False,
        _extra_closers=[openai_client, hf_client],
    )


def _build_local_llm(
    settings: Settings,
    entries: _ResolvedProfileEntries,
    hf_token: str | None,
) -> tuple[LLMProvider, list[object]]:
    """Build local OpenAI-compatible or embedded Transformers LLM and shared closers."""
    if settings.execution_mode == ExecutionMode.LOCAL_OPENAI:
        local_client = build_local_openai_client(
            base_url=settings.local_openai_base_url,
            api_key=_secret_str_or_none(settings.local_openai_api_key),
        )
        llm: LLMProvider = LocalOpenAILLMProvider(
            client=local_client, model_id=entries.llm.repo_id, owns_client=False
        )
        return llm, [local_client]
    return LocalTransformersLLMProvider(entry=entries.llm, hf_token=hf_token), []


def _build_local_specialists(
    entries: _ResolvedProfileEntries,
    hf_token: str | None,
) -> tuple[
    MedicalVisionProvider | None,
    BioNERProvider,
    EmbeddingProvider,
    RerankerProvider | None,
]:
    """Build optional local vision, BioNER, embedding, and reranker providers."""
    vision = (
        LocalMedicalVisionProvider(entry=entries.vision, hf_token=hf_token)
        if entries.vision is not None
        else None
    )
    bioner: BioNERProvider = (
        LocalBioNERProvider(entries=entries.ner_entries, hf_token=hf_token)
        if entries.ner_entries
        else MockBioNERProvider(ready=False)
    )
    embedding: EmbeddingProvider = (
        LocalEmbeddingProvider(
            entry=entries.embedding,
            article_entry=entries.embedding_article,
            hf_token=hf_token,
        )
        if entries.embedding is not None
        else MockEmbeddingProvider(ready=False)
    )
    reranker = (
        LocalRerankerProvider(entry=entries.reranker, hf_token=hf_token)
        if entries.reranker is not None
        else None
    )
    return vision, bioner, embedding, reranker


def _build_local_registry(
    settings: Settings,
    profile: ModelProfile,
    entries: _ResolvedProfileEntries,
    *,
    hf_token: str | None,
) -> ProviderRegistry:
    """Build a local-first Mode B ProviderRegistry (LocalOpenAI or LocalTransformers)."""
    llm, closers = _build_local_llm(settings, entries, hf_token)
    vision, bioner, embedding, reranker = _build_local_specialists(entries, hf_token)
    return ProviderRegistry(
        llm=llm,
        ocr=_build_local_ocr(entries.ocr, hf_token),
        vision=vision,
        bioner=bioner,
        embedding=embedding,
        reranker=reranker,
        phi_safe_local=profile.phi_safe_local,
        _extra_closers=closers,
    )


def build_provider_registry(settings: Settings) -> ProviderRegistry:
    """Construct mode-driven lazy ProviderRegistry from validated Settings + models.toml."""
    if settings.execution_mode == ExecutionMode.MOCK:
        return build_mock_registry()

    hf_token = _secret_str_or_none(settings.hf_token)
    if (
        settings.showcase_mode
        and settings.showcase_mock_fallback
        and settings.execution_mode == ExecutionMode.HF_ROUTER
        and hf_token is None
    ):
        return build_mock_registry(phi_safe_local=False, showcase_simulated=True)

    profile = _load_profile(settings)
    entries = _resolve_profile_entries(settings, profile)
    if settings.execution_mode in {ExecutionMode.HF_ROUTER, ExecutionMode.HF_ENDPOINT}:
        return _build_remote_hf_registry(settings, entries, hf_token=hf_token)
    return _build_local_registry(settings, profile, entries, hf_token=hf_token)
