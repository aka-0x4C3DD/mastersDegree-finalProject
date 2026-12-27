# SPDX-License-Identifier: Apache-2.0
"""OIDC login/callback, session introspection, and CSRF-protected logout endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import RedirectResponse

from clinicalgpt.api.deps import (
    get_chat_store,
    get_oidc_client,
    get_session_store,
    get_settings_dep,
)
from clinicalgpt.config.settings import AuthMode, Settings
from clinicalgpt.schemas.auth import AuthSessionResponse, Role
from clinicalgpt.security.auth import (
    clear_session_cookies,
    get_optional_session,
    set_session_cookies,
    verify_csrf_and_origin,
)
from clinicalgpt.security.oidc import OIDCClient, OIDCError
from clinicalgpt.security.stores import ChatStore, SessionStore

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


@router.get("/me", response_model=AuthSessionResponse)
async def auth_me(
    request: Request,
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
) -> AuthSessionResponse:
    """Return safe current session metadata (never exposes OAuth tokens)."""
    if settings.auth_mode == AuthMode.LOCAL_LOOPBACK:
        return AuthSessionResponse(
            authenticated=True,
            auth_mode=settings.auth_mode.value,
            user_id="local-loopback",
            display_name="Local User",
            roles=[Role.ADMIN, Role.UPLOADER, Role.READER],
            persistence_available=False,
            persistence_opt_in=False,
            csrf_token=None,
            showcase_mode=settings.showcase_mode,
        )

    session = get_optional_session(request)
    if session is None:
        return AuthSessionResponse(
            authenticated=False,
            auth_mode=settings.auth_mode.value,
            persistence_available=settings.chat_persistence.enabled,
            showcase_mode=settings.showcase_mode,
        )
    return AuthSessionResponse(
        authenticated=True,
        auth_mode=settings.auth_mode.value,
        user_id=session.user_id,
        display_name=session.display_name,
        roles=sorted(session.roles, key=lambda r: r.value),
        persistence_available=settings.chat_persistence.enabled,
        persistence_opt_in=session.persistence_opt_in,
        csrf_token=session.csrf_token,
        showcase_mode=settings.showcase_mode,
    )


@router.get("/login")
async def auth_login(
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    oidc_client: OIDCClient | None = Depends(get_oidc_client),  # noqa: B008
) -> RedirectResponse:
    """Initiate OIDC Authorization Code + PKCE S256 redirect flow."""
    if settings.auth_mode != AuthMode.OIDC or oidc_client is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="OIDC login is not enabled",
        )
    try:
        auth_url, _ = await oidc_client.begin_authorization()
    except OIDCError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Authentication provider unavailable",
        ) from exc
    return RedirectResponse(url=auth_url, status_code=status.HTTP_302_FOUND)


@router.get("/callback")
async def auth_callback(
    code: str = Query(min_length=1, max_length=2048),
    state: str = Query(min_length=1, max_length=512),
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    oidc_client: OIDCClient | None = Depends(get_oidc_client),  # noqa: B008
    session_store: SessionStore = Depends(get_session_store),  # noqa: B008
) -> RedirectResponse:
    """Complete OIDC callback, verify JWT + nonce + state, and set __Host- cookies."""
    if settings.auth_mode != AuthMode.OIDC or oidc_client is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="OIDC login is not enabled",
        )
    try:
        session = await oidc_client.complete_callback(
            code=code,
            state=state,
            session_store=session_store,
        )
    except OIDCError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication callback verification failed",
        ) from exc

    response = RedirectResponse(url="/", status_code=status.HTTP_302_FOUND)
    set_session_cookies(
        response,
        session,
        secure=settings.oidc.cookie_secure,
        max_age_seconds=settings.oidc.session_ttl_seconds,
    )
    return response


@router.post("/logout", dependencies=[Depends(verify_csrf_and_origin)])
async def auth_logout(
    request: Request,
    response: Response,
    wipe_history: bool = Query(default=False),
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    session_store: SessionStore = Depends(get_session_store),  # noqa: B008
    chat_store: ChatStore = Depends(get_chat_store),  # noqa: B008
) -> dict[str, object]:
    """Revoke session, expire cookies, and optionally purge user's stored history."""
    deleted_conversations = 0
    if settings.auth_mode == AuthMode.OIDC:
        session = get_optional_session(request)
        if session is not None:
            if wipe_history and chat_store.is_persistent:
                deleted_conversations = chat_store.delete_all_for_user(session.user_id)
            session_store.delete(session.session_id)
        clear_session_cookies(response, secure=settings.oidc.cookie_secure)
    return {"status": "logged_out", "wiped_conversations": deleted_conversations}
