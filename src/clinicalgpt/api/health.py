# SPDX-License-Identifier: Apache-2.0
"""Health, readiness, info, and capabilities endpoints under /api/v1/health."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response, status

from clinicalgpt import __version__
from clinicalgpt.api.deps import get_providers, get_settings_dep
from clinicalgpt.config.settings import ExecutionMode, Settings
from clinicalgpt.providers.registry import ProviderRegistry
from clinicalgpt.schemas.auth import Role
from clinicalgpt.schemas.health import CapabilitiesResponse, LivenessResponse, ReadinessResponse
from clinicalgpt.security.auth import get_current_principal

router = APIRouter(prefix="/api/v1/health", tags=["health"])


@router.get("/live", response_model=LivenessResponse)
async def health_live() -> LivenessResponse:
    """Public minimal liveness probe exposing zero host or secret details."""
    return LivenessResponse(status="ok")


@router.get("/ready", response_model=ReadinessResponse)
async def health_ready(
    response: Response,
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    providers: ProviderRegistry = Depends(get_providers),  # noqa: B008
) -> ReadinessResponse:
    """Readiness probe returning HTTP 503 when any required provider is unready."""
    health_map = await providers.probe_health()
    provider_flags = {name: item.ready for name, item in health_map.items()}
    all_ready = all(provider_flags.values()) if provider_flags else False

    if settings.showcase_mode and settings.showcase_mock_fallback:
        return ReadinessResponse(
            status="ready" if all_ready else "degraded",
            providers=provider_flags,
        )

    required_ready = (
        provider_flags.get("llm", False)
        if settings.execution_mode == ExecutionMode.HF_ROUTER
        else provider_flags.get("llm", False) and provider_flags.get("ocr", False)
    )
    if not required_ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return ReadinessResponse(status="not_ready", providers=provider_flags)
    if not all_ready:
        return ReadinessResponse(status="degraded", providers=provider_flags)
    return ReadinessResponse(status="ready", providers=provider_flags)


@router.get("/info", dependencies=[Depends(get_current_principal)])
async def health_info(
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    providers: ProviderRegistry = Depends(get_providers),  # noqa: B008
) -> dict[str, object]:
    """Loopback/authenticated runtime info (never includes secrets or tokens)."""
    return {
        "name": "ClinicalGPT",
        "version": __version__,
        "execution_mode": settings.execution_mode.value,
        "model_profile": settings.model_profile,
        "auth_mode": settings.auth_mode.value,
        "phi_safe_local": providers.phi_safe_local,
        "persistence_enabled": settings.chat_persistence.enabled,
        "search_web_default": settings.retrieval.search_web_default,
        "showcase_mode": settings.showcase_mode,
        "simulated_fallback": providers.showcase_simulated,
    }


@router.get(
    "/capabilities",
    response_model=CapabilitiesResponse,
    dependencies=[Depends(get_current_principal)],
)
async def health_capabilities(
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    providers: ProviderRegistry = Depends(get_providers),  # noqa: B008
) -> CapabilitiesResponse:
    """Loopback/authenticated provider capability summary."""
    health_map = await providers.probe_health()
    provider_status: dict[str, dict[str, object]] = {
        name: {
            "provider_id": item.provider_id,
            "role": item.role,
            "ready": item.ready,
            "model_id": item.model_id,
            "mode": item.mode,
            "detail": item.detail,
        }
        for name, item in health_map.items()
    }
    return CapabilitiesResponse(
        version=__version__,
        execution_mode=settings.execution_mode.value,
        model_profile=settings.model_profile,
        auth_mode=settings.auth_mode.value,
        persistence_enabled=settings.chat_persistence.enabled,
        search_web_default=settings.retrieval.search_web_default,
        phi_safe_local=providers.phi_safe_local,
        showcase_mode=settings.showcase_mode,
        simulated_fallback=providers.showcase_simulated,
        roles_available=[role.value for role in Role],
        provider_status=provider_status,
    )
