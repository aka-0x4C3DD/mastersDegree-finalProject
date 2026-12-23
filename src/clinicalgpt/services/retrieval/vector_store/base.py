# SPDX-License-Identifier: Apache-2.0
"""Protocol and record type for embedded vector retrieval stores."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from clinicalgpt.schemas.retrieval import RetrievedPassage


@dataclass(frozen=True)
class VectorRecord:
    """Embedded passage stored in LanceDB or in-memory vector store."""

    passage: RetrievedPassage
    vector: Sequence[float]


@runtime_checkable
class VectorStore(Protocol):
    """Minimal upsert/search/delete interface over dense vectors."""

    async def upsert(self, records: Sequence[VectorRecord]) -> int:
        """Insert or replace embedded records and return the count written."""
        ...

    async def search(
        self,
        query_vector: Sequence[float],
        *,
        limit: int = 5,
    ) -> list[RetrievedPassage]:
        """Return up to limit passages closest to query_vector."""
        ...

    async def delete_by_ids(self, ids: Sequence[str]) -> int:
        """Delete stored records matching ids and return the count removed."""
        ...

    async def count(self) -> int:
        """Return the total number of stored records."""
        ...
