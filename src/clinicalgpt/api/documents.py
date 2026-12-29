# SPDX-License-Identifier: Apache-2.0
"""POST /api/v1/documents multipart upload endpoint guarded by RBAC and magic bytes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status

from clinicalgpt.api.deps import get_document_service, get_settings_dep
from clinicalgpt.config.settings import Settings
from clinicalgpt.schemas.auth import Role
from clinicalgpt.schemas.documents import DocumentAnalysisResponse
from clinicalgpt.security.auth import require_role, verify_csrf_and_origin
from clinicalgpt.security.logging import get_request_id
from clinicalgpt.security.uploads import UploadValidationError
from clinicalgpt.services.document_service import DocumentService
from clinicalgpt.services.parsers.text_parser import ParseError

router = APIRouter(prefix="/api/v1", tags=["documents"])


async def _ensure_uploads_permitted(file: UploadFile, settings: Settings) -> None:
    """Reject uploads with HTTP 403 when disabled in public showcase mode."""
    if settings.showcase_mode and not settings.showcase_allow_uploads:
        await file.close()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Document uploads are disabled in public showcase mode",
        )


async def _read_upload_bounded(file: UploadFile, max_bytes: int) -> bytes:
    """Stream upload chunks up to max_bytes, raising HTTP 413 on overflow."""
    chunks: list[bytes] = []
    total = 0
    try:
        while chunk := await file.read(65_536):
            total += len(chunk)
            if total > max_bytes:
                raise HTTPException(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail=f"Uploaded file exceeds maximum size of {max_bytes} bytes",
                )
            chunks.append(chunk)
    finally:
        await file.close()
    return b"".join(chunks)


@router.post(
    "/documents",
    response_model=DocumentAnalysisResponse,
    dependencies=[Depends(verify_csrf_and_origin), Depends(require_role(Role.UPLOADER))],
)
async def upload_document(
    file: UploadFile = File(...),  # noqa: B008
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    document_service: DocumentService = Depends(get_document_service),  # noqa: B008
) -> DocumentAnalysisResponse:
    """Validate and process an uploaded PDF, image, TXT, CSV, JSON, or optional Office file."""
    await _ensure_uploads_permitted(file, settings)
    raw_bytes = await _read_upload_bounded(file, settings.upload.max_bytes)
    try:
        return await document_service.process_upload(
            filename=file.filename or "upload",
            data=raw_bytes,
            declared_content_type=file.content_type,
            request_id=get_request_id(),
        )
    except (UploadValidationError, ParseError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
