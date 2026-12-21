# SPDX-License-Identifier: Apache-2.0
"""Security controls: auth, OIDC, crypto, encrypted stores, egress, uploads, headers, logging."""

from clinicalgpt.security.clinical_safety import (
    DEFAULT_CLINICAL_DISCLAIMER,
    EMERGENCY_GUIDANCE,
    OCR_VERIFICATION_NOTICE,
    REMOTE_MODE_WARNING,
    build_safety_banner,
    detect_emergency_red_flags,
    verify_cited_ids,
)
from clinicalgpt.security.crypto import EncryptedEnvelope, EnvelopeCipher, KeyringError
from clinicalgpt.security.egress import EgressError, SafeEgressClient, validate_egress_url
from clinicalgpt.security.headers import SecurityHeadersMiddleware, build_csp_header
from clinicalgpt.security.logging import (
    configure_logging,
    get_logger,
    get_request_id,
    redact_sensitive_text,
    set_request_id,
)
from clinicalgpt.security.prompting import (
    build_system_guard,
    strip_invisible_unicode,
    wrap_untrusted_context,
)
from clinicalgpt.security.rate_limit import BoundedRateLimiter
from clinicalgpt.security.stores import (
    ChatStore,
    EphemeralChatStore,
    InMemorySessionStore,
    SessionRecord,
    SessionStore,
    SQLiteEncryptedChatStore,
    SQLiteEncryptedSessionStore,
)
from clinicalgpt.security.uploads import (
    UploadValidationError,
    ValidatedUpload,
    private_temp_dir,
    validate_upload,
)

__all__ = [
    "DEFAULT_CLINICAL_DISCLAIMER",
    "EMERGENCY_GUIDANCE",
    "OCR_VERIFICATION_NOTICE",
    "REMOTE_MODE_WARNING",
    "BoundedRateLimiter",
    "ChatStore",
    "EgressError",
    "EncryptedEnvelope",
    "EnvelopeCipher",
    "EphemeralChatStore",
    "InMemorySessionStore",
    "KeyringError",
    "SQLiteEncryptedChatStore",
    "SQLiteEncryptedSessionStore",
    "SafeEgressClient",
    "SecurityHeadersMiddleware",
    "SessionRecord",
    "SessionStore",
    "UploadValidationError",
    "ValidatedUpload",
    "build_csp_header",
    "build_safety_banner",
    "build_system_guard",
    "configure_logging",
    "detect_emergency_red_flags",
    "get_logger",
    "get_request_id",
    "private_temp_dir",
    "redact_sensitive_text",
    "set_request_id",
    "strip_invisible_unicode",
    "validate_egress_url",
    "validate_upload",
    "verify_cited_ids",
    "wrap_untrusted_context",
]
