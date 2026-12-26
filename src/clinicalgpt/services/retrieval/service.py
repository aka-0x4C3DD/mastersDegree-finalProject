# SPDX-License-Identifier: Apache-2.0
"""Hybrid retrieval service combining official APIs, vector store, dedup, and reranking."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field

from clinicalgpt.providers.base import EmbeddingProvider, RerankerProvider
from clinicalgpt.schemas.retrieval import RetrievalQuery, RetrievedPassage
from clinicalgpt.security.egress import EgressError
from clinicalgpt.security.logging import get_logger
from clinicalgpt.services.retrieval.connectors.base import KnowledgeConnector
from clinicalgpt.services.retrieval.vector_store.base import VectorRecord, VectorStore

logger = get_logger("services.retrieval")


@dataclass
class _SeenPassageKeys:
    """Tracks normalized identifiers of already-accepted passages for deduplication."""

    pmids: set[str] = field(default_factory=set)
    dois: set[str] = field(default_factory=set)
    urls: set[str] = field(default_factory=set)
    ids: set[str] = field(default_factory=set)

    @staticmethod
    def _extract_keys(passage: RetrievedPassage) -> tuple[str | None, str | None, str | None, str]:
        """Extract normalized (pmid, doi, url, id) lookup keys for a passage."""
        pmid_key = passage.pmid.lower() if passage.pmid else None
        doi_key = passage.doi.lower().strip() if passage.doi else None
        url_key = str(passage.url).lower().rstrip("/") if passage.url is not None else None
        return pmid_key, doi_key, url_key, passage.id.lower()

    def is_seen(self, passage: RetrievedPassage) -> bool:
        """Return True if any non-empty identifier of passage was already recorded."""
        pmid_key, doi_key, url_key, id_key = self._extract_keys(passage)
        checks = (
            (pmid_key, self.pmids),
            (doi_key, self.dois),
            (url_key, self.urls),
            (id_key, self.ids),
        )
        return any(bool(key) and key in seen_set for key, seen_set in checks)

    def add(self, passage: RetrievedPassage) -> None:
        """Record all non-empty identifiers of passage into the seen sets."""
        pmid_key, doi_key, url_key, id_key = self._extract_keys(passage)
        for key, seen_set in (
            (pmid_key, self.pmids),
            (doi_key, self.dois),
            (url_key, self.urls),
            (id_key, self.ids),
        ):
            if key:
                seen_set.add(key)


def deduplicate_passages(passages: Sequence[RetrievedPassage]) -> list[RetrievedPassage]:
    """Deduplicate passages by PMID, DOI, URL, or normalized title+content fingerprint."""
    seen = _SeenPassageKeys()
    result: list[RetrievedPassage] = []
    for passage in passages:
        if seen.is_seen(passage):
            continue
        seen.add(passage)
        result.append(passage)
    return result


class RetrievalService:
    """Orchestrates official API connectors, embedded vector search, dedup, and reranking."""

    def __init__(
        self,
        *,
        connectors: Sequence[KnowledgeConnector] = (),
        vector_store: VectorStore | None = None,
        embedding_provider: EmbeddingProvider | None = None,
        reranker_provider: RerankerProvider | None = None,
    ) -> None:
        """Initialize the hybrid retrieval service with connectors and optional rankers."""
        self._connectors = {c.source_type: c for c in connectors}
        self._vector_store = vector_store
        self._embedding = embedding_provider
        self._reranker = reranker_provider

    async def index_passages(self, passages: Sequence[RetrievedPassage]) -> int:
        """Embed and upsert passages into the local vector store."""
        if not passages or self._vector_store is None or self._embedding is None:
            return 0
        texts = [f"{p.title}\n{p.content}" for p in passages]
        vectors = await self._embedding.embed(texts, is_query=False)
        records = [
            VectorRecord(passage=p, vector=vec) for p, vec in zip(passages, vectors, strict=True)
        ]
        return await self._vector_store.upsert(records)

    async def _search_connector(
        self,
        connector: KnowledgeConnector,
        keywords: Sequence[str],
        max_results: int,
    ) -> list[RetrievedPassage]:
        """Query a single connector and return an empty list on error."""
        try:
            return await connector.search(keywords, max_results=max_results)
        except EgressError as exc:
            logger.warning(
                "connector_egress_failed",
                extra={"provider": connector.source_type.value, "error_type": type(exc).__name__},
            )
            return []
        except Exception as exc:
            logger.warning(
                "connector_failed",
                extra={"provider": connector.source_type.value, "error_type": type(exc).__name__},
            )
            return []

    async def _search_vector_store(self, query: RetrievalQuery) -> list[RetrievedPassage]:
        """Query the local vector store when both store and embedding provider exist."""
        if self._vector_store is None or self._embedding is None:
            return []
        try:
            query_text = " ".join(query.keywords)
            query_vecs = await self._embedding.embed([query_text], is_query=True)
            if not query_vecs:
                return []
            return await self._vector_store.search(query_vecs[0], limit=query.max_results)
        except Exception as exc:
            logger.warning(
                "vector_search_failed",
                extra={"error_type": type(exc).__name__},
            )
            return []

    async def _rerank_passages(
        self,
        query: RetrievalQuery,
        passages: list[RetrievedPassage],
    ) -> list[RetrievedPassage]:
        """Rerank deduplicated passages when a reranker exists, falling back on error."""
        if self._reranker is not None:
            try:
                query_text = " ".join(query.keywords)
                docs = [f"{p.title}\n{p.content[:1500]}" for p in passages]
                ranked = await self._reranker.rerank(query_text, docs, top_k=query.max_results)
                return [
                    passages[idx].model_copy(update={"score": round(score, 6)})
                    for idx, score in ranked
                    if 0 <= idx < len(passages)
                ]
            except Exception as exc:
                logger.warning(
                    "reranker_fallback",
                    extra={"error_type": type(exc).__name__},
                )
        return passages[: query.max_results]

    async def retrieve(self, query: RetrievalQuery) -> list[RetrievedPassage]:
        """Run hybrid retrieval across enabled official connectors and local vector store."""
        collected: list[RetrievedPassage] = []
        tasks = [
            self._search_connector(self._connectors[src], query.keywords, query.max_results)
            for src in query.sources
            if src in self._connectors
        ]
        if tasks:
            for batch in await asyncio.gather(*tasks):
                collected.extend(batch)

        collected.extend(await self._search_vector_store(query))
        deduped = deduplicate_passages(collected)
        if not deduped:
            return []
        return await self._rerank_passages(query, deduped)
