# SPDX-License-Identifier: Apache-2.0
"""Europe PMC official REST JSON API connector using SafeEgressClient."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence

from pydantic import HttpUrl, TypeAdapter

from clinicalgpt.schemas.retrieval import RetrievedPassage, SourceType
from clinicalgpt.security.egress import SafeEgressClient
from clinicalgpt.security.logging import get_logger

logger = get_logger("retrieval.europe_pmc")

_SEARCH_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
_PMID_RE = re.compile(r"^\d{1,12}$")
_URL_ADAPTER = TypeAdapter(HttpUrl)


def _safe_url(raw: str) -> HttpUrl | None:
    try:
        return _URL_ADAPTER.validate_python(raw)
    except Exception:
        return None


class EuropePMCConnector:
    """Official Europe PMC JSON search connector (zero HTML scraping)."""

    def __init__(self, egress: SafeEgressClient) -> None:
        self._egress = egress

    @property
    def source_type(self) -> SourceType:
        return SourceType.EUROPE_PMC

    async def search(
        self,
        keywords: Sequence[str],
        *,
        max_results: int = 5,
    ) -> list[RetrievedPassage]:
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

        items = payload.get("resultList", {}).get("result", [])
        passages: list[RetrievedPassage] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            abstract = str(item.get("abstractText") or "").strip()
            if not abstract:
                continue

            raw_pmid = str(item.get("pmid") or "").strip()
            pmid = raw_pmid if _PMID_RE.fullmatch(raw_pmid) else None
            raw_id = str(item.get("id") or pmid or "").strip()
            if not raw_id:
                continue
            passage_id = f"PMID:{pmid}" if pmid else f"EPMC:{raw_id}"[:128]
            raw_doi = str(item.get("doi") or "").strip()
            doi = raw_doi[:256] if raw_doi else None

            year: int | None = None
            raw_year = str(item.get("pubYear") or "").strip()
            if raw_year.isdigit():
                parsed_year = int(raw_year)
                if 1800 <= parsed_year <= 2100:
                    year = parsed_year

            source = str(item.get("source") or "MED").strip()
            url_str = (
                f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
                if pmid
                else f"https://europepmc.org/article/{source}/{raw_id}"
            )

            passages.append(
                RetrievedPassage(
                    id=passage_id,
                    title=(title or passage_id)[:512],
                    content=abstract[:20_000],
                    source_type=SourceType.EUROPE_PMC,
                    url=_safe_url(url_str),
                    pmid=pmid,
                    doi=doi,
                    published_year=year,
                )
            )
        return passages
