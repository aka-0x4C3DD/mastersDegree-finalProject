# SPDX-License-Identifier: Apache-2.0
"""Hardened FastAPI application factory with lifespan, security middleware, and /api/v1."""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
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

    owns_providers = providers is None
    owns_egress = (
        retrieval_service is None and resolved_settings.execution_mode != ExecutionMode.MOCK
    )
    owns_oidc = oidc_client is None and resolved_settings.auth_mode == AuthMode.OIDC

    active_providers = providers or build_provider_registry(resolved_settings)
    default_session_store, default_chat_store = (
        (session_store, chat_store)
        if (session_store is not None and chat_store is not None)
        else _build_stores(resolved_settings)
    )
    active_session_store = session_store or default_session_store
    active_chat_store = chat_store or default_chat_store
    active_oidc = (
        oidc_client
        if oidc_client is not None
        else (
            OIDCClient(resolved_settings.oidc)
            if resolved_settings.auth_mode == AuthMode.OIDC
            else None
        )
    )

    egress_client: SafeEgressClient | None = (
        SafeEgressClient(
            allowed_hosts=resolved_settings.retrieval.allowed_hosts,
            connect_timeout_s=resolved_settings.retrieval.connect_timeout_s,
            read_timeout_s=resolved_settings.retrieval.read_timeout_s,
            max_response_bytes=resolved_settings.retrieval.max_response_bytes,
            per_host_rpm=resolved_settings.retrieval.per_host_rpm,
            circuit_breaker_failures=resolved_settings.retrieval.circuit_breaker_failures,
            circuit_breaker_cooldown_s=resolved_settings.retrieval.circuit_breaker_cooldown_s,
            user_agent=resolved_settings.retrieval.user_agent,
        )
        if owns_egress
        else None
    )

    active_retrieval = retrieval_service or _build_retrieval_service(
        resolved_settings, active_providers, egress_client
    )
    term_service = TermService(active_providers.bioner)
    is_remote_mode = not active_providers.phi_safe_local
    document_service = DocumentService(
        upload_config=resolved_settings.upload,
        ocr_provider=active_providers.ocr,
        vision_provider=active_providers.vision,
        term_service=term_service,
        is_remote_mode=is_remote_mode,
    )
    chat_service = ChatService(
        llm=active_providers.llm,
        retrieval_service=active_retrieval,
        term_service=term_service,
        chat_store=active_chat_store,
        persistence_config=resolved_settings.chat_persistence,
        is_remote_mode=is_remote_mode,
        search_web_default=resolved_settings.retrieval.search_web_default,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        """Close owned providers, egress client, OIDC client, and stores on shutdown."""
        try:
            yield
        finally:
            if owns_providers:
                await active_providers.aclose()
            if owns_egress and egress_client is not None:
                await egress_client.aclose()
            if owns_oidc and active_oidc is not None:
                await active_oidc.aclose()
            for store in (active_session_store, active_chat_store):
                closer = getattr(store, "close", None)
                if callable(closer):
                    closer()

    app = FastAPI(
        title="ClinicalGPT",
        version=__version__,
        docs_url="/api/v1/docs" if resolved_settings.security.debug else None,
        redoc_url=None,
        openapi_url="/api/v1/openapi.json" if resolved_settings.security.debug else None,
        lifespan=lifespan,
    )

    app.state.settings = resolved_settings
    app.state.providers = active_providers
    app.state.session_store = active_session_store
    app.state.chat_store = active_chat_store
    app.state.oidc_client = active_oidc
    app.state.retrieval_service = active_retrieval
    app.state.term_service = term_service
    app.state.document_service = document_service
    app.state.chat_service = chat_service

    app.add_middleware(
        RequestContextMiddleware,
        rate_limiter=BoundedRateLimiter(
            max_requests=resolved_settings.security.rate_limit_rpm,
            window_seconds=60.0,
            max_clients=resolved_settings.security.rate_limit_max_clients,
        ),
        trust_proxy_headers=resolved_settings.security.trust_proxy_headers,
    )
    app.add_middleware(
        HostAllowlistMiddleware,
        allowed_hosts=resolved_settings.security.allowed_hosts,
    )
    # Applied inside CORSMiddleware so CSP/nosniff/no-store apply even to 400/429/500 responses
    app.add_middleware(SecurityHeadersMiddleware)
    # Added last (outermost) per FastAPI/Starlette convention so CORS headers apply uniformly
    # Strict CORS (no wildcard origins allowed by SecurityConfig)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(resolved_settings.security.allowed_origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-CSRF-Token"],
    )

    _register_exception_handlers(app)

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(chat.router)
    app.include_router(documents.router)
    app.include_router(terms.router)
    app.include_router(conversations.router)

    resolved_static = static_dir or _DEFAULT_STATIC_DIR
    if resolved_static.is_dir():
        app.mount("/static", StaticFiles(directory=str(resolved_static)), name="static")
        index_file = resolved_static / "index.html"
        if index_file.is_file():

            @app.get("/", include_in_schema=False)
            async def serve_index() -> FileResponse:
                """Serve the single-page frontend index.html file."""
                return FileResponse(str(index_file))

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
