# SPDX-License-Identifier: Apache-2.0
"""Zero-dependency cosine-similarity in-memory vector store for tests and ephemeral sessions."""

from __future__ import annotations

import math
from collections.abc import Sequence

from clinicalgpt.schemas.retrieval import RetrievedPassage
from clinicalgpt.services.retrieval.vector_store.base import VectorRecord


def _cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Compute cosine similarity between two equal-length float sequences."""
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if math.isclose(norm_a, 0.0, abs_tol=1e-12) or math.isclose(norm_b, 0.0, abs_tol=1e-12):
        return 0.0
    return dot / (norm_a * norm_b)


class InMemoryVectorStore:
    """Simple process-local vector store requiring zero disk I/O."""

    def __init__(self) -> None:
        """Initialize an empty in-memory vector record mapping."""
        self._records: dict[str, VectorRecord] = {}

    async def upsert(self, records: Sequence[VectorRecord]) -> int:
        """Insert or overwrite vector records keyed by passage ID."""
        for rec in records:
            self._records[rec.passage.id] = rec
        return len(records)

    async def search(
        self,
        query_vector: Sequence[float],
        *,
        limit: int = 5,
    ) -> list[RetrievedPassage]:
        """Rank stored passages by cosine similarity and return the top limit."""
        scored = [
            (rec.passage, _cosine_similarity(query_vector, rec.vector))
            for rec in self._records.values()
        ]
        scored.sort(key=lambda item: (-item[1], item[0].id))
        return [
            passage.model_copy(update={"score": round(score, 6)})
            for passage, score in scored[: max(0, limit)]
        ]

    async def delete_by_ids(self, ids: Sequence[str]) -> int:
        """Remove stored records whose IDs appear in ids."""
        deleted = 0
        for item_id in ids:
            if self._records.pop(item_id, None) is not None:
                deleted += 1
        return deleted

    async def count(self) -> int:
        """Return the number of stored vector records."""
        return len(self._records)
