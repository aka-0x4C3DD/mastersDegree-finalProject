# SPDX-License-Identifier: Apache-2.0
"""Per-user isolated conversation history endpoints (CSRF-protected deletes, no-store)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response, status

from clinicalgpt.api.deps import get_chat_store
from clinicalgpt.schemas.auth import Role, UserPrincipal
from clinicalgpt.schemas.chat import ConversationDetail, ConversationSummary
from clinicalgpt.security.auth import require_role, verify_csrf_and_origin
from clinicalgpt.security.stores import ChatStore

router = APIRouter(prefix="/api/v1/conversations", tags=["conversations"])


@router.get("", response_model=list[ConversationSummary])
async def list_conversations(
    response: Response,
    principal: UserPrincipal = Depends(require_role(Role.READER)),  # noqa: B008
    chat_store: ChatStore = Depends(get_chat_store),  # noqa: B008
) -> list[ConversationSummary]:
    """List only the authenticated user's unexpired stored conversations."""
    response.headers["Cache-Control"] = "no-store"
    if not chat_store.is_persistent:
        return []
    return chat_store.list_conversations(principal.user_id)


@router.get("/{conversation_id}", response_model=ConversationDetail)
async def get_conversation(
    conversation_id: str,
    response: Response,
    principal: UserPrincipal = Depends(require_role(Role.READER)),  # noqa: B008
    chat_store: ChatStore = Depends(get_chat_store),  # noqa: B008
) -> ConversationDetail:
    """Return a single decrypted conversation strictly owned by principal."""
    response.headers["Cache-Control"] = "no-store"
    if not chat_store.is_persistent:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        )
    detail = chat_store.get_conversation(principal.user_id, conversation_id)
    if detail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        )
    return detail


@router.delete("/{conversation_id}", dependencies=[Depends(verify_csrf_and_origin)])
async def delete_conversation(
    conversation_id: str,
    response: Response,
    principal: UserPrincipal = Depends(require_role(Role.READER)),  # noqa: B008
    chat_store: ChatStore = Depends(get_chat_store),  # noqa: B008
) -> dict[str, object]:
    """Delete a single conversation belonging to principal."""
    response.headers["Cache-Control"] = "no-store"
    if not chat_store.is_persistent:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        )
    deleted = chat_store.delete_conversation(principal.user_id, conversation_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        )
    return {"deleted": True, "conversation_id": conversation_id}


@router.delete("", dependencies=[Depends(verify_csrf_and_origin)])
async def delete_all_conversations(
    response: Response,
    principal: UserPrincipal = Depends(require_role(Role.READER)),  # noqa: B008
    chat_store: ChatStore = Depends(get_chat_store),  # noqa: B008
) -> dict[str, object]:
    """Delete all stored conversations belonging to principal."""
    response.headers["Cache-Control"] = "no-store"
    count = chat_store.delete_all_for_user(principal.user_id) if chat_store.is_persistent else 0
    return {"deleted_count": count}
