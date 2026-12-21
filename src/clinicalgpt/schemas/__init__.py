# SPDX-License-Identifier: Apache-2.0
"""Strict Pydantic v2 API schemas."""

from clinicalgpt.schemas.auth import AuthSessionResponse, Role, UserPrincipal
from clinicalgpt.schemas.chat import (
    ChatMessage,
    ChatRequest,
    ChatResponse,
    Citation,
    ConversationDetail,
    ConversationSummary,
    StreamEvent,
)
from clinicalgpt.schemas.common import SafetyBanner, TimestampedModel
from clinicalgpt.schemas.documents import (
    ChunkInfo,
    DocumentAnalysisResponse,
    DocumentMetadata,
    ExtractedTable,
    ModalityPrediction,
)
from clinicalgpt.schemas.errors import ErrorResponse
from clinicalgpt.schemas.health import CapabilitiesResponse, LivenessResponse, ReadinessResponse
from clinicalgpt.schemas.medical_terms import MedicalEntity, TermsRequest, TermsResponse
from clinicalgpt.schemas.retrieval import RetrievalQuery, RetrievedPassage, SourceType

__all__ = [
    "AuthSessionResponse",
    "CapabilitiesResponse",
    "ChatMessage",
    "ChatRequest",
    "ChatResponse",
    "ChunkInfo",
    "Citation",
    "ConversationDetail",
    "ConversationSummary",
    "DocumentAnalysisResponse",
    "DocumentMetadata",
    "ErrorResponse",
    "ExtractedTable",
    "LivenessResponse",
    "MedicalEntity",
    "ModalityPrediction",
    "ReadinessResponse",
    "RetrievalQuery",
    "RetrievedPassage",
    "Role",
    "SafetyBanner",
    "SourceType",
    "StreamEvent",
    "TermsRequest",
    "TermsResponse",
    "TimestampedModel",
    "UserPrincipal",
]
