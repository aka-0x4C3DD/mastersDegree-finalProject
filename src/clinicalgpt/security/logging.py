# SPDX-License-Identifier: Apache-2.0
"""Single structured JSON logger with opaque request_id and defense-in-depth redaction."""

from __future__ import annotations

import json
import logging
import re
import sys
from collections.abc import Mapping
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

_REQUEST_ID_VAR: ContextVar[str | None] = ContextVar("clinicalgpt_request_id", default=None)

ALLOWLISTED_LOG_FIELDS: frozenset[str] = frozenset(
    {
        "route",
        "method",
        "status",
        "latency_ms",
        "bytes_in",
        "bytes_out",
        "token_count",
        "model_id",
        "backend_mode",
        "error_code",
        "error_type",
        "event",
        "provider",
        "host",
        "user_id_hash",
        "role",
        "count",
    }
)

_REDACTION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9\-._~+/]+=*"), "Bearer [REDACTED]"),
    (re.compile(r"\bhf_[A-Za-z0-9]{10,}\b"), "[REDACTED_HF_TOKEN]"),
    (re.compile(r"\bsk-[A-Za-z0-9\-_]{16,}\b"), "[REDACTED_API_KEY]"),
    (
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        "[REDACTED_EMAIL]",
    ),
    (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[REDACTED_SSN]"),
    (
        re.compile(r"(?i)\b(?:mrn|patient[\s_-]*+id|dob)\s*+(?:[:=#]\s*+)?[\w/\-]++"),
        "[REDACTED_PHI]",
    ),
    (
        re.compile(
            r"(?i)\b(?:authorization|cookie|set-cookie|api[_-]?key|token|secret)\s*[:=]\s*\S+"
        ),
        "[REDACTED_SECRET]",
    ),
    (
        re.compile(r"\b(?:\+?\d{1,3}[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}\b"),
        "[REDACTED_PHONE]",
    ),
)

_CONFIGURED = False


def set_request_id(request_id: str | None) -> None:
    """Set opaque request ID for the current async/thread context."""
    _REQUEST_ID_VAR.set(request_id)


def get_request_id() -> str | None:
    """Return current context's opaque request ID."""
    return _REQUEST_ID_VAR.get()


def redact_sensitive_text(text: str) -> str:
    """Apply defense-in-depth scrubbing of tokens, credentials, and obvious PHI markers."""
    scrubbed = text
    for pattern, replacement in _REDACTION_PATTERNS:
        scrubbed = pattern.sub(replacement, scrubbed)
    return scrubbed


def _sanitize_log_field(value: object) -> Any:
    """Redact string or non-scalar log field values while keeping safe scalars intact."""
    if isinstance(value, str):
        return redact_sensitive_text(value)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return redact_sensitive_text(str(value))


def _extract_allowlisted_fields(record: logging.LogRecord) -> dict[str, Any]:
    """Extract and sanitize allowlisted extra fields present on a LogRecord."""
    return {
        key: _sanitize_log_field(getattr(record, key))
        for key in ALLOWLISTED_LOG_FIELDS
        if hasattr(record, key)
    }


def _redact_arg_value(value: object) -> object:
    """Redact sensitive text inside string log arguments while leaving non-strings intact."""
    return redact_sensitive_text(value) if isinstance(value, str) else value


def _redact_log_args(
    args: tuple[object, ...] | Mapping[str, object],
) -> tuple[object, ...] | Mapping[str, object]:
    """Redact string values inside dict or tuple log format arguments."""
    if isinstance(args, dict):
        return {k: _redact_arg_value(v) for k, v in args.items()}
    if isinstance(args, tuple):
        return tuple(_redact_arg_value(a) for a in args)
    return args


class RedactingJsonFormatter(logging.Formatter):
    """Formats log records as single-line JSON with allowlisted fields only."""

    def format(self, record: logging.LogRecord) -> str:
        """Serialize a log record to redacted single-line JSON with allowlisted fields."""
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_sensitive_text(record.getMessage()),
        }
        req_id = getattr(record, "request_id", None) or get_request_id()
        if req_id:
            payload["request_id"] = req_id

        payload.update(_extract_allowlisted_fields(record))

        if record.exc_info and record.exc_info[0] is not None:
            # Log exception class name only; never dump raw exception strings that may contain PHI.
            payload["error_type"] = record.exc_info[0].__name__

        return json.dumps(payload, separators=(",", ":"), ensure_ascii=True)


class PHIRedactionFilter(logging.Filter):
    """Secondary filter scrubbing record.msg/args before formatting."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Redact sensitive patterns from record.msg and record.args in place."""
        if isinstance(record.msg, str):
            record.msg = redact_sensitive_text(record.msg)
        if record.args:
            record.args = _redact_log_args(record.args)
        return True


def configure_logging(level: str = "INFO", *, force: bool = False) -> None:
    """Configure a single structured JSON handler on stdout."""
    global _CONFIGURED
    if _CONFIGURED and not force:
        return

    root = logging.getLogger("clinicalgpt")
    root.handlers.clear()
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(RedactingJsonFormatter())
    handler.addFilter(PHIRedactionFilter())
    root.addHandler(handler)
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    root.propagate = False
    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    """Return a child logger scoped under the 'clinicalgpt' hierarchy."""
    if name.startswith("clinicalgpt"):
        return logging.getLogger(name)
    return logging.getLogger(f"clinicalgpt.{name}")
