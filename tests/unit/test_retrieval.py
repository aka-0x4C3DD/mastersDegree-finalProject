# SPDX-License-Identifier: Apache-2.0
"""Unit tests for official medical API connectors, vector stores, and hybrid retrieval."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from pydantic import HttpUrl

from clinicalgpt.providers.mocks import MockEmbeddingProvider, MockRerankerProvider
from clinicalgpt.schemas.retrieval import RetrievalQuery, RetrievedPassage, SourceType
from clinicalgpt.security.egress import SafeEgressClient
from clinicalgpt.services.retrieval.connectors import (
    EuropePMCConnector,
    MedlinePlusConnector,
    PubMedConnector,
)
from clinicalgpt.services.retrieval.service import RetrievalService, deduplicate_passages
from clinicalgpt.services.retrieval.vector_store import (
    InMemoryVectorStore,
    LanceDBVectorStore,
    VectorRecord,
)


def _dummy_resolver(_host: str, _port: int) -> list[str]:
    return ["93.184.216.34"]


@pytest.mark.asyncio
async def test_pubmed_europe_pmc_and_medlineplus_connectors() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("esearch.fcgi"):
            return httpx.Response(200, json={"esearchresult": {"idlist": ["12345678"]}})
        if request.url.path.endswith("efetch.fcgi"):
            xml = (
                b"<PubmedArticleSet><PubmedArticle><MedlineCitation>"
                b"<PMID>12345678</PMID>"
                b"<Article><ArticleTitle>Metformin Review</ArticleTitle>"
                b"<Abstract><AbstractText>First-line therapy for T2DM.</AbstractText></Abstract>"
                b"<Journal><JournalIssue><PubDate><Year>2025</Year></PubDate></JournalIssue></Journal>"
                b"</Article></MedlineCitation><PubmedData><ArticleIdList>"
                b'<ArticleId IdType="doi">10.1000/test</ArticleId>'
                b"</ArticleIdList></PubmedData></PubmedArticle></PubmedArticleSet>"
            )
            return httpx.Response(200, content=xml)
        if "europepmc" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "resultList": {
                        "result": [
                            {
                                "id": "12345678",
                                "pmid": "12345678",
                                "doi": "10.1000/test",
                                "title": "Metformin Review (dup)",
                                "abstractText": "Duplicate abstract.",
                                "pubYear": "2025",
                            }
                        ]
                    }
                },
            )
        mlp_xml = (
            b"<nlmSearchResult><list>"
            b'<document url="https://medlineplus.gov/diabetes.html">'
            b'<content name="title">Diabetes Overview</content>'
            b'<content name="FullSummary">&lt;p&gt;Blood glucose education.&lt;/p&gt;</content>'
            b"</document></list></nlmSearchResult>"
        )
        return httpx.Response(200, content=mlp_xml)

    async with SafeEgressClient(
        transport=httpx.MockTransport(handler),
        resolver=_dummy_resolver,
    ) as egress:
        pubmed = PubMedConnector(egress, api_key="dummy-key")
        epmc = EuropePMCConnector(egress)
        mlp = MedlinePlusConnector(egress)

        service = RetrievalService(
            connectors=[pubmed, epmc, mlp],
            vector_store=InMemoryVectorStore(),
            embedding_provider=MockEmbeddingProvider(),
            reranker_provider=MockRerankerProvider(),
        )
        hits = await service.retrieve(RetrievalQuery(keywords=["metformin", "diabetes"]))

    # PubMed and Europe PMC share PMID 12345678 so dedup must collapse them
    pmids = [h.pmid for h in hits if h.pmid]
    assert pmids.count("12345678") == 1
    assert any(h.source_type == SourceType.MEDLINEPLUS for h in hits)


def test_deduplicate_passages_by_pmid_doi_url() -> None:
    p1 = RetrievedPassage(
        id="PMID:1",
        title="One",
        content="Body",
        source_type=SourceType.PUBMED,
        pmid="1",
        doi="10.1/abc",
        url=HttpUrl("https://pubmed.ncbi.nlm.nih.gov/1/"),
    )
    p2 = p1.model_copy(update={"id": "EPMC:99", "pmid": None})  # dup DOI
    p3 = p1.model_copy(update={"id": "MLP:aa", "pmid": None, "doi": None})  # dup URL
    assert len(deduplicate_passages([p1, p2, p3])) == 1


@pytest.mark.asyncio
async def test_lancedb_vector_store_upsert_search_delete(tmp_path: Path) -> None:
    store = LanceDBVectorStore(tmp_path / "lancedb")
    p1 = RetrievedPassage(
        id="PMID:111",
        title="Hypertension Guideline",
        content="ACE inhibitors lower blood pressure.",
        source_type=SourceType.PUBMED,
        pmid="111",
    )
    p2 = RetrievedPassage(
        id="PMID:222",
        title="Asthma Management",
        content="Inhaled corticosteroids control airway inflammation.",
        source_type=SourceType.PUBMED,
        pmid="222",
    )
    assert (
        await store.upsert([VectorRecord(p1, [1.0, 0.0, 0.0]), VectorRecord(p2, [0.0, 1.0, 0.0])])
        == 2
    )
    assert await store.count() == 2

    hits = await store.search([0.9, 0.1, 0.0], limit=1)
    assert len(hits) == 1 and hits[0].id == "PMID:111"

    assert await store.delete_by_ids(["PMID:111"]) == 1
    assert await store.count() == 1
