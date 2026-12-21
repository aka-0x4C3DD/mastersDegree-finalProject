# SPDX-License-Identifier: Apache-2.0
"""Document upload, OCR, table extraction, and image modality schemas."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from clinicalgpt.schemas.common import SafetyBanner
from clinicalgpt.schemas.medical_terms import MedicalEntity


class ExtractedTable(BaseModel):
    """Structured table extracted from a PDF/document page."""

    model_config = ConfigDict(extra="forbid")

    page_number: int = Field(ge=1)
    headers: list[str] = Field(default_factory=list)
    rows: list[list[str]] = Field(default_factory=list)
    markdown: str | None = None
    requires_numeric_verification: bool = True


class ChunkInfo(BaseModel):
    """Token-aware chunk derived from an ingested document."""

    model_config = ConfigDict(extra="forbid")

    chunk_id: str
    page_number: int | None = Field(default=None, ge=1)
    text: str
    token_estimate: int = Field(ge=0)


class ModalityPrediction(BaseModel):
    """Medical image zero-shot modality classification result."""

    model_config = ConfigDict(extra="forbid")

    label: str
    confidence: float = Field(ge=0.0, le=1.0)
    supported: bool = True
    alternatives: dict[str, float] = Field(default_factory=dict)


class DocumentMetadata(BaseModel):
    """Safe metadata about an uploaded document (original path never echoed)."""

    model_config = ConfigDict(extra="forbid")

    file_name: str = Field(max_length=255)
    mime_type: str = Field(max_length=128)
    size_bytes: int = Field(ge=0)
    page_count: int | None = Field(default=None, ge=1)
    dimensions: tuple[int, int] | None = None
    row_count: int | None = Field(default=None, ge=0)
    column_count: int | None = Field(default=None, ge=0)
    headers: list[str] = Field(default_factory=list)
    ocr_used: bool = False
    warnings: list[str] = Field(default_factory=list)


class DocumentAnalysisResponse(BaseModel):
    """Validated POST /api/v1/documents response body."""

    model_config = ConfigDict(extra="forbid")

    request_id: str
    metadata: DocumentMetadata
    extracted_text: str
    summary: str | None = None
    tables: list[ExtractedTable] = Field(default_factory=list)
    chunks: list[ChunkInfo] = Field(default_factory=list)
    modality: ModalityPrediction | None = None
    medical_terms: list[MedicalEntity] = Field(default_factory=list)
    safety: SafetyBanner
