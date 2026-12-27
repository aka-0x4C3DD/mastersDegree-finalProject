# SPDX-License-Identifier: Apache-2.0
"""Fail-closed Pydantic v2 application settings for ClinicalGPT."""

from __future__ import annotations

import base64
import ipaddress
import json
import os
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


_FieldMapping = tuple[str, str, bool]

_SECURITY_FIELD_MAP: tuple[_FieldMapping, ...] = (
    ("host", "host", False),
    ("port", "port", False),
    ("debug", "debug", False),
    ("allowed_hosts", "allowed_hosts", True),
    ("allowed_origins", "allowed_origins", True),
    ("rate_limit_rpm", "rate_limit_rpm", False),
    ("trust_proxy_headers", "trust_proxy_headers", False),
    ("master_key_id", "master_key_id", False),
    ("master_key", "master_key", False),
)

_PERSISTENCE_FIELD_MAP: tuple[_FieldMapping, ...] = (
    ("persistence_enabled", "enabled", False),
    ("persistence_retention_days", "retention_days", False),
    ("persistence_max_conversations_per_user", "max_conversations_per_user", False),
    ("persistence_sqlite_path", "sqlite_path", False),
)

_RETRIEVAL_FIELD_MAP: tuple[_FieldMapping, ...] = (
    ("search_web_default", "search_web_default", False),
    ("retrieval_connect_timeout_s", "connect_timeout_s", False),
    ("retrieval_read_timeout_s", "read_timeout_s", False),
    ("retrieval_max_response_bytes", "max_response_bytes", False),
    ("ncbi_tool", "ncbi_tool", False),
    ("ncbi_email", "ncbi_email", False),
)

_UPLOAD_FIELD_MAP: tuple[_FieldMapping, ...] = (
    ("upload_max_bytes", "max_bytes", False),
    ("upload_max_pdf_pages", "max_pdf_pages", False),
    ("upload_max_pdf_dpi", "max_pdf_dpi", False),
    ("upload_max_image_pixels", "max_image_pixels", False),
    ("upload_max_csv_rows", "max_csv_rows", False),
    ("upload_max_json_depth", "max_json_depth", False),
    ("upload_max_text_chars", "max_text_chars", False),
)

_OIDC_FIELD_MAP: tuple[_FieldMapping, ...] = (
    ("oidc_issuer_url", "issuer_url", False),
    ("oidc_client_id", "client_id", False),
    ("oidc_client_secret", "client_secret", False),
    ("oidc_redirect_uri", "redirect_uri", False),
    ("oidc_scopes", "scopes", True),
    ("oidc_roles_claim", "roles_claim", False),
    ("oidc_default_role", "default_role", False),
    ("oidc_allow_insecure_loopback_http", "allow_insecure_loopback_http", False),
    ("session_ttl_seconds", "session_ttl_seconds", False),
    ("session_cookie_secure", "cookie_secure", False),
)

_SECTION_MERGE_SPECS: tuple[tuple[str, type[BaseModel], tuple[_FieldMapping, ...]], ...] = (
    ("security", SecurityConfig, _SECURITY_FIELD_MAP),
    ("chat_persistence", ChatPersistenceConfig, _PERSISTENCE_FIELD_MAP),
    ("retrieval", RetrievalConfig, _RETRIEVAL_FIELD_MAP),
    ("upload", UploadConfig, _UPLOAD_FIELD_MAP),
    ("oidc", OIDCConfig, _OIDC_FIELD_MAP),
)


def _collect_field_updates(
    source: BaseModel,
    mapping: tuple[_FieldMapping, ...],
) -> dict[str, object]:
    """Collect non-None flat override fields into a nested config update dict."""
    updates: dict[str, object] = {}
    for attr_name, target_key, to_tuple in mapping:
        value = getattr(source, attr_name)
        if value is not None:
            updates[target_key] = tuple(value) if to_tuple else value
    return updates


def _parse_keyring_override(
    keyring_json: SecretStr | None,
    existing: dict[str, SecretStr],
) -> dict[str, SecretStr] | None:
    """Parse CLINICALGPT_KEYRING_JSON and merge entries onto an existing keyring."""
    if keyring_json is None or not keyring_json.get_secret_value().strip():
        return None
    parsed_ring = json.loads(keyring_json.get_secret_value())
    if not isinstance(parsed_ring, dict):
        raise ValueError("CLINICALGPT_KEYRING_JSON must be a JSON object")
    merged = dict(existing)
    for k, v in parsed_ring.items():
        if not isinstance(k, str) or not isinstance(v, str):
            raise ValueError("CLINICALGPT_KEYRING_JSON entries must be string -> string")
        merged[k] = SecretStr(v)
    return merged


