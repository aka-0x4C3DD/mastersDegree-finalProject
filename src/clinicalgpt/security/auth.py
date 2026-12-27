# SPDX-License-Identifier: Apache-2.0
"""FastAPI auth dependencies, RBAC guards, Host allowlist, CSRF and Origin verification."""

from __future__ import annotations

import hmac
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request, Response, status
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse
from starlette.types import ASGIApp

from clinicalgpt.config.settings import AuthMode, Settings, is_loopback_host
from clinicalgpt.schemas.auth import Role, UserPrincipal
from clinicalgpt.security.stores import SessionRecord, SessionStore

SESSION_COOKIE_BASE = "clinicalgpt_session"
CSRF_COOKIE_BASE = "clinicalgpt_csrf"
CSRF_HEADER_NAME = "X-CSRF-Token"

_STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def session_cookie_name(*, secure: bool) -> str:
    """Use __Host- prefix on HTTPS cookies per RFC 6265bis."""
    return f"__Host-{SESSION_COOKIE_BASE}" if secure else SESSION_COOKIE_BASE


def csrf_cookie_name(*, secure: bool) -> str:
    """Return the CSRF cookie name, using the __Host- prefix on HTTPS."""
    return f"__Host-{CSRF_COOKIE_BASE}" if secure else CSRF_COOKIE_BASE


def set_session_cookies(
    response: Response,
    session: SessionRecord,
    *,
    secure: bool,
    max_age_seconds: int,
) -> None:
    """Attach HttpOnly; SameSite=Strict session cookie + readable double-submit CSRF cookie."""
    response.set_cookie(
        key=session_cookie_name(secure=secure),
        value=session.session_id,
        max_age=max_age_seconds,
        httponly=True,
        secure=secure,
        samesite="strict",
        path="/",
    )
    # Intentional OWASP double-submit CSRF cookie: readable by JS (paired with HttpOnly session).
    response.set_cookie(  # NOSONAR
        key=csrf_cookie_name(secure=secure),
        value=session.csrf_token,
        max_age=max_age_seconds,
        httponly=False,
        secure=secure,
        samesite="strict",
        path="/",
    )


def clear_session_cookies(response: Response, *, secure: bool) -> None:
    """Expire both session and CSRF cookies immediately."""
    for name in (session_cookie_name(secure=secure), csrf_cookie_name(secure=secure)):
        response.delete_cookie(
            key=name,
            path="/",
            secure=secure,
            samesite="strict",
        )


def _normalize_host_header(host_header: str) -> str:
    """Extract a lowercased hostname without port or IPv6 brackets."""
    raw = host_header.strip().lower()
    if raw.startswith("["):
        end = raw.find("]")
        return raw[1:end] if end != -1 else raw
    return raw.rsplit(":", 1)[0] if ":" in raw else raw


class HostAllowlistMiddleware(BaseHTTPMiddleware):
    """Rejects unexpected Host headers to defeat DNS rebinding attacks."""

    def __init__(self, app: ASGIApp, allowed_hosts: tuple[str, ...]) -> None:
        """Initialize the middleware with a normalized set of allowed hostnames."""
        super().__init__(app)
        self._allowed = {h.strip().lower().strip("[]") for h in allowed_hosts if h.strip()}

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """Block requests whose Host header is missing or not in the allowlist."""
        host_header = request.headers.get("host", "")
        hostname = _normalize_host_header(host_header)
        if not hostname or hostname not in self._allowed:
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content={"code": "invalid_host", "message": "Invalid Host header"},
            )
        return await call_next(request)


def _get_settings_from_app(request: Request) -> Settings:
    """Fetch application Settings from FastAPI app.state."""
    return request.app.state.settings  # type: ignore[no-any-return]


def _get_session_store_from_app(request: Request) -> SessionStore:
    """Fetch the SessionStore from FastAPI app.state."""
    return request.app.state.session_store  # type: ignore[no-any-return]


