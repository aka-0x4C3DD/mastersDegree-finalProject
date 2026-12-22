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


async def test_empty_or_malformed_upstream_payloads() -> None:
    from unittest.mock import AsyncMock

    for kind in [PubMedConnector, EuropePMCConnector, MedlinePlusConnector]:
        egress = AsyncMock(spec=SafeEgressClient)
        connector = kind(egress)
        assert await connector.search([" "]) == []
        egress.get_bytes.assert_not_awaited()
        egress.get_bytes.return_value = b"invalid"
        assert await connector.search(["test"]) == []

    for connector_cls, data in [
        (PubMedConnector, b"null"),
        (PubMedConnector, b'{"esearchresult":null}'),
        (PubMedConnector, b'{"esearchresult":{"idlist":"123"}}'),
        (PubMedConnector, b'{"esearchresult":{"idlist":["invalid"]}}'),
        (EuropePMCConnector, b"[]"),
        (EuropePMCConnector, b'{"resultList":null}'),
        (EuropePMCConnector, b'{"resultList":{"result":null}}'),
    ]:
        egress = AsyncMock(spec=SafeEgressClient)
        egress.get_bytes.return_value = data
        assert await connector_cls(egress).search(["test"]) == []
        egress.get_bytes.assert_awaited_once()


async def test_pubmed_skips_missing_abstracts_and_keeps_usable_records() -> None:
    from unittest.mock import AsyncMock

    egress = AsyncMock(spec=SafeEgressClient)
    search = b'{"esearchresult":{"idlist":["9","10","invalid"]}}'
    xml = b"""<PubmedArticleSet>
    <PubmedArticle><MedlineCitation/></PubmedArticle>
    <PubmedArticle><MedlineCitation><PMID>8</PMID></MedlineCitation></PubmedArticle>
    <PubmedArticle><MedlineCitation><PMID>9</PMID><Abstract>
    <AbstractText>First <b>part</b></AbstractText><AbstractText>Next</AbstractText>
    </Abstract></MedlineCitation><PubmedData><ArticleIdList>
    <ArticleId IdType="pubmed">9</ArticleId><ArticleId IdType="doi"/>
    </ArticleIdList></PubmedData></PubmedArticle>
    <PubmedArticle><MedlineCitation><PMID>10</PMID><Abstract>
    <AbstractText>Older study</AbstractText></Abstract>
    <JournalIssue><PubDate><Year>1700</Year></PubDate></JournalIssue>
    </MedlineCitation></PubmedArticle></PubmedArticleSet>"""
    egress.get_bytes.side_effect = [search, xml]
    result = await PubMedConnector(egress, email="test@example.org").search(["test"])
    params = egress.get_bytes.call_args.kwargs["params"]
    assert params["email"] == "test@example.org" and "api_key" not in params
    assert params["id"] == "9,10"
    assert [p.id for p in result] == ["PMID:9", "PMID:10"]
    assert result[0].title == "PubMed 9" and result[0].content == "First part Next"
    assert all(p.published_year is None and p.doi is None for p in result)
    assert PubMedConnector(egress)._parse_efetch_xml(b"<bad") == []


async def test_europe_pmc_and_medlineplus_keep_partial_results() -> None:
    from unittest.mock import AsyncMock

    egress = AsyncMock(spec=SafeEgressClient)
    egress.get_bytes.return_value = b"""{"resultList":{"result":[
        null,{"id":"a"},{"abstractText":"no id"},
        {"id":"42","abstractText":"Original","pubYear":"2400","source":"PPR"},
        {"id":"77","abstractText":"Preprint","pubYear":"unknown"}
    ]}}"""
    pub = await EuropePMCConnector(egress).search(["test"])
    assert [p.id for p in pub] == ["EPMC:42", "EPMC:77"]
    assert all(p.pmid is None and p.published_year is None for p in pub)
    assert str(pub[0].url).endswith("/PPR/42")
    egress.get_bytes.return_value = b"""<nlmSearchResult>
    <document><content name="title">No summary</content></document>
    <document url="bad"><content name="snippet">Keep this</content>
    <content name="snippet">Duplicate</content><content>Extra</content></document>
    </nlmSearchResult>"""
    (topic,) = await MedlinePlusConnector(egress).search(["test"])
    assert topic.content == "Keep this" and topic.url is None


