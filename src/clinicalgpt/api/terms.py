# SPDX-License-Identifier: Apache-2.0
"""POST /api/v1/terms biomedical named-entity extraction endpoint."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from clinicalgpt.api.deps import get_term_service
from clinicalgpt.schemas.auth import Role
from clinicalgpt.schemas.medical_terms import TermsRequest, TermsResponse
from clinicalgpt.security.auth import require_role, verify_csrf_and_origin
from clinicalgpt.security.logging import get_request_id
from clinicalgpt.services.term_service import TermService

router = APIRouter(prefix="/api/v1", tags=["terms"])


@router.post(
    "/terms",
    response_model=TermsResponse,
    dependencies=[Depends(verify_csrf_and_origin), Depends(require_role(Role.READER))],
)
async def extract_terms(
    body: TermsRequest,
    term_service: TermService = Depends(get_term_service),  # noqa: B008
) -> TermsResponse:
    """Extract normalized biomedical entities via configured BioNERProvider."""
    try:
        return await term_service.analyze(body.text, request_id=get_request_id())
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
