# SPDX-License-Identifier: Apache-2.0
"""Fail-closed Pydantic v2 application settings for ClinicalGPT."""

from __future__ import annotations

import base64
import ipaddress
import json
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from clinicalgpt.config.defaults import (
    DEFAULT_ALLOWED_EGRESS_HOSTS,
    DEFAULT_ALLOWED_HOSTS,
    DEFAULT_MODEL_PROFILE,
    DEFAULT_MODELS_MANIFEST,
)


class ExecutionMode(StrEnum):
    """Supported model execution modes."""

    LOCAL_OPENAI = "local_openai"
    LOCAL_TRANSFORMERS = "local_transformers"
    HF_ROUTER = "hf_router"
    HF_ENDPOINT = "hf_endpoint"
    MOCK = "mock"


class AuthMode(StrEnum):
    """Authentication posture."""

    LOCAL_LOOPBACK = "local_loopback"
    OIDC = "oidc"


def is_loopback_host(host: str) -> bool:
    """Return True strictly for loopback hostnames or IP addresses."""
    normalized = host.strip().lower().strip("[]")
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def decode_base64_key(encoded: str, *, key_name: str = "key") -> bytes:
    """Decode a base64/base64url-encoded 32-byte AES-256 key."""
    cleaned = encoded.strip()
    padded = cleaned + "=" * (-len(cleaned) % 4)
    try:
        raw = base64.b64decode(padded.encode("ascii"), altchars=b"-_", validate=True)
    except Exception as exc:
        raise ValueError(f"{key_name} is not valid base64url") from exc
    if len(raw) != 32:
        raise ValueError(f"{key_name} must decode to exactly 32 bytes (AES-256), got {len(raw)}")
    return raw


class ChatPersistenceConfig(BaseModel):
    """Optional server-side encrypted chat persistence configuration (disabled by default)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    retention_days: int = Field(default=30, ge=1, le=365)
    max_conversations_per_user: int = Field(default=100, ge=1, le=1000)
    sqlite_path: Path = Path("data/clinicalgpt_encrypted.sqlite3")


class OIDCConfig(BaseModel):
    """OIDC / OAuth2 Authorization Code + PKCE (S256) configuration."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    issuer_url: str = ""
    client_id: str = ""
    client_secret: SecretStr | None = None
    redirect_uri: str = ""
    scopes: tuple[str, ...] = ("openid", "profile", "email")
    roles_claim: str = "roles"
    default_role: Literal["reader", "uploader", "admin"] = "reader"
    allow_insecure_loopback_http: bool = False
    session_ttl_seconds: int = Field(default=28_800, ge=60, le=604_800)
    cookie_secure: bool = True

    @property
    def is_configured(self) -> bool:
        """Return True when issuer URL, client ID, and redirect URI are all non-blank."""
        return bool(
            self.issuer_url.strip() and self.client_id.strip() and self.redirect_uri.strip()
        )


class RetrievalConfig(BaseModel):
    """Official medical knowledge API egress configuration."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    search_web_default: bool = False
    connect_timeout_s: float = Field(default=5.0, gt=0.0, le=30.0)
    read_timeout_s: float = Field(default=15.0, gt=0.0, le=60.0)
    max_response_bytes: int = Field(default=1_048_576, ge=1024, le=10_485_760)
    allowed_hosts: tuple[str, ...] = DEFAULT_ALLOWED_EGRESS_HOSTS
    per_host_rpm: int = Field(default=120, ge=1, le=1200)
    circuit_breaker_failures: int = Field(default=5, ge=1, le=50)
    circuit_breaker_cooldown_s: float = Field(default=30.0, gt=0.0, le=600.0)
    ncbi_tool: str = "ClinicalGPT"
    ncbi_email: str = ""
    ncbi_api_key: SecretStr | None = None
    user_agent: str = "ClinicalGPT/2.0 (+https://github.com/aka-0x4C3DD/mastersDegree-finalProject)"


class UploadConfig(BaseModel):
    """Resource limits for untrusted document and image uploads."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_bytes: int = Field(default=10 * 1024 * 1024, ge=1024, le=100 * 1024 * 1024)
    max_pdf_pages: int = Field(default=20, ge=1, le=200)
    max_pdf_dpi: int = Field(default=150, ge=72, le=300)
    max_image_pixels: int = Field(default=25_000_000, ge=10_000, le=100_000_000)
    max_csv_rows: int = Field(default=5000, ge=1, le=100_000)
    max_csv_cols: int = Field(default=100, ge=1, le=1000)
    max_json_depth: int = Field(default=16, ge=1, le=64)
    max_text_chars: int = Field(default=200_000, ge=1000, le=2_000_000)


