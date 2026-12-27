# SPDX-License-Identifier: Apache-2.0
"""Hardened FastAPI application factory with lifespan, security middleware, and /api/v1."""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp

from clinicalgpt import __version__
from clinicalgpt.api import auth, chat, conversations, documents, health, terms
from clinicalgpt.config.settings import AuthMode, ExecutionMode, Settings, get_settings
from clinicalgpt.providers.base import ProviderNotReadyError
from clinicalgpt.providers.registry import ProviderRegistry, build_provider_registry
from clinicalgpt.schemas.errors import ErrorResponse
from clinicalgpt.security.auth import HostAllowlistMiddleware
from clinicalgpt.security.crypto import EnvelopeCipher
from clinicalgpt.security.egress import SafeEgressClient
from clinicalgpt.security.headers import SecurityHeadersMiddleware
from clinicalgpt.security.logging import configure_logging, get_logger, set_request_id
from clinicalgpt.security.oidc import OIDCClient
from clinicalgpt.security.rate_limit import BoundedRateLimiter
from clinicalgpt.security.stores import (
    ChatStore,
    EphemeralChatStore,
    InMemorySessionStore,
    SessionStore,
    SQLiteEncryptedChatStore,
    SQLiteEncryptedSessionStore,
)
from clinicalgpt.services.chat_service import ChatService
from clinicalgpt.services.document_service import DocumentService
from clinicalgpt.services.retrieval.connectors import (
    EuropePMCConnector,
    KnowledgeConnector,
    MedlinePlusConnector,
    PubMedConnector,
)
from clinicalgpt.services.retrieval.service import RetrievalService
from clinicalgpt.services.retrieval.vector_store import InMemoryVectorStore, LanceDBVectorStore
from clinicalgpt.services.term_service import TermService

logger = get_logger("app")

_DEFAULT_STATIC_DIR = Path(__file__).resolve().parent / "static"


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Assigns opaque request_id, logs sanitized request metadata, enforces rate limit."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        rate_limiter: BoundedRateLimiter,
        trust_proxy_headers: bool = False,
    ) -> None:
        """Initialize the middleware with a bounded rate limiter and proxy trust flag."""
        super().__init__(app)
        self._limiter = rate_limiter
        self._trust_proxy_headers = trust_proxy_headers

    def _client_key(self, request: Request) -> str:
        """Return the client address used as the rate-limiter bucket key."""
        if self._trust_proxy_headers:
            forwarded = request.headers.get("x-forwarded-for", "")
            first_ip = forwarded.split(",", 1)[0].strip()
            if first_ip:
                return first_ip
        return request.client.host if request.client else "unknown"

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """Attach a request ID, enforce API rate limits, and emit sanitized access logs."""
        req_id = uuid.uuid4().hex
        set_request_id(req_id)
        started = time.monotonic()

        # Skip rate limiting for lightweight liveness probe
        if request.url.path.startswith("/api/v1/") and request.url.path != "/api/v1/health/live":
            allowed, retry_after = self._limiter.allow(self._client_key(request))
            if not allowed:
                payload = ErrorResponse(
                    code="rate_limit_exceeded",
                    message="Too many requests; please retry shortly",
                    request_id=req_id,
                )
                resp = JSONResponse(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    content=payload.model_dump(),
                    headers={"Retry-After": str(max(1, int(retry_after) + 1))},
                )
                resp.headers["X-Request-ID"] = req_id
                set_request_id(None)
                return resp

        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
        finally:
            latency_ms = int((time.monotonic() - started) * 1000)
            logger.info(
                "http_request",
                extra={
                    "route": request.url.path,
                    "method": request.method,
                    "status": status_code,
                    "latency_ms": latency_ms,
                },
            )
            set_request_id(None)

        response.headers["X-Request-ID"] = req_id
        return response


def _build_stores(settings: Settings) -> tuple[SessionStore, ChatStore]:
    """Construct ephemeral or encrypted SQLite session and chat stores."""
    if not settings.chat_persistence.enabled:
        return InMemorySessionStore(), EphemeralChatStore()
    keyring = settings.security.resolve_keyring_bytes()
    cipher = EnvelopeCipher(active_key_id=settings.security.master_key_id, keyring=keyring)
    db_path = settings.chat_persistence.sqlite_path
    session_db_path = db_path.with_name(f"{db_path.stem}_sessions{db_path.suffix}")
    return (
        SQLiteEncryptedSessionStore(session_db_path, cipher),
        SQLiteEncryptedChatStore(db_path, cipher),
    )


