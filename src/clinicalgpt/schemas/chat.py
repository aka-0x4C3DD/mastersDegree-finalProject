# SPDX-License-Identifier: Apache-2.0
"""Chat, citation, streaming, and conversation history schemas."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl

from clinicalgpt.schemas.common import NonBlankText, SafetyBanner
from clinicalgpt.schemas.medical_terms import MedicalEntity

MessageRole = Literal["system", "user", "assistant"]


class ChatMessage(BaseModel):
    """Role-structured chat message (prevents legacy prompt-echo bugs)."""

    model_config = ConfigDict(extra="forbid")

    role: MessageRole
    content: str = Field(min_length=1, max_length=32_000)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class Citation(BaseModel):
    """Grounded citation returned alongside assistant responses."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=512)
    source_type: str = Field(min_length=1, max_length=64)
    url: HttpUrl | None = None
    pmid: str | None = Field(default=None, pattern=r"^\d{1,12}$")
    doi: str | None = Field(default=None, max_length=256)
    excerpt: str | None = Field(default=None, max_length=1000)
    verified: bool = False


class ChatRequest(BaseModel):
    """Validated POST /api/v1/chat request body."""

    model_config = ConfigDict(extra="forbid", strict=True)

    query: NonBlankText = Field(min_length=1, max_length=4000)
    conversation_id: str | None = Field(default=None, max_length=128)
    history: list[ChatMessage] = Field(default_factory=list, max_length=40)
    search_web: bool = False
    persist: bool = False
    stream: bool = False
    max_tokens: int = Field(default=1024, ge=64, le=4096)
    temperature: float = Field(default=0.2, ge=0.0, le=1.5)
    document_context: str | None = Field(default=None, max_length=20_000)
    document_is_ocr: bool = False


class ChatResponse(BaseModel):
    """Validated POST /api/v1/chat response body."""

    model_config = ConfigDict(extra="forbid")

    request_id: str
    conversation_id: str
    answer: str
    model_id: str
    backend_mode: str
    citations: list[Citation] = Field(default_factory=list)
    unverified_citation_ids: list[str] = Field(default_factory=list)
    medical_terms: list[MedicalEntity] = Field(default_factory=list)
    safety: SafetyBanner
    persisted: bool = False
    search_keywords: list[str] = Field(default_factory=list)
    capability_warnings: list[str] = Field(default_factory=list)
    latency_ms: int = Field(default=0, ge=0)


class StreamEvent(BaseModel):
    """Server-Sent Event payload for streaming chat responses."""

    model_config = ConfigDict(extra="forbid")

    event: Literal["meta", "delta", "citations", "safety", "done", "error"]
    data: dict[str, object] = Field(default_factory=dict)


class ConversationSummary(BaseModel):
    """Summary metadata for a stored encrypted conversation."""

    model_config = ConfigDict(extra="forbid")

    conversation_id: str
    title: str = Field(max_length=200)
    message_count: int = Field(ge=0)
    created_at: datetime
    updated_at: datetime
    expires_at: datetime


class ConversationDetail(BaseModel):
    """Full decrypted conversation scoped strictly to its owning user."""

    model_config = ConfigDict(extra="forbid")

    conversation_id: str
    title: str = Field(max_length=200)
    messages: list[ChatMessage] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime
    expires_at: datetime
