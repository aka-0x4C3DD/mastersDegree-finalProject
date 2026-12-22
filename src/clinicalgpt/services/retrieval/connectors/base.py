# SPDX-License-Identifier: Apache-2.0
"""Protocol for official medical knowledge API connectors."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from clinicalgpt.schemas.retrieval import RetrievedPassage, SourceType


@runtime_checkable
class KnowledgeConnector(Protocol):
    """Async connector returning provenance-tagged passages from an official API."""

    @property
    def source_type(self) -> SourceType: ...

    async def search(
        self,
        keywords: Sequence[str],
        *,
        max_results: int = 5,
    ) -> list[RetrievedPassage]: ...


def result_list(payload: object, group: str, field: str) -> list[object]:
    """Tolerate null or missing groups without treating a string as a list of IDs."""
    container = payload.get(group) if isinstance(payload, dict) else None
    items = container.get(field) if isinstance(container, dict) else None
    return items if isinstance(items, list) else []
