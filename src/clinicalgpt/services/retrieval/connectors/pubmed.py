# SPDX-License-Identifier: Apache-2.0
"""NCBI E-utilities (PubMed) official API connector using SafeEgressClient and defusedxml."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Iterable, Mapping, Sequence
from typing import Protocol

from defusedxml import ElementTree as DefusedET

from clinicalgpt.schemas.retrieval import RetrievedPassage, SourceType, parse_source_url
from clinicalgpt.security.egress import SafeEgressClient
from clinicalgpt.security.logging import get_logger
from clinicalgpt.services.retrieval.connectors.base import result_list

logger = get_logger("retrieval.pubmed")

_ESEARCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
_EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
_PMID_RE = re.compile(r"^\d{1,12}$")


class _TextElement(Protocol):
    """Minimal XML element protocol exposing itertext."""

    def itertext(self) -> Iterable[str]:
        """Yield text fragments contained within the element subtree."""
        ...


class _ArticleElement(_TextElement, Protocol):
    """Minimal XML element protocol for PubMed article subtrees."""

    @property
    def attrib(self) -> Mapping[str, str]:
        """Return element XML attribute mapping."""
        ...

    def find(self, path: str) -> _ArticleElement | None:
        """Find the first matching child element by XPath."""
        ...

    def findall(self, path: str) -> Sequence[_ArticleElement]:
        """Find all matching child elements by XPath."""
        ...


def _collapse_text(elem: _TextElement | None) -> str:
    """Concatenate and whitespace-normalize text from an optional XML element."""
    if elem is None:
        return ""
    return " ".join("".join(elem.itertext()).split())


def _extract_doi(article: _ArticleElement) -> str | None:
    """Extract the first non-empty DOI from a PubmedArticle XML element."""
    for aid in article.findall(".//PubmedData/ArticleIdList/ArticleId"):
        if aid.attrib.get("IdType") == "doi":
            candidate = _collapse_text(aid)
            if candidate:
                return candidate[:256]
    return None


def _parse_pub_year(article: _ArticleElement) -> int | None:
    """Extract a bounded 4-digit publication year from a PubmedArticle XML element."""
    year_text = _collapse_text(article.find(".//JournalIssue/PubDate/Year"))
    if len(year_text) == 4 and year_text.isdecimal():
        parsed_year = int(year_text)
        if 1800 <= parsed_year <= 2100:
            return parsed_year
    return None


def _article_to_passage(article: _ArticleElement) -> RetrievedPassage | None:
    """Convert a PubmedArticle XML element to a RetrievedPassage, or None if unusable."""
    pmid_text = _collapse_text(article.find(".//MedlineCitation/PMID"))
    if not _PMID_RE.fullmatch(pmid_text):
        return None

    title = _collapse_text(article.find(".//ArticleTitle")) or f"PubMed {pmid_text}"
    abstract_parts = [_collapse_text(part) for part in article.findall(".//Abstract/AbstractText")]
    abstract = " ".join(p for p in abstract_parts if p)
    if not abstract:
        return None

    return RetrievedPassage(
        id=f"PMID:{pmid_text}",
        title=title[:512],
        content=abstract[:20_000],
        source_type=SourceType.PUBMED,
        url=parse_source_url(f"https://pubmed.ncbi.nlm.nih.gov/{pmid_text}/"),
        pmid=pmid_text,
        doi=_extract_doi(article),
        published_year=_parse_pub_year(article),
    )


class PubMedConnector:
    """NCBI Entrez E-utilities esearch + efetch connector respecting 3/10 rps policy."""

    def __init__(
        self,
        egress: SafeEgressClient,
        *,
        tool: str = "ClinicalGPT",
        email: str = "",
        api_key: str | None = None,
    ) -> None:
        """Initialize the PubMed connector with egress client and rate-limit settings."""
        self._egress = egress
        self._tool = tool
        self._email = email
        self._api_key = api_key.strip() if api_key and api_key.strip() else None
        # NCBI rate guideline: 10 req/s with API key, 3 req/s without
        self._min_interval_s = 0.1 if self._api_key else 0.34
        self._last_call = 0.0
        self._rate_lock = asyncio.Lock()

    @property
    def source_type(self) -> SourceType:
        """Return SourceType.PUBMED."""
        return SourceType.PUBMED

    async def _throttle(self) -> None:
        """Enforce minimum spacing between outbound NCBI E-utilities requests."""
        async with self._rate_lock:
            now = time.monotonic()
            wait = self._min_interval_s - (now - self._last_call)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_call = time.monotonic()

    def _base_params(self) -> dict[str, str | int]:
        """Build common Entrez identification query parameters."""
        params: dict[str, str | int] = {"tool": self._tool}
        if self._email:
            params["email"] = self._email
        if self._api_key:
            params["api_key"] = self._api_key
        return params

    async def search(
        self,
        keywords: Sequence[str],
        *,
        max_results: int = 5,
    ) -> list[RetrievedPassage]:
        """Run esearch followed by efetch XML retrieval for matching PubMed abstracts."""
        term = " AND ".join(k.strip() for k in keywords if k.strip())
        if not term:
            return []

        await self._throttle()
        search_params = self._base_params()
        search_params.update(
            {
                "db": "pubmed",
                "term": term,
                "retmode": "json",
                "retmax": max(1, min(max_results, 20)),
                "sort": "relevance",
            }
        )
        raw_search = await self._egress.get_bytes(_ESEARCH_URL, params=search_params)
        try:
            payload = json.loads(raw_search.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            logger.warning("pubmed_esearch_invalid_json", extra={"provider": "pubmed"})
            return []

        raw_ids = result_list(payload, "esearchresult", "idlist")
        pmids = [str(pid) for pid in raw_ids if _PMID_RE.fullmatch(str(pid))]
        if not pmids:
            return []

        await self._throttle()
        fetch_params = self._base_params()
        fetch_params.update(
            {
                "db": "pubmed",
                "id": ",".join(pmids),
                "retmode": "xml",
                "rettype": "abstract",
            }
        )
        raw_xml = await self._egress.get_bytes(_EFETCH_URL, params=fetch_params)
        return self._parse_efetch_xml(raw_xml)

    def _parse_efetch_xml(self, raw_xml: bytes) -> list[RetrievedPassage]:
        """Safely parse PubMed efetch XML bytes into RetrievedPassage objects."""
        try:
            root = DefusedET.fromstring(raw_xml)
        except Exception:
            logger.warning("pubmed_efetch_invalid_xml", extra={"provider": "pubmed"})
            return []

        passages = [_article_to_passage(article) for article in root.findall(".//PubmedArticle")]
        return [passage for passage in passages if passage is not None]