def _build_retrieval_service(
    settings: Settings,
    providers: ProviderRegistry,
    egress: SafeEgressClient | None,
) -> RetrievalService:
    """Construct the RetrievalService with mock or official medical connectors."""
    if settings.execution_mode == ExecutionMode.MOCK:
        return RetrievalService(
            connectors=(),
            vector_store=InMemoryVectorStore(),
            embedding_provider=providers.embedding,
            reranker_provider=providers.reranker,
        )
    connectors: list[KnowledgeConnector] = []
    if egress is not None:
        api_key = (
            settings.retrieval.ncbi_api_key.get_secret_value()
            if settings.retrieval.ncbi_api_key is not None
            else None
        )
        connectors = [
            PubMedConnector(
                egress,
                tool=settings.retrieval.ncbi_tool,
                email=settings.retrieval.ncbi_email,
                api_key=api_key,
            ),
            EuropePMCConnector(egress),
            MedlinePlusConnector(egress),
        ]
    return RetrievalService(
        connectors=connectors,
        vector_store=LanceDBVectorStore(settings.lancedb_path),
        embedding_provider=providers.embedding,
        reranker_provider=providers.reranker,
    )


def _register_exception_handlers(app: FastAPI) -> None:
    """Register sanitized JSON exception handlers on the FastAPI app."""

    @app.exception_handler(HTTPException)
    @app.exception_handler(StarletteHTTPException)
    async def _http_exc_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        """Return a structured JSON error for HTTP exceptions."""
        del request
        from clinicalgpt.security.logging import get_request_id

        rid = get_request_id()
        safe_message = exc.detail if isinstance(exc.detail, str) else "Request failed"
        body = ErrorResponse(
            code=f"http_{exc.status_code}",
            message=safe_message[:512],
            request_id=rid,
        )
        return JSONResponse(status_code=exc.status_code, content=body.model_dump())

    @app.exception_handler(RequestValidationError)
    async def _validation_exc_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        """Return a sanitized 422 response for request validation errors."""
        del request, exc
        from clinicalgpt.security.logging import get_request_id

        body = ErrorResponse(
            code="validation_error",
            message="Request payload validation failed",
            request_id=get_request_id(),
        )
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=body.model_dump(),
        )

    @app.exception_handler(ProviderNotReadyError)
    async def _provider_not_ready_handler(
        request: Request, exc: ProviderNotReadyError
    ) -> JSONResponse:
        """Return a 503 response when a required model provider is unavailable."""
        del request
        from clinicalgpt.security.logging import get_request_id

        logger.warning("provider_unavailable", extra={"error_type": type(exc).__name__})
        body = ErrorResponse(
            code="provider_unavailable",
            message="Required model provider is temporarily unavailable",
            request_id=get_request_id(),
        )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=body.model_dump(),
        )

    @app.exception_handler(Exception)
    async def _unhandled_exc_handler(request: Request, exc: Exception) -> JSONResponse:
        """Return a generic 500 response without leaking exception details."""
        del request
        from clinicalgpt.security.logging import get_request_id

        # Never leak raw str(exc) or stack traces to clients or logs
        logger.error("unhandled_exception", extra={"error_type": type(exc).__name__})
        body = ErrorResponse(
            code="internal_error",
            message="An internal error occurred",
            request_id=get_request_id(),
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=body.model_dump(),
        )


@dataclass(frozen=True)
class _OwnedResources:
    """Resources created by create_app that must be closed on shutdown."""

    providers: ProviderRegistry | None
    egress: SafeEgressClient | None
    oidc: OIDCClient | None
    stores: tuple[SessionStore, ChatStore]


@dataclass(frozen=True)
class _RuntimeOverrides:
    """Caller-supplied dependency overrides passed to create_app."""

    providers: ProviderRegistry | None = None
    session_store: SessionStore | None = None
    chat_store: ChatStore | None = None
    oidc_client: OIDCClient | None = None
    retrieval_service: RetrievalService | None = None


@dataclass(frozen=True)
class _RuntimeDependencies:
    """Resolved core runtime dependencies and shutdown ownership tracking."""

    providers: ProviderRegistry
    session_store: SessionStore
    chat_store: ChatStore
    oidc_client: OIDCClient | None
    retrieval_service: RetrievalService
    owned: _OwnedResources