class SecurityConfig(BaseModel):
    """Server binding, CORS/Host/Origin allowlists, rate limits, and keyring."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)
    debug: bool = False
    allowed_hosts: tuple[str, ...] = DEFAULT_ALLOWED_HOSTS
    allowed_origins: tuple[str, ...] = ("http://127.0.0.1:8000", "http://localhost:8000")
    rate_limit_rpm: int = Field(default=60, ge=1, le=6000)
    rate_limit_max_clients: int = Field(default=4096, ge=64, le=100_000)
    trust_proxy_headers: bool = False
    master_key_id: str = "v1"
    master_key: SecretStr | None = None
    keyring: dict[str, SecretStr] = Field(default_factory=dict)

    @field_validator("allowed_origins")
    @classmethod
    def _reject_wildcard_origin(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Reject wildcard entries in the CORS allowed origins list."""
        for origin in value:
            if origin.strip() == "*":
                raise ValueError("Wildcard CORS origin '*' is prohibited")
        return value

    @field_validator("allowed_hosts")
    @classmethod
    def _reject_wildcard_host(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Reject wildcard entries in the Host header allowlist."""
        for host in value:
            if host.strip() == "*":
                raise ValueError("Wildcard Host allowlist '*' is prohibited")
        return value

    def resolve_keyring_bytes(self) -> dict[str, bytes]:
        """Return validated 32-byte key material keyed by key_id."""
        resolved: dict[str, bytes] = {}
        for kid, secret in self.keyring.items():
            resolved[kid] = decode_base64_key(secret.get_secret_value(), key_name=f"keyring[{kid}]")
        if self.master_key is not None and self.master_key.get_secret_value().strip():
            resolved[self.master_key_id] = decode_base64_key(
                self.master_key.get_secret_value(), key_name=f"master_key[{self.master_key_id}]"
            )
        return resolved


class Settings(BaseSettings):
    """Root application settings loaded from CLINICALGPT_* environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="CLINICALGPT_",
        env_nested_delimiter="__",
        hide_input_in_errors=True,
        extra="ignore",
        frozen=True,
    )

    execution_mode: ExecutionMode = ExecutionMode.LOCAL_OPENAI
    model_profile: str = DEFAULT_MODEL_PROFILE
    models_manifest: Path = DEFAULT_MODELS_MANIFEST

    local_openai_base_url: str = "http://127.0.0.1:8080/v1"
    local_openai_api_key: SecretStr | None = None
    hf_router_base_url: str = "https://router.huggingface.co/v1"
    hf_endpoint_url: str = ""
    hf_token: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("CLINICALGPT_HF_TOKEN", "HF_TOKEN", "hf_token"),
    )

    lancedb_path: Path = Path("lancedb_data")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    auth_mode: AuthMode = AuthMode.LOCAL_LOOPBACK
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    oidc: OIDCConfig = Field(default_factory=OIDCConfig)
    chat_persistence: ChatPersistenceConfig = Field(default_factory=ChatPersistenceConfig)
    retrieval: RetrievalConfig = Field(default_factory=RetrievalConfig)
    upload: UploadConfig = Field(default_factory=UploadConfig)

    # Flat convenience env vars matching .env.example (merged into nested configs if set)
    host: str | None = None
    port: int | None = None
    debug: bool | None = None
    allowed_hosts: list[str] | None = None
    allowed_origins: list[str] | None = None
    rate_limit_rpm: int | None = None
    trust_proxy_headers: bool | None = None
    master_key_id: str | None = None
    master_key: SecretStr | None = None
    keyring_json: SecretStr | None = None
    persistence_enabled: bool | None = None
    persistence_retention_days: int | None = None
    persistence_max_conversations_per_user: int | None = None
    persistence_sqlite_path: Path | None = None
    search_web_default: bool | None = None
    retrieval_connect_timeout_s: float | None = None
    retrieval_read_timeout_s: float | None = None
    retrieval_max_response_bytes: int | None = None
    ncbi_tool: str | None = None
    ncbi_email: str | None = None
    upload_max_bytes: int | None = None
    upload_max_pdf_pages: int | None = None
    upload_max_pdf_dpi: int | None = None
    upload_max_image_pixels: int | None = None
    upload_max_csv_rows: int | None = None
    upload_max_json_depth: int | None = None
    oidc_issuer_url: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: SecretStr | None = None
    oidc_redirect_uri: str | None = None
    oidc_scopes: list[str] | None = None
    oidc_roles_claim: str | None = None
    oidc_default_role: Literal["reader", "uploader", "admin"] | None = None
    oidc_allow_insecure_loopback_http: bool | None = None
    session_ttl_seconds: int | None = None
    session_cookie_secure: bool | None = None

    @model_validator(mode="after")
    def _merge_flat_overrides_and_enforce_fail_closed(self) -> Settings:
        """Merge flat env overrides into nested configs and enforce fail-closed rules."""
        sec_updates: dict[str, object] = {}
        if self.host is not None:
            sec_updates["host"] = self.host
        if self.port is not None:
            sec_updates["port"] = self.port
        if self.debug is not None:
            sec_updates["debug"] = self.debug
        if self.allowed_hosts is not None:
            sec_updates["allowed_hosts"] = tuple(self.allowed_hosts)
        if self.allowed_origins is not None:
            sec_updates["allowed_origins"] = tuple(self.allowed_origins)
        if self.rate_limit_rpm is not None:
            sec_updates["rate_limit_rpm"] = self.rate_limit_rpm
        if self.trust_proxy_headers is not None:
            sec_updates["trust_proxy_headers"] = self.trust_proxy_headers
        if self.master_key_id is not None:
            sec_updates["master_key_id"] = self.master_key_id
        if self.master_key is not None:
            sec_updates["master_key"] = self.master_key
        if self.keyring_json is not None and self.keyring_json.get_secret_value().strip():
            parsed_ring = json.loads(self.keyring_json.get_secret_value())
            if not isinstance(parsed_ring, dict):
                raise ValueError("CLINICALGPT_KEYRING_JSON must be a JSON object")
            merged = dict(self.security.keyring)
            for k, v in parsed_ring.items():
                if not isinstance(k, str) or not isinstance(v, str):
                    raise ValueError("CLINICALGPT_KEYRING_JSON entries must be string -> string")
                merged[k] = SecretStr(v)
            sec_updates["keyring"] = merged
        if sec_updates:
            object.__setattr__(
                self,
                "security",
                SecurityConfig.model_validate(self.security.model_dump() | sec_updates),
            )

        pers_updates: dict[str, object] = {}
        if self.persistence_enabled is not None:
            pers_updates["enabled"] = self.persistence_enabled
        if self.persistence_retention_days is not None:
            pers_updates["retention_days"] = self.persistence_retention_days
        if self.persistence_max_conversations_per_user is not None:
            pers_updates["max_conversations_per_user"] = self.persistence_max_conversations_per_user
        if self.persistence_sqlite_path is not None:
            pers_updates["sqlite_path"] = self.persistence_sqlite_path
        if pers_updates:
            object.__setattr__(
                self,
                "chat_persistence",
                ChatPersistenceConfig.model_validate(
                    self.chat_persistence.model_dump() | pers_updates
                ),
            )

        ret_updates: dict[str, object] = {}
        if self.search_web_default is not None:
            ret_updates["search_web_default"] = self.search_web_default
        if self.retrieval_connect_timeout_s is not None:
            ret_updates["connect_timeout_s"] = self.retrieval_connect_timeout_s
        if self.retrieval_read_timeout_s is not None:
            ret_updates["read_timeout_s"] = self.retrieval_read_timeout_s
        if self.retrieval_max_response_bytes is not None:
            ret_updates["max_response_bytes"] = self.retrieval_max_response_bytes
        if self.ncbi_tool is not None:
            ret_updates["ncbi_tool"] = self.ncbi_tool
        if self.ncbi_email is not None:
            ret_updates["ncbi_email"] = self.ncbi_email
        if ret_updates:
            object.__setattr__(
                self,
                "retrieval",
                RetrievalConfig.model_validate(self.retrieval.model_dump() | ret_updates),
            )

        # Mirror standard NCBI_API_KEY env var when nested retrieval key is not set
        import os

        if self.retrieval.ncbi_api_key is None:
            raw_ncbi = os.environ.get("NCBI_API_KEY", "").strip()
            if raw_ncbi:
                object.__setattr__(
                    self,
                    "retrieval",
                    self.retrieval.model_copy(update={"ncbi_api_key": SecretStr(raw_ncbi)}),
                )

        up_updates: dict[str, object] = {}
        if self.upload_max_bytes is not None:
            up_updates["max_bytes"] = self.upload_max_bytes
        if self.upload_max_pdf_pages is not None:
            up_updates["max_pdf_pages"] = self.upload_max_pdf_pages
        if self.upload_max_pdf_dpi is not None:
            up_updates["max_pdf_dpi"] = self.upload_max_pdf_dpi
        if self.upload_max_image_pixels is not None:
            up_updates["max_image_pixels"] = self.upload_max_image_pixels
        if self.upload_max_csv_rows is not None:
            up_updates["max_csv_rows"] = self.upload_max_csv_rows
        if self.upload_max_json_depth is not None:
            up_updates["max_json_depth"] = self.upload_max_json_depth
        if up_updates:
            object.__setattr__(
                self, "upload", UploadConfig.model_validate(self.upload.model_dump() | up_updates)
            )

        oidc_updates: dict[str, object] = {}
        if self.oidc_issuer_url is not None:
            oidc_updates["issuer_url"] = self.oidc_issuer_url
        if self.oidc_client_id is not None:
            oidc_updates["client_id"] = self.oidc_client_id
        if self.oidc_client_secret is not None:
            oidc_updates["client_secret"] = self.oidc_client_secret
        if self.oidc_redirect_uri is not None:
            oidc_updates["redirect_uri"] = self.oidc_redirect_uri
        if self.oidc_scopes is not None:
            oidc_updates["scopes"] = tuple(self.oidc_scopes)
        if self.oidc_roles_claim is not None:
            oidc_updates["roles_claim"] = self.oidc_roles_claim
        if self.oidc_default_role is not None:
            oidc_updates["default_role"] = self.oidc_default_role
        if self.oidc_allow_insecure_loopback_http is not None:
            oidc_updates["allow_insecure_loopback_http"] = self.oidc_allow_insecure_loopback_http
        if self.session_ttl_seconds is not None:
            oidc_updates["session_ttl_seconds"] = self.session_ttl_seconds
        if self.session_cookie_secure is not None:
            oidc_updates["cookie_secure"] = self.session_cookie_secure
        if oidc_updates:
            object.__setattr__(
                self, "oidc", OIDCConfig.model_validate(self.oidc.model_dump() | oidc_updates)
            )

        # Fail-closed rules
        loopback = is_loopback_host(self.security.host)
        if self.security.debug and not loopback:
            raise ValueError(f"Refusing debug=True on non-loopback host {self.security.host!r}")
        if self.auth_mode == AuthMode.LOCAL_LOOPBACK and not loopback:
            raise ValueError(
                f"Refusing auth_mode='local_loopback' on non-loopback bind {self.security.host!r}; "
                "configure auth_mode='oidc' for networked deployments"
            )
        if self.auth_mode == AuthMode.OIDC and not self.oidc.is_configured:
            raise ValueError("auth_mode='oidc' requires issuer_url, client_id, and redirect_uri")
        if self.chat_persistence.enabled:
            if self.auth_mode != AuthMode.OIDC:
                raise ValueError(
                    "chat_persistence.enabled=True requires auth_mode='oidc' for per-user isolation"
                )
            keyring = self.security.resolve_keyring_bytes()
            if self.security.master_key_id not in keyring:
                raise ValueError(
                    f"chat_persistence.enabled=True requires valid 32-byte key for "
                    f"master_key_id={self.security.master_key_id!r}"
                )
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached process-level Settings instance."""
    return Settings()
