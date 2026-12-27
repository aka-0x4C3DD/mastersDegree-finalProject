# SPDX-License-Identifier: Apache-2.0
"""MedlinePlus official Web Service XML connector using SafeEgressClient and defusedxml."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from typing import Any

from defusedxml import ElementTree as DefusedET

from clinicalgpt.schemas.retrieval import RetrievedPassage, SourceType, parse_source_url
from clinicalgpt.security.egress import SafeEgressClient
from clinicalgpt.security.logging import get_logger

logger = get_logger("retrieval.medlineplus")

_SEARCH_URL = "https://wsearch.nlm.nih.gov/ws/query"
_TAG_RE = re.compile(r"<[^>]+>")


def _strip_inline_markup(raw: str) -> str:
    """Strip inline XML/HTML tags and normalize whitespace."""
    return " ".join(_TAG_RE.sub(" ", raw).split())


def _extract_document_fields(doc: Any) -> dict[str, str]:
    """Extract first non-empty cleaned value per content name from a MedlinePlus document."""
    fields: dict[str, str] = {}
    for content_el in doc.findall("./content"):
        name = str(content_el.attrib.get("name", ""))
        cleaned = _strip_inline_markup("".join(content_el.itertext()))
        if name and cleaned and name not in fields:
            fields[name] = cleaned
    return fields


def _document_to_passage(doc: Any) -> RetrievedPassage | None:
    """Convert a MedlinePlus XML document element into a RetrievedPassage, or None."""
    fields = _extract_document_fields(doc)
    summary = fields.get("FullSummary") or fields.get("snippet") or ""
    if not summary:
        return None
    url_attr = str(doc.attrib.get("url", "")).strip()
    title = fields.get("title") or "MedlinePlus Health Topic"
    digest = hashlib.sha256((url_attr or title).encode("utf-8")).hexdigest()[:12]
    return RetrievedPassage(
        id=f"MLP:{digest}",
        title=title[:512],
        content=summary[:20_000],
        source_type=SourceType.MEDLINEPLUS,
        url=parse_source_url(url_attr),
    )


class MedlinePlusConnector:
    """Official NLM MedlinePlus XML search connector parsed strictly with defusedxml."""

    def __init__(self, egress: SafeEgressClient) -> None:
        """Initialize the MedlinePlus connector with an SSRF-safe egress client."""
        self._egress = egress

    @property
    def source_type(self) -> SourceType:
        """Return SourceType.MEDLINEPLUS."""
        return SourceType.MEDLINEPLUS

    async def search(
        self,
        keywords: Sequence[str],
        *,
        max_results: int = 5,
    ) -> list[RetrievedPassage]:
        """Query the MedlinePlus XML web service and parse health topic summaries."""
        term = " ".join(k.strip() for k in keywords if k.strip())
        if not term:
            return []

        params: dict[str, str | int] = {
            "db": "healthTopics",
            "term": term,
            "retmax": max(1, min(max_results, 20)),
        }
        raw_xml = await self._egress.get_bytes(_SEARCH_URL, params=params)
        return self._parse_xml(raw_xml)

    def _parse_xml(self, raw_xml: bytes) -> list[RetrievedPassage]:
        """Safely parse MedlinePlus XML bytes into RetrievedPassage objects."""
        try:
            root = DefusedET.fromstring(raw_xml)
        except Exception:
            logger.warning("medlineplus_invalid_xml", extra={"provider": "medlineplus"})
            return []

        passages = [_document_to_passage(doc) for doc in root.findall(".//document")]
        return [passage for passage in passages if passage is not None]