@dataclass(frozen=True)
class _AppServices:
    """Application-layer services wired onto FastAPI app.state."""

    term_service: TermService
    document_service: DocumentService
    chat_service: ChatService


def _resolve_stores(
    settings: Settings,
    session_store: SessionStore | None,
    chat_store: ChatStore | None,
) -> tuple[SessionStore, ChatStore]:
    """Return caller-provided stores or build default ephemeral/SQLite stores."""
    if session_store is not None and chat_store is not None:
        return session_store, chat_store
    default_session, default_chat = _build_stores(settings)
    return session_store or default_session, chat_store or default_chat


def _build_oidc_client(settings: Settings, oidc_client: OIDCClient | None) -> OIDCClient | None:
    """Return the supplied OIDC client or initialize one when AuthMode.OIDC is active."""
    if oidc_client is not None:
        return oidc_client
    if settings.auth_mode == AuthMode.OIDC:
        return OIDCClient(settings.oidc)
    return None


def _build_lifespan(
    owned: _OwnedResources,
) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    """Create the FastAPI lifespan context manager that closes owned resources."""

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        """Close owned providers, egress client, OIDC client, and stores on shutdown."""
        try:
            yield
        finally:
            if owned.providers is not None:
                await owned.providers.aclose()
            if owned.egress is not None:
                await owned.egress.aclose()
            if owned.oidc is not None:
                await owned.oidc.aclose()
            for store in owned.stores:
                closer = getattr(store, "close", None)
                if callable(closer):
                    closer()

    return lifespan


def _build_egress_client(settings: Settings) -> SafeEgressClient:
    """Construct the SSRF-hardened outbound HTTP client from retrieval settings."""
    retrieval = settings.retrieval
    return SafeEgressClient(
        allowed_hosts=retrieval.allowed_hosts,
        connect_timeout_s=retrieval.connect_timeout_s,
        read_timeout_s=retrieval.read_timeout_s,
        max_response_bytes=retrieval.max_response_bytes,
        per_host_rpm=retrieval.per_host_rpm,
        circuit_breaker_failures=retrieval.circuit_breaker_failures,
        circuit_breaker_cooldown_s=retrieval.circuit_breaker_cooldown_s,
        user_agent=retrieval.user_agent,
    )


def _mount_static_frontend(app: FastAPI, static_dir: Path | None) -> None:
    """Mount static frontend assets and serve index.html safely via StaticFiles."""
    resolved_static = static_dir or _DEFAULT_STATIC_DIR
    if not resolved_static.is_dir():
        return
    static_app = StaticFiles(directory=str(resolved_static))
    app.mount("/static", static_app, name="static")
    if (resolved_static / "index.html").is_file():

        @app.get("/", include_in_schema=False)
        async def serve_index(request: Request) -> Response:
            """Serve the single-page frontend index.html file."""
            return await static_app.get_response("index.html", request.scope)


def _configure_middlewares_and_routes(
    app: FastAPI,
    settings: Settings,
    static_dir: Path | None,
) -> None:
    """Attach security/CORS middleware (CORS outermost), error handlers, and routes."""
    app.add_middleware(
        RequestContextMiddleware,
        rate_limiter=BoundedRateLimiter(
            max_requests=settings.security.rate_limit_rpm,
            window_seconds=60.0,
            max_clients=settings.security.rate_limit_max_clients,
        ),
        trust_proxy_headers=settings.security.trust_proxy_headers,
    )
    app.add_middleware(
        HostAllowlistMiddleware,
        allowed_hosts=settings.security.allowed_hosts,
    )
    # Applied inside CORSMiddleware so CSP/nosniff/no-store apply even to 400/429/500 responses
    app.add_middleware(SecurityHeadersMiddleware)
    # Added last (outermost) per FastAPI/Starlette convention so CORS headers apply uniformly
    # Strict CORS (no wildcard origins allowed by SecurityConfig)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.security.allowed_origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-CSRF-Token"],
    )

    _register_exception_handlers(app)

    for router in (
        health.router,
        auth.router,
        chat.router,
        documents.router,
        terms.router,
        conversations.router,
    ):
        app.include_router(router)

    _mount_static_frontend(app, static_dir)


