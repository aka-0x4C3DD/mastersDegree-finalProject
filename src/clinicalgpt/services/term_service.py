# SPDX-License-Identifier: Apache-2.0
"""Biomedical named-entity extraction service delegating strictly to BioNERProvider."""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from clinicalgpt.providers.base import BioNERProvider
from clinicalgpt.schemas.medical_terms import MedicalEntity, TermsResponse
from clinicalgpt.security.clinical_safety import detect_obvious_phi_markers


def deduplicate_entities(entities: Sequence[MedicalEntity]) -> list[MedicalEntity]:
    """Normalize spans and deduplicate overlapping identical entities keeping highest score."""
    best: dict[tuple[int, int, str, str], MedicalEntity] = {}
    for entity in entities:
        norm_text = " ".join(entity.text.split())
        if not norm_text:
            continue
        norm_label = entity.label.strip().upper()
        key = (entity.start, entity.end, norm_text.lower(), norm_label)
        candidate = entity.model_copy(update={"text": norm_text, "label": norm_label})
        existing = best.get(key)
        if existing is None or candidate.score > existing.score:
            best[key] = candidate
    return sorted(best.values(), key=lambda e: (e.start, e.end, -e.score, e.label))


class TermService:
    """Orchestrates BioNERProvider extraction with normalization and span deduplication."""

    def __init__(self, bioner: BioNERProvider, *, showcase_mode: bool = False) -> None:
        """Initialize the term service with the backing BioNER provider."""
        self._bioner = bioner
        self._showcase_mode = showcase_mode

    async def extract_entities(self, text: str) -> list[MedicalEntity]:
        """Extract and deduplicate biomedical entities from non-blank text."""
        if not text.strip():
            return []
        raw = await self._bioner.extract_entities(text)
        return deduplicate_entities(raw)

    async def analyze(self, text: str, *, request_id: str | None = None) -> TermsResponse:
        """Run entity extraction and wrap results in a TermsResponse payload."""
        if self._showcase_mode and detect_obvious_phi_markers(text):
            raise ValueError(
                "Real patient identifiers (PHI) are prohibited in showcase mode; "
                "use synthetic data only."
            )
        rid = request_id or uuid.uuid4().hex
        entities = await self.extract_entities(text)
        return TermsResponse(
            request_id=rid,
            entities=entities,
            entity_count=len(entities),
            provider_id=self._bioner.provider_id,
        )
