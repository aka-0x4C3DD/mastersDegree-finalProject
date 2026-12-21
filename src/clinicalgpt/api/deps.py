# SPDX-License-Identifier: Apache-2.0
"""Typed FastAPI dependency providers pulling runtime objects from app.state."""

from __future__ import annotations

from fastapi import Request

from clinicalgpt.config.settings import Settings
from clinicalgpt.providers.registry import ProviderRegistry
from clinicalgpt.security.oidc import OIDCClient
from clinicalgpt.security.stores import ChatStore, SessionStore
from clinicalgpt.services.chat_service import ChatService
from clinicalgpt.services.document_service import DocumentService
from clinicalgpt.services.term_service import TermService


def get_settings_dep(request: Request) -> Settings:
    return request.app.state.settings  # type: ignore[no-any-return]


def get_providers(request: Request) -> ProviderRegistry:
    return request.app.state.providers  # type: ignore[no-any-return]


def get_chat_service(request: Request) -> ChatService:
    return request.app.state.chat_service  # type: ignore[no-any-return]


def get_document_service(request: Request) -> DocumentService:
    return request.app.state.document_service  # type: ignore[no-any-return]


def get_term_service(request: Request) -> TermService:
    return request.app.state.term_service  # type: ignore[no-any-return]


def get_session_store(request: Request) -> SessionStore:
    return request.app.state.session_store  # type: ignore[no-any-return]


def get_chat_store(request: Request) -> ChatStore:
    return request.app.state.chat_store  # type: ignore[no-any-return]


def get_oidc_client(request: Request) -> OIDCClient | None:
    return request.app.state.oidc_client  # type: ignore[no-any-return]
