# SPDX-License-Identifier: Apache-2.0
"""Official medical API retrieval and RAG schemas."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, ValidationError


def parse_source_url(raw: str | None) -> HttpUrl | None:
    """Keep usable passages even when a provider or stored row has a broken link."""
    if not raw:
        return None
    try:
        return HttpUrl(raw)
    except ValidationError:
        return None


class SourceType(StrEnum):
    """Supported medical knowledge sources."""

    PUBMED = "pubmed"
    EUROPE_PMC = "europe_pmc"
    MEDLINEPLUS = "medlineplus"
    LOCAL_VECTOR_STORE = "local_vector_store"


class RetrievalQuery(BaseModel):
    """Sanitized, de-identified retrieval query."""

    model_config = ConfigDict(extra="forbid", strict=True)

    keywords: list[str] = Field(min_length=1, max_length=7)
    max_results: int = Field(default=5, ge=1, le=20)
    sources: list[SourceType] = Field(
        default_factory=lambda: [SourceType.PUBMED, SourceType.EUROPE_PMC, SourceType.MEDLINEPLUS]
    )


class RetrievedPassage(BaseModel):
    """Retrieved passage with provenance and optional reranker score."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=512)
    content: str = Field(min_length=1, max_length=20_000)
    source_type: SourceType
    url: HttpUrl | None = None
    pmid: str | None = Field(default=None, pattern=r"^\d{1,12}$")
    doi: str | None = Field(default=None, max_length=256)
    score: float = Field(default=0.0)
    published_year: int | None = Field(default=None, ge=1800, le=2100)
