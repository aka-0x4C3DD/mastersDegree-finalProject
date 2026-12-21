# SPDX-License-Identifier: Apache-2.0
"""Sanitized client-facing error response schema."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ErrorResponse(BaseModel):
    """Standard error payload (never leaks stack traces or raw exception strings)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=512)
    request_id: str | None = Field(default=None, max_length=128)
