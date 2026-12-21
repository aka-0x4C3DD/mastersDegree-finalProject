# SPDX-License-Identifier: Apache-2.0
"""Versioned /api/v1 HTTP routers (zero legacy /api/* aliases)."""

from clinicalgpt.api.deps import (
    get_chat_service,
    get_chat_store,
    get_document_service,
    get_oidc_client,
    get_providers,
    get_session_store,
    get_settings_dep,
    get_term_service,
)

__all__ = [
    "get_chat_service",
    "get_chat_store",
    "get_document_service",
    "get_oidc_client",
    "get_providers",
    "get_session_store",
    "get_settings_dep",
    "get_term_service",
]
