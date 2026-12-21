# SPDX-License-Identifier: Apache-2.0
"""Unit tests for fail-closed Settings and pinned models.toml manifest validation."""

from __future__ import annotations

import base64
import os
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from clinicalgpt.config import (
    AuthMode,
    ChatPersistenceConfig,
    ExecutionMode,
    OIDCConfig,
    SecurityConfig,
    Settings,
    load_models_manifest,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _b64_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")


def test_default_settings_are_privacy_first_and_loopback() -> None:
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.execution_mode == ExecutionMode.LOCAL_OPENAI
    assert s.auth_mode == AuthMode.LOCAL_LOOPBACK
    assert s.security.host == "127.0.0.1"
    assert s.security.debug is False
    assert s.chat_persistence.enabled is False
    assert s.retrieval.search_web_default is False


def test_refuses_debug_on_non_loopback() -> None:
    with pytest.raises(ValidationError, match="debug=True"):
        Settings(
            _env_file=None,  # type: ignore[call-arg]
            auth_mode=AuthMode.OIDC,
            oidc=OIDCConfig(
                issuer_url="https://idp.example.org",
                client_id="clinicalgpt",
                redirect_uri="https://app.example.org/callback",
            ),
            security=SecurityConfig(host="0.0.0.0", debug=True),  # noqa: S104
        )


def test_refuses_local_loopback_auth_on_non_loopback_bind() -> None:
    with pytest.raises(ValidationError, match="local_loopback"):
        Settings(
            _env_file=None,  # type: ignore[call-arg]
            auth_mode=AuthMode.LOCAL_LOOPBACK,
            security=SecurityConfig(host="0.0.0.0"),  # noqa: S104
        )


def test_refuses_wildcard_cors_and_host_allowlist() -> None:
    with pytest.raises(ValidationError, match="Wildcard CORS"):
        SecurityConfig(allowed_origins=("*",))
    with pytest.raises(ValidationError, match="Wildcard Host"):
        SecurityConfig(allowed_hosts=("*",))


def test_refuses_oidc_without_required_fields() -> None:
    with pytest.raises(ValidationError, match="issuer_url"):
        Settings(_env_file=None, auth_mode=AuthMode.OIDC)  # type: ignore[call-arg]


def test_refuses_persistence_without_oidc_or_key() -> None:
    with pytest.raises(ValidationError, match="auth_mode='oidc'"):
        Settings(
            _env_file=None,  # type: ignore[call-arg]
            chat_persistence=ChatPersistenceConfig(enabled=True),
        )

    with pytest.raises(ValidationError, match="32-byte key"):
        Settings(
            _env_file=None,  # type: ignore[call-arg]
            auth_mode=AuthMode.OIDC,
            oidc=OIDCConfig(
                issuer_url="https://idp.example.org",
                client_id="clinicalgpt",
                redirect_uri="https://app.example.org/callback",
            ),
            chat_persistence=ChatPersistenceConfig(enabled=True),
        )

    valid = Settings(
        _env_file=None,  # type: ignore[call-arg]
        auth_mode=AuthMode.OIDC,
        oidc=OIDCConfig(
            issuer_url="https://idp.example.org",
            client_id="clinicalgpt",
            redirect_uri="https://app.example.org/callback",
        ),
        security=SecurityConfig(master_key_id="v1", master_key=SecretStr(_b64_key())),
        chat_persistence=ChatPersistenceConfig(enabled=True),
    )
    assert valid.chat_persistence.enabled is True
    assert "v1" in valid.security.resolve_keyring_bytes()


def test_real_models_toml_manifest_is_valid_and_pinned() -> None:
    manifest = load_models_manifest(REPO_ROOT / "models.toml")
    assert manifest.default_profile == "local_8_16gb_haidef"
    expected_profiles = {
        "local_8_16gb_haidef",
        "local_8_16gb_apache",
        "local_cpu_4b",
        "local_24gb",
        "remote_hf_router",
    }
    assert expected_profiles.issubset(manifest.profiles.keys())
    for profile in manifest.profiles.values():
        for entry in profile.models.values():
            assert len(entry.revision) == 40
            assert entry.safetensors is True
            assert entry.trust_remote_code is False


def test_manifest_rejects_mutable_revision_pickle_and_trc(tmp_path: Path) -> None:
    bad_rev = tmp_path / "bad_rev.toml"
    bad_rev.write_text(
        """
schema_version = 1
default_profile = "p"
verified_at = "2026-12-21"
[profiles.p]
description = "d"
mode = "local_openai"
[profiles.p.models.llm]
repo_id = "org/model"
revision = "main"
license = "apache-2.0"
gated = false
safetensors = true
trust_remote_code = false
role = "llm"
mode = "local_openai"
""",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="40-char"):
        load_models_manifest(bad_rev)

    bad_trc = tmp_path / "bad_trc.toml"
    bad_trc.write_text(
        """
schema_version = 1
default_profile = "p"
verified_at = "2026-12-21"
[profiles.p]
description = "d"
mode = "local_openai"
[profiles.p.models.llm]
repo_id = "org/model"
revision = "0123456789abcdef0123456789abcdef01234567"
license = "apache-2.0"
gated = false
safetensors = true
trust_remote_code = true
role = "llm"
mode = "local_openai"
""",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="trust_remote_code"):
        load_models_manifest(bad_trc)

    bad_pickle = tmp_path / "bad_pickle.toml"
    bad_pickle.write_text(
        """
schema_version = 1
default_profile = "p"
verified_at = "2026-12-21"
[profiles.p]
description = "d"
mode = "local_openai"
[profiles.p.models.llm]
repo_id = "org/model"
revision = "0123456789abcdef0123456789abcdef01234567"
license = "apache-2.0"
gated = false
safetensors = false
trust_remote_code = false
role = "llm"
mode = "local_openai"
""",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="safetensors"):
        load_models_manifest(bad_pickle)
