# SPDX-License-Identifier: Apache-2.0
"""Shared base schema types and clinical safety banner models."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field


def _require_nonblank(value: str) -> str:
    """Reject empty or whitespace-only text while preserving original character offsets."""
    if not value.strip():
        raise ValueError("Text must contain a non-whitespace character")
    return value  # Preserve input offsets for entity extraction.


NonBlankText = Annotated[str, AfterValidator(_require_nonblank)]


class TimestampedModel(BaseModel):
    """Base model with UTC timestamp."""

    model_config = ConfigDict(extra="forbid")

    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class SafetyBanner(BaseModel):
    """Persistent clinical disclaimer and emergency escalation payload."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    disclaimer: str
    is_emergency_red_flag: bool = False
    red_flag_categories: list[str] = Field(default_factory=list)
    emergency_guidance: str | None = None
    requires_ocr_verification: bool = False
    ocr_verification_notice: str | None = None
    remote_mode_warning: str | None = None
