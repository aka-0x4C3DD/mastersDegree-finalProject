# SPDX-License-Identifier: Apache-2.0
"""Chat orchestration: emergency red-flag check, optional retrieval, guardrails, citations."""

from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from typing import TypedDict, Unpack

from clinicalgpt.config.settings import ChatPersistenceConfig
from clinicalgpt.providers.base import LLMProvider, ProviderNotReadyError
from clinicalgpt.providers.mocks import MockLLMProvider
from clinicalgpt.schemas.auth import UserPrincipal
from clinicalgpt.schemas.chat import ChatMessage, ChatRequest, ChatResponse, Citation, StreamEvent
from clinicalgpt.schemas.common import SafetyBanner
from clinicalgpt.schemas.medical_terms import MedicalEntity
from clinicalgpt.schemas.retrieval import RetrievalQuery, RetrievedPassage
from clinicalgpt.security.clinical_safety import (
    build_safety_banner,
    detect_obvious_phi_markers,
    verify_cited_ids,
)
from clinicalgpt.security.egress import EgressError
from clinicalgpt.security.logging import get_logger
from clinicalgpt.security.prompting import build_system_guard, wrap_untrusted_context
from clinicalgpt.security.stores import ChatStore
from clinicalgpt.services.retrieval.service import RetrievalService
from clinicalgpt.services.term_service import TermService

logger = get_logger("services.chat")

_KEYWORD_SYSTEM_PROMPT = (
    "Extract 1 to 7 de-identified biomedical search keywords from the user question. "
    "Exclude all personal identifiers, names, dates, phone numbers, and MRNs. "
    "Respond ONLY with a JSON array of short keyword strings."
)
# Reject obvious identifiers even in well-formed output. This is not a PHI classifier.
_UNSAFE_KEYWORD = re.compile(r"@|://|\b(?:mrn|dob|ssn)\b|(?:\d[ ()./-]*){5}", re.IGNORECASE)
_SIMULATED_FALLBACK_NOTICE = (
    "Live hf_router inference is temporarily unavailable; displaying clearly labelled "
    "simulated mock demonstration output."
)


def _normalize_keyword(item: object) -> str | None:
    """Validate and normalize a single candidate keyword, or return None if unsafe."""
    if not isinstance(item, str):
        return None
    keyword = " ".join(item.split())
    if (
        len(keyword) > 64
        or not any(char.isalpha() for char in keyword)
        or _UNSAFE_KEYWORD.search(keyword)
    ):
        return None
    return keyword


def _parse_keyword_json(raw: str) -> list[str]:
    """Accept only a complete, bounded keyword array. Never salvage partial output."""
    parsed = json.loads(raw)
    if not isinstance(parsed, list) or not 1 <= len(parsed) <= 7:
        return []
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in parsed:
        keyword = _normalize_keyword(item)
        if keyword is None:
            return []
        key = keyword.casefold()
        if key not in seen:
            cleaned.append(keyword)
            seen.add(key)
    return cleaned


def _resolve_chat_ids(req: ChatRequest, request_id: str | None) -> tuple[str, str]:
    """Resolve request and conversation identifiers for a chat turn."""
    return request_id or uuid.uuid4().hex, req.conversation_id or uuid.uuid4().hex


def _is_emergency_banner(safety: SafetyBanner) -> bool:
    """Return True when safety screening detected an active emergency red flag."""
    return bool(safety.is_emergency_red_flag and safety.emergency_guidance)


def _build_citations_event(
    passages: Sequence[RetrievedPassage], full_answer: str, keywords: list[str]
) -> StreamEvent:
    """Build the SSE citations payload after grounding generated output."""
    citations, unverified_ids = _ground_citations(passages, full_answer)
    data = {
        "citations": [c.model_dump(mode="json") for c in citations],
        "unverified_citation_ids": unverified_ids,
        "search_keywords": keywords,
    }
    return StreamEvent(event="citations", data=data)


def _ground_citations(
    passages: Sequence[RetrievedPassage], answer: str
) -> tuple[list[Citation], list[str]]:
    """Build provenance citations and separate verified from unverified IDs."""
    allowed_ids = [p.id for p in passages] + [p.pmid for p in passages if p.pmid]
    verified_ids, unverified_ids = verify_cited_ids(answer, allowed_ids)
    verified_set = {vid.lower() for vid in verified_ids}
    citations = [
        Citation(
            id=passage.id,
            title=passage.title,
            source_type=passage.source_type.value,
            url=passage.url,
            pmid=passage.pmid,
            doi=passage.doi,
            excerpt=passage.content[:300] if passage.content else None,
            verified=passage.id.lower() in verified_set or passage.pmid in verified_set,
        )
        for passage in passages
    ]
    return citations, unverified_ids