def _passage(name: str) -> RetrievedPassage:
    return RetrievedPassage(
        id=name, title=name, content="study design", source_type=SourceType.LOCAL_VECTOR_STORE
    )


async def test_memory_store_upsert_ties_bad_dimensions_and_removal() -> None:
    store = InMemoryVectorStore()
    records = [
        VectorRecord(_passage(name), vector)
        for name, vector in [("z", [1, 0]), ("b", [0, 0]), ("a", [0, 1]), ("d", [1])]
    ]
    assert await store.upsert(records) == 4
    assert await store.upsert(records[:1]) == 1
    assert await store.count() == 4
    hits = await store.search([1, 0])
    assert [(p.id, p.score) for p in hits] == [("z", 1), ("a", 0), ("b", 0), ("d", 0)]
    assert await store.delete_by_ids(["a", "missing", "a"]) == 1
    assert await store.count() == 3


async def test_persistent_store_updates_across_reopen(tmp_path: Path) -> None:
    path = tmp_path / "vectors"
    store = LanceDBVectorStore(path)
    assert await store.count() == 0
    assert await store.search([1, 0]) == []
    assert await store.delete_by_ids(["missing"]) == await store.upsert([]) == 0
    p = _passage("sample")
    assert await store.upsert([VectorRecord(p, [1, 0])]) == 1
    new = p.model_copy(update={"url": HttpUrl("https://example.org/study"), "title": "Updated"})
    reopened = LanceDBVectorStore(path)
    assert await reopened.upsert([VectorRecord(new, [0, 1])]) == 1
    assert await reopened.delete_by_ids([]) == await reopened.delete_by_ids(["bad id"]) == 0
    assert await reopened.count() == 1
    (hit,) = await reopened.search([0, 1])
    assert hit.title == "Updated" and hit.url == new.url


async def test_hybrid_search_keeps_results_when_individual_providers_fail() -> None:
    from unittest.mock import AsyncMock

    from clinicalgpt.security.egress import EgressError

    query = RetrievalQuery(keywords=["test"], max_results=1)
    local = InMemoryVectorStore()
    service = RetrievalService(vector_store=local, embedding_provider=MockEmbeddingProvider())
    assert await service.index_passages([]) == 0
    assert await service.index_passages([_passage("sample")]) == 1
    assert (await service.retrieve(query))[0].id == "sample"
    assert await RetrievalService().retrieve(query) == []

    connectors = []
    for source, response in [
        (SourceType.PUBMED, EgressError("unavailable")),
        (SourceType.MEDLINEPLUS, ValueError()),
        (SourceType.EUROPE_PMC, [_passage("first"), _passage("second")]),
    ]:
        connector = AsyncMock(source_type=source)
        connector.search.side_effect = [response]
        connectors.append(connector)
    embedding = AsyncMock()
    embedding.embed.side_effect = [[], RuntimeError("unavailable")]
    rank = AsyncMock()
    rank.rerank.side_effect = [RuntimeError("unavailable"), [(1, 0.9)]]
    service = RetrievalService(
        connectors=connectors,
        vector_store=local,
        embedding_provider=embedding,
        reranker_provider=rank,
    )
    assert await service.retrieve(query) == [_passage("first")]
    for connector in connectors:
        connector.search.side_effect = None
        connector.search.return_value = [_passage("first"), _passage("second")]
    (ranked,) = await service.retrieve(query)
    assert ranked.id == "second" and ranked.score == 0.9