def _apply_ncbi_env_fallback(retrieval: RetrievalConfig) -> RetrievalConfig:
    """Mirror standard NCBI_API_KEY env var when nested retrieval key is not set."""
    if retrieval.ncbi_api_key is not None:
        return retrieval
    raw_ncbi = os.environ.get("NCBI_API_KEY", "").strip()
    if raw_ncbi:
        return retrieval.model_copy(update={"ncbi_api_key": SecretStr(raw_ncbi)})
    return retrieval


def _enforce_bind_and_auth_posture(settings: Settings) -> None:
    """Enforce loopback bind invariants and required OIDC settings."""
    loopback = is_loopback_host(settings.security.host)
    if settings.security.debug and not loopback:
        raise ValueError(f"Refusing debug=True on non-loopback host {settings.security.host!r}")
    if settings.auth_mode == AuthMode.LOCAL_LOOPBACK and not loopback:
        raise ValueError(
            f"Refusing auth_mode='local_loopback' on non-loopback bind {settings.security.host!r}; "
            "configure auth_mode='oidc' for networked deployments"
        )
    if settings.auth_mode == AuthMode.OIDC and not settings.oidc.is_configured:
        raise ValueError("auth_mode='oidc' requires issuer_url, client_id, and redirect_uri")


def _enforce_persistence_posture(settings: Settings) -> None:
    """Require OIDC and a valid 32-byte active key when encrypted chat persistence is enabled."""
    if not settings.chat_persistence.enabled:
        return
    if settings.auth_mode != AuthMode.OIDC:
        raise ValueError(
            "chat_persistence.enabled=True requires auth_mode='oidc' for per-user isolation"
        )
    keyring = settings.security.resolve_keyring_bytes()
    if settings.security.master_key_id not in keyring:
        raise ValueError(
            f"chat_persistence.enabled=True requires valid 32-byte key for "
            f"master_key_id={settings.security.master_key_id!r}"
        )


_SHOWCASE_UPLOAD_LIMITS: tuple[tuple[str, int], ...] = (
    ("max_bytes", 1_048_576),
    ("max_pdf_pages", 5),
    ("max_image_pixels", 4_000_000),
    ("max_csv_rows", 500),
    ("max_text_chars", 20_000),
)


def _enforce_showcase_posture(settings: Settings) -> None:
    """Enforce ephemeral-only persistence and strict upload ceilings in showcase mode."""
    if not settings.showcase_mode:
        return
    if settings.chat_persistence.enabled:
        raise ValueError("chat_persistence.enabled=True is prohibited when showcase_mode=True")
    if not settings.showcase_allow_uploads:
        return
    for field_name, ceiling in _SHOWCASE_UPLOAD_LIMITS:
        actual = getattr(settings.upload, field_name)
        if actual > ceiling:
            raise ValueError(
                f"upload.{field_name}={actual} exceeds showcase_mode ceiling of {ceiling}"
            )


def _enforce_fail_closed_posture(settings: Settings) -> None:
    """Enforce fail-closed host, debug, OIDC, persistence, and showcase invariants."""
    _enforce_bind_and_auth_posture(settings)
    _enforce_persistence_posture(settings)
    _enforce_showcase_posture(settings)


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

    showcase_mode: bool = False
    showcase_allow_uploads: bool = False
    showcase_max_tokens: int = Field(default=512, ge=64, le=1024)
    showcase_mock_fallback: bool = True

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
    upload_max_text_chars: int | None = None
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
        for attr_name, model_cls, field_map in _SECTION_MERGE_SPECS:
            updates = _collect_field_updates(self, field_map)
            if attr_name == "security":
                keyring_override = _parse_keyring_override(self.keyring_json, self.security.keyring)
                if keyring_override is not None:
                    updates["keyring"] = keyring_override
            if updates:
                current = getattr(self, attr_name)
                object.__setattr__(
                    self, attr_name, model_cls.model_validate(current.model_dump() | updates)
                )

        updated_retrieval = _apply_ncbi_env_fallback(self.retrieval)
        if updated_retrieval is not self.retrieval:
            object.__setattr__(self, "retrieval", updated_retrieval)

        _enforce_fail_closed_posture(self)
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached process-level Settings instance."""
    return Settings()
