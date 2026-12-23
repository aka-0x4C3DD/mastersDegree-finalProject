# SPDX-License-Identifier: Apache-2.0
"""Hybrid retrieval service combining official APIs, vector store, dedup, and reranking."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

from clinicalgpt.providers.base import EmbeddingProvider, RerankerProvider
from clinicalgpt.schemas.retrieval import RetrievalQuery, RetrievedPassage
from clinicalgpt.security.egress import EgressError
from clinicalgpt.security.logging import get_logger
from clinicalgpt.services.retrieval.connectors.base import KnowledgeConnector
from clinicalgpt.services.retrieval.vector_store.base import VectorRecord, VectorStore

logger = get_logger("services.retrieval")


def deduplicate_passages(passages: Sequence[RetrievedPassage]) -> list[RetrievedPassage]:
    """Deduplicate passages by PMID, DOI, URL, or normalized title+content fingerprint."""
    seen_pmid: set[str] = set()
    seen_doi: set[str] = set()
    seen_url: set[str] = set()
    seen_id: set[str] = set()
    result: list[RetrievedPassage] = []

    for passage in passages:
        pmid_key = passage.pmid.lower() if passage.pmid else None
        doi_key = passage.doi.lower().strip() if passage.doi else None
        url_key = str(passage.url).lower().rstrip("/") if passage.url is not None else None
        id_key = passage.id.lower()

        if (
            (pmid_key and pmid_key in seen_pmid)
            or (doi_key and doi_key in seen_doi)
            or (url_key and url_key in seen_url)
            or id_key in seen_id
        ):
            continue

        seen_id.add(id_key)
        if pmid_key:
            seen_pmid.add(pmid_key)
        if doi_key:
            seen_doi.add(doi_key)
        if url_key:
            seen_url.add(url_key)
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

    async def retrieve(self, query: RetrievalQuery) -> list[RetrievedPassage]:
        """Run hybrid retrieval across enabled official connectors and local vector store."""
        collected: list[RetrievedPassage] = []
        tasks = [
            self._search_connector(self._connectors[src], query.keywords, query.max_results)
            for src in query.sources
            if src in self._connectors
        ]
        if tasks:
            batches = await asyncio.gather(*tasks)
            for batch in batches:
                collected.extend(batch)

        if self._vector_store is not None and self._embedding is not None:
            try:
                query_text = " ".join(query.keywords)
                query_vecs = await self._embedding.embed([query_text], is_query=True)
                if query_vecs:
                    local_hits = await self._vector_store.search(
                        query_vecs[0], limit=query.max_results
                    )
                    collected.extend(local_hits)
            except Exception as exc:
                logger.warning(
                    "vector_search_failed",
                    extra={"error_type": type(exc).__name__},
                )

        deduped = deduplicate_passages(collected)
        if not deduped:
            return []

        if self._reranker is not None:
            try:
                query_text = " ".join(query.keywords)
                docs = [f"{p.title}\n{p.content[:1500]}" for p in deduped]
                ranked = await self._reranker.rerank(query_text, docs, top_k=query.max_results)
                return [
                    deduped[idx].model_copy(update={"score": round(score, 6)})
                    for idx, score in ranked
                    if 0 <= idx < len(deduped)
                ]
            except Exception as exc:
                logger.warning(
                    "reranker_fallback",
                    extra={"error_type": type(exc).__name__},
                )

        return deduped[: query.max_results]
