# SPDX-License-Identifier: Apache-2.0
"""Embedded LanceDB vector store with safe filter escaping and cosine ranking."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import lancedb

from clinicalgpt.schemas.retrieval import RetrievedPassage, SourceType, parse_source_url
from clinicalgpt.services.retrieval.vector_store.base import VectorRecord

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._:/-]+$")


def _row_to_record(rec: VectorRecord) -> dict[str, Any]:
    """Serialize a VectorRecord into a flat dictionary row for LanceDB."""
    p = rec.passage
    return {
        "id": p.id,
        "title": p.title,
        "content": p.content,
        "source_type": p.source_type.value,
        "url": str(p.url) if p.url is not None else "",
        "pmid": p.pmid or "",
        "doi": p.doi or "",
        "published_year": p.published_year or 0,
        "vector": [float(v) for v in rec.vector],
    }


def _optional_text(row: dict[str, Any], key: str) -> str | None:
    """Return stripped non-empty string value from a row dictionary, or None."""
    value = str(row.get(key, "") or "").strip()
    return value or None


def _distance_to_score(row: dict[str, Any]) -> float:
    """Convert a LanceDB distance value into a bounded [0, 1] similarity score."""
    raw_dist = float(row.get("_distance", 0.0) or 0.0)
    return round(1.0 / (1.0 + max(0.0, raw_dist)), 6)


def _row_to_passage(row: dict[str, Any]) -> RetrievedPassage:
    """Convert a LanceDB query result row back into a RetrievedPassage."""
    raw_year = int(row.get("published_year", 0) or 0)
    return RetrievedPassage(
        id=str(row["id"]),
        title=str(row["title"]),
        content=str(row["content"]),
        source_type=SourceType(str(row["source_type"])),
        url=parse_source_url(_optional_text(row, "url") or ""),
        pmid=_optional_text(row, "pmid"),
        doi=_optional_text(row, "doi"),
        score=_distance_to_score(row),
        published_year=raw_year if 1800 <= raw_year <= 2100 else None,
    )


class LanceDBVectorStore:
    """Persistent embedded LanceDB store supporting upsert, search, and delete."""

    def __init__(self, path: Path | str, *, table_name: str = "passages") -> None:
        """Initialize the lazy LanceDB store at path for table_name."""
        self._path = Path(path)
        self._table_name = table_name
        self._db: Any = None
        self._table: Any = None

    def _connect_sync(self) -> Any:
        """Open or return the cached LanceDB database connection."""
        if self._db is None:
            self._path.mkdir(parents=True, exist_ok=True)
            self._db = lancedb.connect(str(self._path))
        return self._db

    def _get_table_sync(self) -> Any | None:
        """Open and cache the target LanceDB table if it already exists."""
        db = self._connect_sync()
        if self._table is not None:
            return self._table
        listed = db.list_tables()
        names = getattr(listed, "tables", listed)
        if self._table_name in list(names):
            self._table = db.open_table(self._table_name)
        return self._table

    def _upsert_sync(self, records: Sequence[VectorRecord]) -> int:
        """Synchronously insert or replace vector records in LanceDB."""
        if not records:
            return 0
        rows = [_row_to_record(rec) for rec in records]
        db = self._connect_sync()
        table = self._get_table_sync()
        if table is None:
            self._table = db.create_table(self._table_name, data=rows)
            return len(rows)
        # Delete existing matching IDs safely before adding updated rows
        ids = [rec.passage.id for rec in records]
        self._delete_sync(ids)
        table.add(rows)
        return len(rows)

    def _search_sync(self, query_vector: Sequence[float], limit: int) -> list[RetrievedPassage]:
        """Synchronously execute a nearest-neighbor vector search."""
        table = self._get_table_sync()
        if table is None or limit <= 0:
            return []
        raw_rows = table.search(list(query_vector)).limit(limit).to_list()
        return [_row_to_passage(row) for row in raw_rows]

    def _delete_sync(self, ids: Sequence[str]) -> int:
        """Synchronously delete allowlisted record IDs from LanceDB."""
        table = self._get_table_sync()
        if table is None or not ids:
            return 0
        safe_ids = [item_id for item_id in ids if _SAFE_ID_RE.fullmatch(item_id)]
        if not safe_ids:
            return 0
        before = int(table.count_rows())
        quoted = ", ".join(f"'{item_id}'" for item_id in safe_ids)
        table.delete(f"id IN ({quoted})")
        after = int(table.count_rows())
        return max(0, before - after)

    def _count_sync(self) -> int:
        """Synchronously return the number of rows in the LanceDB table."""
        table = self._get_table_sync()
        if table is None:
            return 0
        return int(table.count_rows())

    async def upsert(self, records: Sequence[VectorRecord]) -> int:
        """Upsert vector records on a worker thread."""
        return await asyncio.to_thread(self._upsert_sync, records)

    async def search(
        self,
        query_vector: Sequence[float],
        *,
        limit: int = 5,
    ) -> list[RetrievedPassage]:
        """Search for nearest passages on a worker thread."""
        return await asyncio.to_thread(self._search_sync, query_vector, limit)

    async def delete_by_ids(self, ids: Sequence[str]) -> int:
        """Delete records matching ids on a worker thread."""
        return await asyncio.to_thread(self._delete_sync, ids)

    async def count(self) -> int:
        """Return total stored record count on a worker thread."""
        return await asyncio.to_thread(self._count_sync)