def _extract_session_id(request: Request, *, secure: bool) -> str | None:
    """Extract the active session ID cookie value from the request."""
    sid = request.cookies.get(session_cookie_name(secure=secure))
    if sid:
        return sid
    if secure:
        return request.cookies.get(f"__Host-{SESSION_COOKIE_BASE}")
    return request.cookies.get(SESSION_COOKIE_BASE)


def get_optional_session(request: Request) -> SessionRecord | None:
    """Return active server-side session record if present and unexpired."""
    settings = _get_settings_from_app(request)
    store = _get_session_store_from_app(request)
    sid = _extract_session_id(request, secure=settings.oidc.cookie_secure)
    if not sid:
        return None
    return store.get(sid)


def _origin_matches_allowlist(origin: str, allowed_origins: tuple[str, ...]) -> bool:
    """Return True when the normalized HTTP(S) Origin exactly matches an allowed entry."""
    parsed = urlsplit(origin.strip())
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return False
    normalized = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
    return any(normalized == a.strip().lower().rstrip("/") for a in allowed_origins)


def _verify_request_origin(request: Request, allowed_origins: tuple[str, ...]) -> None:
    """Verify Sec-Fetch-Site and Origin headers against allowed_origins."""
    sec_fetch_site = request.headers.get("sec-fetch-site", "").lower().strip()
    if sec_fetch_site and sec_fetch_site not in {"same-origin", "none"}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cross-site request blocked",
        )
    origin = request.headers.get("origin")
    if origin and not _origin_matches_allowlist(origin, allowed_origins):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Request Origin is not allowed",
        )


def _verify_double_submit_csrf(request: Request, *, cookie_secure: bool) -> None:
    """Verify authenticated session and matching double-submit CSRF header and cookie."""
    session = get_optional_session(request)
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    header_token = request.headers.get(CSRF_HEADER_NAME, "")
    cookie_token = request.cookies.get(csrf_cookie_name(secure=cookie_secure), "")
    if (
        not header_token
        or not cookie_token
        or not hmac.compare_digest(header_token, session.csrf_token)
        or not hmac.compare_digest(cookie_token, session.csrf_token)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid or missing CSRF token",
        )


def verify_csrf_and_origin(request: Request) -> None:
    """Enforce Origin/Sec-Fetch-Site and double-submit CSRF validation on state changes."""
    if request.method.upper() not in _STATE_CHANGING_METHODS:
        return

    settings = _get_settings_from_app(request)
    _verify_request_origin(request, settings.security.allowed_origins)
    if settings.auth_mode == AuthMode.OIDC:
        _verify_double_submit_csrf(request, cookie_secure=settings.oidc.cookie_secure)


def get_current_principal(request: Request) -> UserPrincipal:
    """Resolve authenticated UserPrincipal (loopback implicit only in LOCAL_LOOPBACK mode)."""
    settings = _get_settings_from_app(request)
    if settings.auth_mode == AuthMode.LOCAL_LOOPBACK:
        client_host = request.client.host if request.client else ""
        if client_host and client_host != "testclient" and not is_loopback_host(client_host):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Loopback-only access denied",
            )
        return UserPrincipal(
            user_id="local-loopback",
            roles=frozenset({Role.ADMIN, Role.UPLOADER, Role.READER}),
            auth_method="local_loopback",
            display_name="Local User",
            persistence_opt_in=False,
        )

    session = get_optional_session(request)
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    return UserPrincipal(
        user_id=session.user_id,
        roles=session.roles,
        auth_method="oidc",
        display_name=session.display_name,
        email=session.email,
        session_id=session.session_id,
        persistence_opt_in=session.persistence_opt_in,
    )


def require_role(
    required: Role,
) -> Callable[[UserPrincipal], UserPrincipal]:
    """Build a FastAPI dependency enforcing minimum RBAC role."""

    def _dependency(
        principal: UserPrincipal = Depends(get_current_principal),  # noqa: B008
    ) -> UserPrincipal:
        """Raise HTTP 403 unless the current principal holds the required role."""
        if not principal.has_role(required):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Role '{required.value}' required",
            )
        return principal

    return _dependency
