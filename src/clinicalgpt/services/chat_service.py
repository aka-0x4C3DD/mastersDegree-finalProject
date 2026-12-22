# SPDX-License-Identifier: Apache-2.0
"""Chat orchestration: emergency red-flag check, optional retrieval, guardrails, citations."""

from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import AsyncIterator, Sequence

from clinicalgpt.config.settings import ChatPersistenceConfig
from clinicalgpt.providers.base import LLMProvider, ProviderNotReadyError
from clinicalgpt.schemas.auth import UserPrincipal
from clinicalgpt.schemas.chat import ChatMessage, ChatRequest, ChatResponse, Citation, StreamEvent
from clinicalgpt.schemas.medical_terms import MedicalEntity
from clinicalgpt.schemas.retrieval import RetrievalQuery, RetrievedPassage
from clinicalgpt.security.clinical_safety import build_safety_banner, verify_cited_ids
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
_FALLBACK_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9-]{3,}")
_STOPWORDS = frozenset(
    {
        "what",
        "when",
        "where",
        "which",
        "that",
        "this",
        "with",
        "from",
        "about",
        "does",
        "have",
        "could",
        "would",
        "should",
        "please",
        "explain",
        "tell",
        "mean",
        "more",
        "into",
        "your",
    }
)


def _fallback_keywords(query: str, max_keywords: int = 7) -> list[str]:
    seen: set[str] = set()
    keywords: list[str] = []
    for match in _FALLBACK_WORD_RE.finditer(query):
        word = match.group(0).lower()
        if word in _STOPWORDS or word in seen:
            continue
        seen.add(word)
        keywords.append(word)
        if len(keywords) >= max_keywords:
            break
    return keywords or ["clinical"]


def _parse_keyword_json(raw: str, *, fallback_query: str, max_keywords: int = 7) -> list[str]:
    match = re.search(r"\[.*\]", raw, re.DOTALL)
    if match:
        try:
            parsed = json.loads(match.group(0))
            if isinstance(parsed, list):
                cleaned: list[str] = []
                for item in parsed:
                    if isinstance(item, str):
                        kw = " ".join(item.split()).strip()[:64]
                        if kw and kw.lower() not in {k.lower() for k in cleaned}:
                            cleaned.append(kw)
                    if len(cleaned) >= max_keywords:
                        break
                if cleaned:
                    return cleaned
        except ValueError:
            pass
    return _fallback_keywords(fallback_query, max_keywords=max_keywords)


def _passages_to_citations(
    passages: Sequence[RetrievedPassage],
    verified_ids: Sequence[str],
) -> list[Citation]:
    verified_set = {vid.lower() for vid in verified_ids}
    citations: list[Citation] = []
    for passage in passages:
        citations.append(
            Citation(
                id=passage.id,
                title=passage.title,
                source_type=passage.source_type.value,
                url=passage.url,
                pmid=passage.pmid,
                doi=passage.doi,
                excerpt=passage.content[:300] if passage.content else None,
                verified=passage.id.lower() in verified_set,
            )
        )
    return citations


def _format_passages_block(passages: Sequence[RetrievedPassage]) -> str:
    blocks: list[str] = []
    for passage in passages:
        blocks.append(f"[{passage.id}] {passage.title}\n{passage.content}")
    return "\n\n".join(blocks)


