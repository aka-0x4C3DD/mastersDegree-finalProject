# SPDX-License-Identifier: Apache-2.0
"""POST /api/v1/chat endpoint supporting JSON ChatResponse and SSE StreamEvent output."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse

from clinicalgpt.api.deps import get_chat_service
from clinicalgpt.schemas.auth import Role, UserPrincipal
from clinicalgpt.schemas.chat import ChatRequest, ChatResponse
from clinicalgpt.security.auth import require_role, verify_csrf_and_origin
from clinicalgpt.security.logging import get_request_id
from clinicalgpt.services.chat_service import ChatService

router = APIRouter(prefix="/api/v1", tags=["chat"])


def _format_sse(event: str, data: dict[str, object]) -> str:
    """Serialize a named event and JSON payload as a Server-Sent Events frame."""
    payload = json.dumps(data, separators=(",", ":"), ensure_ascii=False)
    return f"event: {event}\ndata: {payload}\n\n"


@router.post("/chat", response_model=None, dependencies=[Depends(verify_csrf_and_origin)])
async def post_chat(
    body: ChatRequest,
    principal: UserPrincipal = Depends(require_role(Role.READER)),  # noqa: B008
    chat_service: ChatService = Depends(get_chat_service),  # noqa: B008
) -> ChatResponse | StreamingResponse:
    """Process a structured clinical education chat turn (JSON or SSE stream)."""
    try:
        chat_service.validate_showcase_input(body)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    req_id = get_request_id()

    if body.stream:

        async def _event_source() -> AsyncIterator[str]:
            """Yield formatted SSE frames for each event from chat_service.stream_chat."""
            async for event in chat_service.stream_chat(
                body,
                principal=principal,
                request_id=req_id,
            ):
                yield _format_sse(event.event, event.data)

        return StreamingResponse(
            _event_source(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-store",
                "X-Accel-Buffering": "no",
            },
        )

    return await chat_service.handle_chat(body, principal=principal, request_id=req_id)
