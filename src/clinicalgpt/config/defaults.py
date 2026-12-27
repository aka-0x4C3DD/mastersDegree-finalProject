# SPDX-License-Identifier: Apache-2.0
"""Canonical non-secret defaults and pinned HF models.toml manifest loader."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

DEFAULT_MODELS_MANIFEST = Path("models.toml")
DEFAULT_MODEL_PROFILE = "local_8_16gb_haidef"
_BUNDLED_MODELS_MANIFEST = Path(__file__).resolve().parent.parent / "_models.toml"

DEFAULT_ALLOWED_HOSTS: tuple[str, ...] = ("127.0.0.1", "localhost", "::1")

DEFAULT_ALLOWED_EGRESS_HOSTS: tuple[str, ...] = (
    "eutils.ncbi.nlm.nih.gov",
    "www.ebi.ac.uk",
    "wsearch.nlm.nih.gov",
    "connect.medlineplus.gov",
    "router.huggingface.co",
    "api-inference.huggingface.co",
    "huggingface.co",
)

_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
_REPO_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")

ModelRole = Literal[
    "llm",
    "vision",
    "ocr",
    "ner_disease",
    "ner_pharma",
    "ner_general",
    "pii",
    "embedding",
    "embedding_query",
    "embedding_article",
    "reranker",
]
ModelMode = Literal["local_openai", "local_transformers", "hf_router", "hf_endpoint"]
GatedValue = Literal[False, "auto", "manual"]


class ModelEntry(BaseModel):
    """Single pinned Hugging Face model entry validated against security invariants."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    repo_id: str
    revision: str
    license: str
    gated: GatedValue = False
    safetensors: bool
    trust_remote_code: bool
    role: ModelRole
    mode: ModelMode
    provider: str = "local"
    router_model_id: str | None = None

    @field_validator("repo_id")
    @classmethod
    def _validate_repo_id(cls, value: str) -> str:
        """Validate that repo_id uses the owner/name Hugging Face format."""
        if not _REPO_ID_RE.fullmatch(value):
            raise ValueError(f"Invalid Hugging Face repo_id: {value!r}")
        return value

    @field_validator("revision")
    @classmethod
    def _validate_revision_sha(cls, value: str) -> str:
        """Require an immutable 40-character lowercase hex commit SHA revision."""
        if not _SHA40_RE.fullmatch(value):
            raise ValueError(
                f"Model revision must be an immutable 40-char lowercase hex SHA, got {value!r}"
            )
        return value

    @field_validator("safetensors")
    @classmethod
    def _require_safetensors(cls, value: bool) -> bool:
        """Reject model entries that do not use safetensors weights."""
        if not value:
            raise ValueError("safetensors=True is mandatory; pickle weights are prohibited")
        return value

    @field_validator("trust_remote_code")
    @classmethod
    def _forbid_trust_remote_code(cls, value: bool) -> bool:
        """Reject model entries that enable trust_remote_code."""
        if value:
            raise ValueError("trust_remote_code=True is prohibited by security policy")
        return value


class ModelProfile(BaseModel):
    """Named profile grouping pinned models across roles."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    description: str
    mode: ModelMode
    requires_hf_token: bool = False
    phi_safe_local: bool = True
    notes: str = ""
    models: dict[str, ModelEntry] = Field(min_length=1)


class ModelsManifest(BaseModel):
    """Validated root manifest loaded from models.toml."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal[1]
    default_profile: str
    verified_at: str
    profiles: dict[str, ModelProfile] = Field(min_length=1)

    def get_profile(self, name: str | None = None) -> ModelProfile:
        """Return the named model profile or the manifest default profile."""
        profile_name = name or self.default_profile
        if profile_name not in self.profiles:
            raise KeyError(
                f"Unknown model profile {profile_name!r}; "
                f"available: {', '.join(sorted(self.profiles))}"
            )
        return self.profiles[profile_name]


def load_models_manifest(path: Path | str = DEFAULT_MODELS_MANIFEST) -> ModelsManifest:
    """Load and strictly validate models.toml from disk or bundled wheel fallback."""
    manifest_path = Path(path)
    if (
        not manifest_path.is_file()
        and manifest_path == DEFAULT_MODELS_MANIFEST
        and _BUNDLED_MODELS_MANIFEST.is_file()
    ):
        manifest_path = _BUNDLED_MODELS_MANIFEST
    with manifest_path.open("rb") as fh:
        raw = tomllib.load(fh)
    manifest = ModelsManifest.model_validate(raw)
    if manifest.default_profile not in manifest.profiles:
        raise ValueError(
            f"default_profile {manifest.default_profile!r} not found in manifest profiles"
        )
    return manifest