class ChatService:
    """End-to-end safe clinical chat pipeline with opt-in retrieval and encrypted storage."""

    def __init__(
        self,
        *,
        llm: LLMProvider,
        retrieval_service: RetrievalService | None = None,
        term_service: TermService | None = None,
        chat_store: ChatStore | None = None,
        persistence_config: ChatPersistenceConfig | None = None,
        is_remote_mode: bool = False,
        search_web_default: bool = False,
    ) -> None:
        self._llm = llm
        self._retrieval = retrieval_service
        self._terms = term_service
        self._chat_store = chat_store
        self._persistence_cfg = persistence_config or ChatPersistenceConfig()
        self._is_remote_mode = is_remote_mode
        self._search_web_default = search_web_default

    async def _rewrite_keywords(self, query: str) -> list[str]:
        rewrite_messages = [
            ChatMessage(role="system", content=_KEYWORD_SYSTEM_PROMPT),
            ChatMessage(role="user", content=query),
        ]
        try:
            raw = await self._llm.generate(rewrite_messages, max_tokens=128, temperature=0.0)
            return _parse_keyword_json(raw, fallback_query=query, max_keywords=7)
        except Exception as exc:
            logger.warning("keyword_rewrite_fallback", extra={"error_type": type(exc).__name__})
            return _fallback_keywords(query, max_keywords=7)

    def _can_persist(self, principal: UserPrincipal, req: ChatRequest) -> bool:
        return bool(
            req.persist
            and self._persistence_cfg.enabled
            and self._chat_store is not None
            and self._chat_store.is_persistent
            and principal.auth_method == "oidc"
        )

    def _build_messages(
        self,
        req: ChatRequest,
        passages: Sequence[RetrievedPassage],
    ) -> list[ChatMessage]:
        messages: list[ChatMessage] = [ChatMessage(role="system", content=build_system_guard())]
        for hist_msg in req.history:
            if hist_msg.role in {"user", "assistant"}:
                messages.append(ChatMessage(role=hist_msg.role, content=hist_msg.content))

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
        self,
        principal: UserPrincipal,
        req: ChatRequest,
        conversation_id: str,
        answer: str,
    ) -> bool:
        if not self._can_persist(principal, req) or self._chat_store is None:
            return False
        updated_history = [
            *req.history,
            ChatMessage(role="user", content=req.query),
            ChatMessage(role="assistant", content=answer),
        ]
        title = " ".join(req.query.split())[:80] or "Conversation"
        self._chat_store.save_conversation(
            user_id=principal.user_id,
            conversation_id=conversation_id,
            title=title,
            messages=updated_history,
            retention_days=self._persistence_cfg.retention_days,
            max_conversations=self._persistence_cfg.max_conversations_per_user,
        )
        return True

    async def _prepare_context(self, req: ChatRequest) -> tuple[list[str], list[RetrievedPassage]]:
        should_search = req.search_web if req.search_web else self._search_web_default
        if not should_search or self._retrieval is None:
            return [], []
        keywords = await self._rewrite_keywords(req.query)
        passages = await self._retrieval.retrieve(RetrievalQuery(keywords=keywords, max_results=5))
        return keywords, passages

    async def _extract_optional_terms(self, query: str) -> tuple[list[MedicalEntity], list[str]]:
        if self._terms is None:
            return [], []
        try:
            return await self._terms.extract_entities(query), []
        except ProviderNotReadyError:
            logger.info("optional_bioner_unavailable")
            return [], [
                "Medical term extraction unavailable (optional [local-torch] extra not installed)."
            ]

    async def handle_chat(
        self,
        req: ChatRequest,
        *,
        principal: UserPrincipal,
        request_id: str | None = None,
    ) -> ChatResponse:
        started = time.monotonic()
        rid = request_id or uuid.uuid4().hex
        conversation_id = req.conversation_id or uuid.uuid4().hex

        safety = build_safety_banner(
            req.query,
            ocr_used=req.document_is_ocr,
            is_remote_mode=self._is_remote_mode,
        )

        # Emergency red-flag short-circuit returns immediate guidance without waiting on RAG/LLM
        if safety.is_emergency_red_flag and safety.emergency_guidance:
            answer = safety.emergency_guidance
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

        keywords, passages = await self._prepare_context(req)
        messages = self._build_messages(req, passages)
        answer = await self._llm.generate(
            messages,
            max_tokens=req.max_tokens,
            temperature=req.temperature,
        )

        allowed_ids = [p.id for p in passages] + [p.pmid for p in passages if p.pmid]
        verified_ids, unverified_ids = verify_cited_ids(answer, allowed_ids)
        citations = _passages_to_citations(passages, verified_ids)

        medical_terms, capability_warnings = await self._extract_optional_terms(req.query)
        persisted = self._persist_turn(principal, req, conversation_id, answer)

        return ChatResponse(
            request_id=rid,
            conversation_id=conversation_id,
            answer=answer,
            model_id=self._llm.model_id,
            backend_mode=self._llm.backend_mode,
            citations=citations,
            unverified_citation_ids=unverified_ids,
            medical_terms=medical_terms,
            safety=safety,
            persisted=persisted,
            search_keywords=keywords,
            capability_warnings=capability_warnings,
            latency_ms=int((time.monotonic() - started) * 1000),
        )

    async def stream_chat(
        self,
        req: ChatRequest,
        *,
        principal: UserPrincipal,
        request_id: str | None = None,
    ) -> AsyncIterator[StreamEvent]:
        started = time.monotonic()
        rid = request_id or uuid.uuid4().hex
        conversation_id = req.conversation_id or uuid.uuid4().hex
        safety = build_safety_banner(
            req.query,
            ocr_used=req.document_is_ocr,
            is_remote_mode=self._is_remote_mode,
        )

        yield StreamEvent(
            event="meta",
            data={
                "request_id": rid,
                "conversation_id": conversation_id,
                "model_id": self._llm.model_id,
                "backend_mode": self._llm.backend_mode,
            },
        )
        yield StreamEvent(event="safety", data=safety.model_dump(mode="json"))

        if safety.is_emergency_red_flag and safety.emergency_guidance:
            answer = safety.emergency_guidance
            yield StreamEvent(event="delta", data={"text": answer})
            persisted = self._persist_turn(principal, req, conversation_id, answer)
            yield StreamEvent(
                event="done",
                data={
                    "persisted": persisted,
                    "latency_ms": int((time.monotonic() - started) * 1000),
                },
            )
            return

        keywords, passages = await self._prepare_context(req)
        messages = self._build_messages(req, passages)
        parts: list[str] = []

        try:
            async for delta in self._llm.stream(
                messages,
                max_tokens=req.max_tokens,
                temperature=req.temperature,
            ):
                parts.append(delta)
                yield StreamEvent(event="delta", data={"text": delta})
        except Exception as exc:
            logger.error("chat_stream_failed", extra={"error_type": type(exc).__name__})
            yield StreamEvent(
                event="error",
                data={"code": "provider_error", "message": "Streaming response failed"},
            )
            return

        full_answer = "".join(parts)
        allowed_ids = [p.id for p in passages] + [p.pmid for p in passages if p.pmid]
        verified_ids, unverified_ids = verify_cited_ids(full_answer, allowed_ids)
        citations = _passages_to_citations(passages, verified_ids)

        yield StreamEvent(
            event="citations",
            data={
                "citations": [c.model_dump(mode="json") for c in citations],
                "unverified_citation_ids": unverified_ids,
                "search_keywords": keywords,
            },
        )
        medical_terms, capability_warnings = await self._extract_optional_terms(req.query)
        persisted = self._persist_turn(principal, req, conversation_id, full_answer)
        yield StreamEvent(
            event="done",
            data={
                "persisted": persisted,
                "latency_ms": int((time.monotonic() - started) * 1000),
                "medical_terms": [t.model_dump(mode="json") for t in medical_terms],
                "capability_warnings": capability_warnings,
            },
        )