def _format_passages_block(passages: Sequence[RetrievedPassage]) -> str:
    """Render retrieved passages as a labeled plain-text context block."""
    return "\n\n".join(f"[{p.id}] {p.title}\n{p.content}" for p in passages)


class ChatServiceOptions(TypedDict, total=False):
    """Typed optional dependencies and runtime flags for ChatService."""

    retrieval_service: RetrievalService | None
    term_service: TermService | None
    chat_store: ChatStore | None
    persistence_config: ChatPersistenceConfig | None
    is_remote_mode: bool
    search_web_default: bool
    showcase_mode: bool
    showcase_max_tokens: int
    showcase_mock_fallback: bool
    fallback_llm: LLMProvider | None


class ChatService:
    """End-to-end safe clinical chat pipeline with opt-in retrieval and encrypted storage."""

    def __init__(self, *, llm: LLMProvider, **options: Unpack[ChatServiceOptions]) -> None:
        """Initialize the chat orchestration service with providers and safety config."""
        self._llm = llm
        self._retrieval = options.get("retrieval_service")
        self._terms = options.get("term_service")
        self._chat_store = options.get("chat_store")
        self._persistence_cfg = options.get("persistence_config") or ChatPersistenceConfig()
        self._is_remote_mode = options.get("is_remote_mode", False)
        self._search_web_default = options.get("search_web_default", False)
        self._showcase_mode = options.get("showcase_mode", False)
        self._showcase_max_tokens = options.get("showcase_max_tokens", 512)
        self._can_mock_fallback = self._showcase_mode and options.get(
            "showcase_mock_fallback", True
        )
        self._fallback_llm = options.get("fallback_llm")

    def _get_fallback_llm(self) -> LLMProvider:
        """Return the configured or default simulated MockLLMProvider for fallback."""
        return self._fallback_llm or MockLLMProvider(
            model_id="mock/clinicalgpt-llm", backend_mode="mock_fallback"
        )

    def _effective_max_tokens(self, req: ChatRequest) -> int:
        """Clamp max_tokens to showcase_max_tokens when showcase_mode is active."""
        return (
            min(req.max_tokens, self._showcase_max_tokens)
            if self._showcase_mode
            else req.max_tokens
        )

    def validate_showcase_input(self, req: ChatRequest) -> None:
        """Reject obvious PHI markers in query, context, or history in showcase mode."""
        if not self._showcase_mode:
            return
        candidates = [req.query]
        if req.document_context:
            candidates.append(req.document_context)
        candidates.extend(msg.content for msg in req.history)
        if any(detect_obvious_phi_markers(text) for text in candidates):
            raise ValueError(
                "Real patient identifiers (PHI) are prohibited in showcase mode; "
                "use synthetic data only."
            )

    async def _rewrite_keywords(self, query: str) -> list[str]:
        """Use the LLM to extract bounded, de-identified biomedical search keywords."""
        rewrite_messages = [
            ChatMessage(role="system", content=_KEYWORD_SYSTEM_PROMPT),
            ChatMessage(role="user", content=query),
        ]
        try:
            raw = await self._llm.generate(rewrite_messages, max_tokens=128, temperature=0.0)
            return _parse_keyword_json(raw)
        except Exception as exc:
            logger.warning("keyword_rewrite_failed", extra={"error_type": type(exc).__name__})
            return []

    def _can_persist(self, principal: UserPrincipal, req: ChatRequest) -> bool:
        """Return True only when opt-in, config, store, and OIDC auth allow saving."""
        return (
            self._chat_store is not None
            and req.persist
            and self._persistence_cfg.enabled
            and self._chat_store.is_persistent
            and principal.auth_method == "oidc"
        )

    def _build_messages(
        self, req: ChatRequest, passages: Sequence[RetrievedPassage]
    ) -> list[ChatMessage]:
        """Build structured system, history, wrapped context, and user messages."""
        messages: list[ChatMessage] = [ChatMessage(role="system", content=build_system_guard())]
        messages.extend(
            ChatMessage(role=hist_msg.role, content=hist_msg.content)
            for hist_msg in req.history
            if hist_msg.role in {"user", "assistant"}
        )

        user_sections: list[str] = []
        if req.document_context and req.document_context.strip():
            wrapped_doc, _ = wrap_untrusted_context(req.document_context, label="uploaded_document")
            user_sections.append(wrapped_doc)
        if passages:
            wrapped_refs, _ = wrap_untrusted_context(
                _format_passages_block(passages), label="medical_literature"
            )
            user_sections.append(wrapped_refs)
        user_sections.append(req.query.strip())

        messages.append(ChatMessage(role="user", content="\n\n".join(user_sections)))
        return messages

    def _persist_turn(
        self, principal: UserPrincipal, req: ChatRequest, conversation_id: str, answer: str
    ) -> bool:
        """Persist the completed user/assistant turn when persistence is permitted."""
        if not self._can_persist(principal, req) or self._chat_store is None:
            return False
        # Client history is bounded model context and can include unsaved turns.
        turn = [
            ChatMessage(role="user", content=req.query),
            ChatMessage(role="assistant", content=answer),
        ]
        title = " ".join(req.query.split())[:80] or "Conversation"
        self._chat_store.save_conversation(
            user_id=principal.user_id,
            conversation_id=conversation_id,
            title=title,
            messages=turn,
            append=True,
            retention_days=self._persistence_cfg.retention_days,
            max_conversations=self._persistence_cfg.max_conversations_per_user,
        )
        return True

    async def _prepare_context(
        self, req: ChatRequest
    ) -> tuple[list[str], list[RetrievedPassage], list[str]]:
        """Optionally rewrite query keywords and retrieve supporting literature passages."""
        should_search = (
            req.search_web if "search_web" in req.model_fields_set else self._search_web_default
        )
        if not should_search or self._retrieval is None:
            return [], [], []
        keywords = await self._rewrite_keywords(req.query)
        if not keywords:
            return [], [], ["Web search skipped because search keywords could not be validated."]
        try:
            passages = await self._retrieval.retrieve(
                RetrievalQuery(keywords=keywords, max_results=5)
            )
        except (ProviderNotReadyError, EgressError) as exc:
            if not self._can_mock_fallback:
                raise
            logger.warning("showcase_retrieval_degraded", extra={"error_type": type(exc).__name__})
            notice = (
                "Medical literature retrieval is temporarily unavailable; "
                "answering without external citations."
            )
            return [], [], [notice]
        return keywords, passages, []

    async def _extract_optional_terms(self, query: str) -> tuple[list[MedicalEntity], list[str]]:
        """Extract medical entities when configured, degrading gracefully if unavailable."""
        if self._terms is None:
            return [], []
        try:
            return await self._terms.extract_entities(query), []
        except ProviderNotReadyError:
            logger.info("optional_bioner_unavailable")
            return [], [
                "Medical term extraction unavailable (optional [local-torch] extra not installed)."
            ]

    def _build_emergency_chat_response(
        self,
        req: ChatRequest,
        principal: UserPrincipal,
        safety: SafetyBanner,
        meta: tuple[str, str, float],
    ) -> ChatResponse:
        """Build immediate non-streaming ChatResponse for emergency red-flag queries."""
        rid, conversation_id, started = meta
        answer = safety.emergency_guidance or ""
        persisted = self._persist_turn(principal, req, conversation_id, answer)
        return ChatResponse(
            request_id=rid,
            conversation_id=conversation_id,
            answer=answer,
            model_id=self._llm.model_id,
            backend_mode=self._llm.backend_mode,
            safety=safety,
            persisted=persisted,
            latency_ms=int((time.monotonic() - started) * 1000),
        )

    def _opening_events(
        self,
        meta_ids: tuple[str, str],
        safety: SafetyBanner,
        *,
        model_id: str | None = None,
        backend_mode: str | None = None,
    ) -> tuple[StreamEvent, StreamEvent]:
        """Construct the opening meta and safety SSE events."""
        rid, conversation_id = meta_ids
        meta_data = {
            "request_id": rid,
            "conversation_id": conversation_id,
            "model_id": model_id or self._llm.model_id,
            "backend_mode": backend_mode or self._llm.backend_mode,
        }
        return (
            StreamEvent(event="meta", data=meta_data),
            StreamEvent(event="safety", data=safety.model_dump(mode="json")),
        )

    async def _generate_with_fallback(
        self, messages: Sequence[ChatMessage], *, max_tokens: int, temperature: float
    ) -> tuple[str, str, str, list[str]]:
        """Generate completion via primary LLM, falling back to mock in showcase mode."""
        try:
            answer = await self._llm.generate(
                messages, max_tokens=max_tokens, temperature=temperature
            )
            return answer, self._llm.model_id, self._llm.backend_mode, []
        except ProviderNotReadyError:
            if not self._can_mock_fallback:
                raise
            logger.warning("showcase_llm_generate_fallback")
            fallback = self._get_fallback_llm()
            answer = await fallback.generate(
                messages, max_tokens=max_tokens, temperature=temperature
            )
            return answer, fallback.model_id, fallback.backend_mode, [_SIMULATED_FALLBACK_NOTICE]

    async def _stream_fallback_events(
        self,
        messages: Sequence[ChatMessage],
        req: ChatRequest,
        meta_ids: tuple[str, str],
        safety: SafetyBanner,
        parts: list[str],
    ) -> AsyncIterator[StreamEvent]:
        """Stream simulated mock completion after pre-delta primary provider failure."""
        fallback = self._get_fallback_llm()
        for opening in self._opening_events(
            meta_ids, safety, model_id=fallback.model_id, backend_mode=fallback.backend_mode
        ):
            yield opening
        async for delta in fallback.stream(
            messages, max_tokens=self._effective_max_tokens(req), temperature=req.temperature
        ):
            parts.append(delta)
            yield StreamEvent(event="delta", data={"text": delta})

    async def _handle_provider_not_ready(
        self,
        exc: ProviderNotReadyError,
        *,
        meta_emitted: bool,
        context: tuple[ChatRequest, Sequence[ChatMessage], tuple[str, str], SafetyBanner],
        buffers: tuple[list[str], list[str]],
    ) -> AsyncIterator[StreamEvent]:
        """Fallback to simulated mock streaming before first delta or emit SSE error."""
        req, messages, meta_ids, safety = context
        parts, fallback_warnings = buffers
        if not meta_emitted and self._can_mock_fallback:
            logger.warning("showcase_llm_stream_fallback")
            fallback_warnings.append(_SIMULATED_FALLBACK_NOTICE)
            async for event in self._stream_fallback_events(messages, req, meta_ids, safety, parts):
                yield event
            return
        logger.error("chat_stream_failed", extra={"error_type": type(exc).__name__})
        message = (
            "Streaming response interrupted; partial output may be incomplete."
            if meta_emitted
            else "Streaming response failed"
        )
        yield StreamEvent(event="error", data={"code": "provider_error", "message": message})

    async def _iter_primary_llm_stream(
        self,
        context: tuple[ChatRequest, Sequence[ChatMessage], tuple[str, str], SafetyBanner],
        parts: list[str],
        emitted_flag: list[bool],
    ) -> AsyncIterator[StreamEvent]:
        """Yield primary LLM opening events and deltas, recording whether meta was emitted."""
        req, messages, meta_ids, safety = context
        async for delta in self._llm.stream(
            messages, max_tokens=self._effective_max_tokens(req), temperature=req.temperature
        ):
            if not emitted_flag[0]:
                for opening in self._opening_events(meta_ids, safety):
                    yield opening
                emitted_flag[0] = True
            parts.append(delta)
            yield StreamEvent(event="delta", data={"text": delta})
        if not emitted_flag[0]:
            for opening in self._opening_events(meta_ids, safety):
                yield opening

    async def _stream_llm_deltas(
        self,
        req: ChatRequest,
        messages: Sequence[ChatMessage],
        *,
        meta_ids: tuple[str, str],
        safety: SafetyBanner,
        parts: list[str],
        fallback_warnings: list[str],
    ) -> AsyncIterator[StreamEvent]:
        """Stream LLM deltas (deferring meta until first delta) with pre-delta fallback."""
        context = (req, messages, meta_ids, safety)
        emitted_flag = [False]
        try:
            async for event in self._iter_primary_llm_stream(context, parts, emitted_flag):
                yield event
        except ProviderNotReadyError as exc:
            async for event in self._handle_provider_not_ready(
                exc,
                meta_emitted=emitted_flag[0],
                context=context,
                buffers=(parts, fallback_warnings),
            ):
                yield event
        except Exception as exc:
            logger.error("chat_stream_failed", extra={"error_type": type(exc).__name__})
            err_data = {"code": "provider_error", "message": "Streaming response failed"}
            yield StreamEvent(event="error", data=err_data)

    async def _build_done_event(
        self,
        req: ChatRequest,
        principal: UserPrincipal,
        meta: tuple[str, float],
        completion: tuple[str, list[str]],
    ) -> StreamEvent:
        """Extract optional terms, persist turn if enabled, and return final SSE done event."""
        conversation_id, started = meta
        full_answer, prior_warnings = completion
        medical_terms, capability_warnings = await self._extract_optional_terms(req.query)
        persisted = self._persist_turn(principal, req, conversation_id, full_answer)
        data = {
            "persisted": persisted,
            "latency_ms": int((time.monotonic() - started) * 1000),
            "medical_terms": [t.model_dump(mode="json") for t in medical_terms],
            "capability_warnings": prior_warnings + capability_warnings,
        }
        return StreamEvent(event="done", data=data)

    async def handle_chat(
        self, req: ChatRequest, *, principal: UserPrincipal, request_id: str | None = None
    ) -> ChatResponse:
        """Execute a complete non-streaming chat turn with safety and citation checks."""
        self.validate_showcase_input(req)
        started = time.monotonic()
        rid, conversation_id = _resolve_chat_ids(req, request_id)
        safety = build_safety_banner(
            req.query, ocr_used=req.document_is_ocr, is_remote_mode=self._is_remote_mode
        )
        # Emergency red-flag short-circuit returns immediate guidance without waiting on RAG/LLM
        if _is_emergency_banner(safety):
            return self._build_emergency_chat_response(
                req, principal, safety, (rid, conversation_id, started)
            )

        keywords, passages, search_warnings = await self._prepare_context(req)
        messages = self._build_messages(req, passages)
        answer, model_id, backend_mode, fallback_warnings = await self._generate_with_fallback(
            messages, max_tokens=self._effective_max_tokens(req), temperature=req.temperature
        )
        citations, unverified_ids = _ground_citations(passages, answer)
        medical_terms, capability_warnings = await self._extract_optional_terms(req.query)
        persisted = self._persist_turn(principal, req, conversation_id, answer)
        return ChatResponse(
            request_id=rid,
            conversation_id=conversation_id,
            answer=answer,
            model_id=model_id,
            backend_mode=backend_mode,
            citations=citations,
            unverified_citation_ids=unverified_ids,
            medical_terms=medical_terms,
            safety=safety,
            persisted=persisted,
            search_keywords=keywords,
            capability_warnings=search_warnings + fallback_warnings + capability_warnings,
            latency_ms=int((time.monotonic() - started) * 1000),
        )

    async def stream_chat(
        self, req: ChatRequest, *, principal: UserPrincipal, request_id: str | None = None
    ) -> AsyncIterator[StreamEvent]:
        """Yield structured SSE events for safety checks, tokens, citations, and completion."""
        self.validate_showcase_input(req)
        started = time.monotonic()
        rid, conversation_id = _resolve_chat_ids(req, request_id)
        safety = build_safety_banner(
            req.query, ocr_used=req.document_is_ocr, is_remote_mode=self._is_remote_mode
        )

        if _is_emergency_banner(safety):
            for opening in self._opening_events((rid, conversation_id), safety):
                yield opening
            answer = safety.emergency_guidance or ""
            yield StreamEvent(event="delta", data={"text": answer})
            persisted = self._persist_turn(principal, req, conversation_id, answer)
            elapsed_ms = int((time.monotonic() - started) * 1000)
            yield StreamEvent(event="done", data={"persisted": persisted, "latency_ms": elapsed_ms})
            return

        keywords, passages, search_warnings = await self._prepare_context(req)
        parts: list[str] = []
        fallback_warnings: list[str] = []
        stream_failed = False
        async for event in self._stream_llm_deltas(
            req,
            self._build_messages(req, passages),
            meta_ids=(rid, conversation_id),
            safety=safety,
            parts=parts,
            fallback_warnings=fallback_warnings,
        ):
            stream_failed = event.event == "error"
            yield event
        if stream_failed:
            return

        full_answer = "".join(parts)
        yield _build_citations_event(passages, full_answer, keywords)
        yield await self._build_done_event(
            req,
            principal,
            (conversation_id, started),
            (full_answer, search_warnings + fallback_warnings),
        )
