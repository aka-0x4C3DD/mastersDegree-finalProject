# SPDX-License-Identifier: Apache-2.0
"""Europe PMC official REST JSON API connector using SafeEgressClient."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any

from clinicalgpt.schemas.retrieval import RetrievedPassage, SourceType, parse_source_url
from clinicalgpt.security.egress import SafeEgressClient
from clinicalgpt.security.logging import get_logger
from clinicalgpt.services.retrieval.connectors.base import result_list

logger = get_logger("retrieval.europe_pmc")

_SEARCH_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
_PMID_RE = re.compile(r"^\d{1,12}$")


def _parse_pub_year(raw_value: object) -> int | None:
    """Parse a 4-digit publication year within [1800, 2100], returning None otherwise."""
    raw_year = str(raw_value or "").strip()
    if len(raw_year) == 4 and raw_year.isdecimal():
        parsed_year = int(raw_year)
        if 1800 <= parsed_year <= 2100:
            return parsed_year
    return None


def _clean_str(item: dict[str, Any], key: str, default: str = "") -> str:
    """Return stripped string value for key, falling back to default when absent or empty."""
    return str(item.get(key) or default).strip()


def _extract_epmc_identifiers(
    item: dict[str, Any],
) -> tuple[str, str, str | None, str | None] | None:
    """Extract normalized passage_id, raw_id, pmid, and doi from a Europe PMC mapping."""
    raw_pmid = _clean_str(item, "pmid")
    pmid = raw_pmid if _PMID_RE.fullmatch(raw_pmid) else None
    raw_id = _clean_str(item, "id", pmid or "")
    if not raw_id:
        return None
    passage_id = f"PMID:{pmid}" if pmid else f"EPMC:{raw_id}"[:128]
    raw_doi = _clean_str(item, "doi")
    doi = raw_doi[:256] if raw_doi else None
    return passage_id, raw_id, pmid, doi


def _build_epmc_url(item: dict[str, Any], raw_id: str, pmid: str | None) -> str:
    """Build canonical PubMed or Europe PMC article URL for a search item."""
    if pmid:
        return f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
    source = _clean_str(item, "source", "MED")
    return f"https://europepmc.org/article/{source}/{raw_id}"


def _item_to_passage(item: object) -> RetrievedPassage | None:
    """Convert a Europe PMC result mapping into a RetrievedPassage, or None if invalid."""
    if not isinstance(item, dict):
        return None
    abstract = _clean_str(item, "abstractText")
    if not abstract:
        return None
    identifiers = _extract_epmc_identifiers(item)
    if identifiers is None:
        return None
    passage_id, raw_id, pmid, doi = identifiers
    title = _clean_str(item, "title")
    return RetrievedPassage(
        id=passage_id,
        title=(title or passage_id)[:512],
        content=abstract[:20_000],
        source_type=SourceType.EUROPE_PMC,
        url=parse_source_url(_build_epmc_url(item, raw_id, pmid)),
        pmid=pmid,
        doi=doi,
        published_year=_parse_pub_year(item.get("pubYear")),
    )


class EuropePMCConnector:
    """Official Europe PMC JSON search connector (zero HTML scraping)."""

    def __init__(self, egress: SafeEgressClient) -> None:
        """Initialize the Europe PMC connector with an SSRF-safe egress client."""
        self._egress = egress

    @property
    def source_type(self) -> SourceType:
        """Return SourceType.EUROPE_PMC."""
        return SourceType.EUROPE_PMC

    async def search(
        self,
        keywords: Sequence[str],
        *,
        max_results: int = 5,
    ) -> list[RetrievedPassage]:
        """Query the Europe PMC REST JSON API and return normalized passages."""
        query = " ".join(k.strip() for k in keywords if k.strip())
        if not query:
            return []

        params: dict[str, str | int] = {
            "query": query,
            "format": "json",
            "resultType": "core",
            "pageSize": max(1, min(max_results, 20)),
        }
        raw = await self._egress.get_bytes(_SEARCH_URL, params=params)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            logger.warning("europe_pmc_invalid_json", extra={"provider": "europe_pmc"})
            return []

        items = result_list(payload, "resultList", "result")
        passages = [_item_to_passage(item) for item in items]
        return [passage for passage in passages if passage is not None]
