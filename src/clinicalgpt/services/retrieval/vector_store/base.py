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

    async def upsert(self, records: Sequence[VectorRecord]) -> int: ...

    async def search(
        self,
        query_vector: Sequence[float],
        *,
        limit: int = 5,
    ) -> list[RetrievedPassage]: ...

    async def delete_by_ids(self, ids: Sequence[str]) -> int: ...

    async def count(self) -> int: ...
