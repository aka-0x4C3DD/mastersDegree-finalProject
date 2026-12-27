# SPDX-License-Identifier: Apache-2.0
"""Health probe and capabilities response schemas."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class LivenessResponse(BaseModel):
    """Minimal public liveness probe (zero sensitive host disclosure)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["ok"] = "ok"


class ReadinessResponse(BaseModel):
    """Readiness probe returning HTTP 503 when required providers are unready."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ready", "degraded", "not_ready"]
    providers: dict[str, bool] = Field(default_factory=dict)


class CapabilitiesResponse(BaseModel):
    """Loopback/authenticated runtime capabilities metadata."""

    model_config = ConfigDict(extra="forbid")

    version: str
    execution_mode: str
    model_profile: str
    auth_mode: str
    persistence_enabled: bool
    search_web_default: bool
    phi_safe_local: bool
    showcase_mode: bool = False
    simulated_fallback: bool = False
    roles_available: list[str] = Field(default_factory=list)
    provider_status: dict[str, dict[str, object]] = Field(default_factory=dict)
