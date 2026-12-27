# SPDX-License-Identifier: Apache-2.0
"""Authentication, RBAC role, and user principal schemas."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class Role(StrEnum):
    """Role-based access control roles ordered by privilege."""

    READER = "reader"
    UPLOADER = "uploader"
    ADMIN = "admin"


ROLE_RANK: dict[Role, int] = {
    Role.READER: 1,
    Role.UPLOADER: 2,
    Role.ADMIN: 3,
}


class UserPrincipal(BaseModel):
    """Authenticated caller identity injected into request handlers."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    user_id: str = Field(min_length=1, max_length=256)
    roles: frozenset[Role] = Field(default_factory=lambda: frozenset({Role.READER}))
    auth_method: str = Field(default="local_loopback", max_length=64)
    display_name: str | None = Field(default=None, max_length=256)
    email: str | None = Field(default=None, max_length=320)
    session_id: str | None = Field(default=None, max_length=128)
    persistence_opt_in: bool = False

    def has_role(self, required: Role) -> bool:
        """Return True if any assigned role satisfies the required role level."""
        needed = ROLE_RANK[required]
        return any(ROLE_RANK[role] >= needed for role in self.roles)


class AuthSessionResponse(BaseModel):
    """Safe session metadata exposed to the frontend (never includes tokens)."""

    model_config = ConfigDict(extra="forbid")

    authenticated: bool
    auth_mode: str
    user_id: str | None = None
    display_name: str | None = None
    roles: list[Role] = Field(default_factory=list)
    persistence_available: bool = False
    persistence_opt_in: bool = False
    csrf_token: str | None = None
    showcase_mode: bool = False
