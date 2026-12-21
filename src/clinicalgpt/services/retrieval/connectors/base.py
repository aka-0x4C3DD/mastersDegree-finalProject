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
