# SPDX-License-Identifier: Apache-2.0
"""MedlinePlus official Web Service XML connector using SafeEgressClient and defusedxml."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence

from defusedxml import ElementTree as DefusedET
from pydantic import HttpUrl, TypeAdapter

from clinicalgpt.schemas.retrieval import RetrievedPassage, SourceType
from clinicalgpt.security.egress import SafeEgressClient
from clinicalgpt.security.logging import get_logger

logger = get_logger("retrieval.medlineplus")

_SEARCH_URL = "https://wsearch.nlm.nih.gov/ws/query"
_TAG_RE = re.compile(r"<[^>]+>")
_URL_ADAPTER = TypeAdapter(HttpUrl)


def _strip_inline_markup(raw: str) -> str:
    return " ".join(_TAG_RE.sub(" ", raw).split())


def _safe_url(raw: str) -> HttpUrl | None:
    try:
        return _URL_ADAPTER.validate_python(raw)
    except Exception:
        return None


class MedlinePlusConnector:
    """Official NLM MedlinePlus XML search connector parsed strictly with defusedxml."""

    def __init__(self, egress: SafeEgressClient) -> None:
        self._egress = egress

    @property
    def source_type(self) -> SourceType:
        return SourceType.MEDLINEPLUS

    async def search(
        self,
        keywords: Sequence[str],
        *,
        max_results: int = 5,
    ) -> list[RetrievedPassage]:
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
        try:
            root = DefusedET.fromstring(raw_xml)
        except Exception:
            logger.warning("medlineplus_invalid_xml", extra={"provider": "medlineplus"})
            return []

        passages: list[RetrievedPassage] = []
        for doc in root.findall(".//document"):
            url_attr = doc.attrib.get("url", "").strip()
            fields: dict[str, str] = {}
            for content_el in doc.findall("./content"):
                name = content_el.attrib.get("name", "")
                raw_text = "".join(content_el.itertext())
                cleaned = _strip_inline_markup(raw_text)
                if name and cleaned and name not in fields:
                    fields[name] = cleaned

            title = fields.get("title") or "MedlinePlus Health Topic"
            summary = fields.get("FullSummary") or fields.get("snippet") or ""
            if not summary:
                continue

            digest = hashlib.sha256((url_attr or title).encode("utf-8")).hexdigest()[:12]
            passages.append(
                RetrievedPassage(
                    id=f"MLP:{digest}",
                    title=title[:512],
                    content=summary[:20_000],
                    source_type=SourceType.MEDLINEPLUS,
                    url=_safe_url(url_attr) if url_attr else None,
                )
            )
        return passages