def _build_runtime_dependencies(
    settings: Settings,
    overrides: _RuntimeOverrides,
) -> _RuntimeDependencies:
    """Resolve providers, stores, OIDC client, retrieval service, and ownership."""
    active_providers = overrides.providers or build_provider_registry(settings)
    active_session_store, active_chat_store = _resolve_stores(
        settings, overrides.session_store, overrides.chat_store
    )
    active_oidc = _build_oidc_client(settings, overrides.oidc_client)
    egress_client = (
        _build_egress_client(settings)
        if overrides.retrieval_service is None and settings.execution_mode != ExecutionMode.MOCK
        else None
    )
    active_retrieval = overrides.retrieval_service or _build_retrieval_service(
        settings, active_providers, egress_client
    )
    owned = _OwnedResources(
        providers=active_providers if overrides.providers is None else None,
        egress=egress_client,
        oidc=active_oidc if overrides.oidc_client is None else None,
        stores=(active_session_store, active_chat_store),
    )
    return _RuntimeDependencies(
        providers=active_providers,
        session_store=active_session_store,
        chat_store=active_chat_store,
        oidc_client=active_oidc,
        retrieval_service=active_retrieval,
        owned=owned,
    )


def _build_app_services(settings: Settings, deps: _RuntimeDependencies) -> _AppServices:
    """Construct domain services wired onto app.state."""
    term_service = TermService(deps.providers.bioner, showcase_mode=settings.showcase_mode)
    is_remote_mode = not deps.providers.phi_safe_local
    document_service = DocumentService(
        upload_config=settings.upload,
        ocr_provider=deps.providers.ocr,
        vision_provider=deps.providers.vision,
        term_service=term_service,
        is_remote_mode=is_remote_mode,
        showcase_mode=settings.showcase_mode,
    )
    chat_service = ChatService(
        llm=deps.providers.llm,
        retrieval_service=deps.retrieval_service,
        term_service=term_service,
        chat_store=deps.chat_store,
        persistence_config=settings.chat_persistence,
        is_remote_mode=is_remote_mode,
        search_web_default=settings.retrieval.search_web_default,
        showcase_mode=settings.showcase_mode,
        showcase_max_tokens=settings.showcase_max_tokens,
        showcase_mock_fallback=settings.showcase_mock_fallback,
    )
    return _AppServices(
        term_service=term_service,
        document_service=document_service,
        chat_service=chat_service,
    )


def _attach_app_state(
    app: FastAPI,
    settings: Settings,
    deps: _RuntimeDependencies,
    services: _AppServices,
) -> None:
    """Bind resolved settings, dependencies, and services onto app.state."""
    app.state.settings = settings
    app.state.providers = deps.providers
    app.state.session_store = deps.session_store
    app.state.chat_store = deps.chat_store
    app.state.oidc_client = deps.oidc_client
    app.state.retrieval_service = deps.retrieval_service
    app.state.term_service = services.term_service
    app.state.document_service = services.document_service
    app.state.chat_service = services.chat_service


def create_app(
    settings: Settings | None = None,
    *,
    providers: ProviderRegistry | None = None,
    session_store: SessionStore | None = None,
    chat_store: ChatStore | None = None,
    oidc_client: OIDCClient | None = None,
    retrieval_service: RetrievalService | None = None,
    static_dir: Path | None = None,
) -> FastAPI:
    """Create configured hardened FastAPI application instance."""
    resolved_settings = settings or get_settings()
    configure_logging(resolved_settings.log_level)

    deps = _build_runtime_dependencies(
        resolved_settings,
        _RuntimeOverrides(
            providers=providers,
            session_store=session_store,
            chat_store=chat_store,
            oidc_client=oidc_client,
            retrieval_service=retrieval_service,
        ),
    )
    services = _build_app_services(resolved_settings, deps)

    app = FastAPI(
        title="ClinicalGPT",
        version=__version__,
        docs_url="/api/v1/docs" if resolved_settings.security.debug else None,
        redoc_url=None,
        openapi_url="/api/v1/openapi.json" if resolved_settings.security.debug else None,
        lifespan=_build_lifespan(deps.owned),
    )
    _attach_app_state(app, resolved_settings, deps, services)
    _configure_middlewares_and_routes(app, resolved_settings, static_dir)
    return app


_default_app: FastAPI | None = None


def __getattr__(name: str) -> FastAPI:
    """Lazily instantiate the default FastAPI app when accessed as module attribute."""
    global _default_app
    if name == "app":
        if _default_app is None:
            _default_app = create_app()
        return _default_app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
