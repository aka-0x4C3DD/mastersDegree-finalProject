# SPDX-License-Identifier: Apache-2.0
"""Biomedical named-entity recognition schemas."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from clinicalgpt.schemas.common import NonBlankText


class MedicalEntity(BaseModel):
    """Single extracted biomedical entity span."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=256)
    label: str = Field(min_length=1, max_length=64)
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    score: float = Field(default=1.0, ge=0.0, le=1.0)
    source: str = Field(default="bioner", max_length=64)


class TermsRequest(BaseModel):
    """Validated POST /api/v1/terms request body."""

    model_config = ConfigDict(extra="forbid", strict=True)

    text: NonBlankText = Field(min_length=1, max_length=20_000)
    include_llm_fallback: bool = False


class TermsResponse(BaseModel):
    """Validated POST /api/v1/terms response body."""

    model_config = ConfigDict(extra="forbid")

    request_id: str
    entities: list[MedicalEntity] = Field(default_factory=list)
    entity_count: int = Field(ge=0)
    provider_id: str
