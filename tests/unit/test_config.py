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
    s = Settings(_env_file=None)
    assert s.execution_mode == ExecutionMode.LOCAL_OPENAI
    assert s.auth_mode == AuthMode.LOCAL_LOOPBACK
    assert s.security.host == "127.0.0.1"
    assert s.security.debug is False
    assert s.chat_persistence.enabled is False
    assert s.retrieval.search_web_default is False


def test_refuses_debug_on_non_loopback() -> None:
    with pytest.raises(ValidationError, match="debug=True"):
        Settings(
            _env_file=None,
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
            _env_file=None,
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
        Settings(_env_file=None, auth_mode=AuthMode.OIDC)


def test_refuses_persistence_without_oidc_or_key() -> None:
    with pytest.raises(ValidationError, match="auth_mode='oidc'"):
        Settings(
            _env_file=None,
            chat_persistence=ChatPersistenceConfig(enabled=True),
        )

    with pytest.raises(ValidationError, match="32-byte key"):
        Settings(
            _env_file=None,
            auth_mode=AuthMode.OIDC,
            oidc=OIDCConfig(
                issuer_url="https://idp.example.org",
                client_id="clinicalgpt",
                redirect_uri="https://app.example.org/callback",
            ),
            chat_persistence=ChatPersistenceConfig(enabled=True),
        )

    valid = Settings(
        _env_file=None,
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


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("allowed_hosts", ["*"]),
        ("allowed_origins", ["*"]),
        ("persistence_retention_days", 0),
        ("persistence_max_conversations_per_user", 1001),
        ("retrieval_read_timeout_s", 0),
        ("retrieval_max_response_bytes", 1023),
        ("upload_max_bytes", 0),
        ("upload_max_pdf_pages", 201),
        ("upload_max_image_pixels", 100_000_001),
        ("session_ttl_seconds", 59),
    ],
)
def test_flat_overrides_enforce_the_same_limits_as_nested_settings(
    setting: str, value: object
) -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate({setting: value})


def test_deployment_env_overrides_keep_nested_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    master, previous = _b64_key(), _b64_key()
    env = {
        "HOST": "localhost",
        "PORT": "8181",
        "DEBUG": "false",
        "RATE_LIMIT_RPM": "81",
        "TRUST_PROXY_HEADERS": "false",
        "MASTER_KEY_ID": "active",
        "MASTER_KEY": master,
        "KEYRING_JSON": '{"previous":"' + previous + '"}',
        "AUTH_MODE": "oidc",
        "OIDC_ISSUER_URL": "https://idp.example.org",
        "OIDC_CLIENT_ID": "education",
        "OIDC_CLIENT_SECRET": "synthetic",
        "OIDC_REDIRECT_URI": "https://app.example.org/api/v1/auth/callback",
        "OIDC_SCOPES": '["openid","profile"]',
        "OIDC_ROLES_CLAIM": "groups",
        "OIDC_DEFAULT_ROLE": "uploader",
        "OIDC_ALLOW_INSECURE_LOOPBACK_HTTP": "false",
        "SESSION_TTL_SECONDS": "3600",
        "SESSION_COOKIE_SECURE": "true",
        "PERSISTENCE_ENABLED": "true",
        "PERSISTENCE_RETENTION_DAYS": "7",
        "PERSISTENCE_MAX_CONVERSATIONS_PER_USER": "15",
        "PERSISTENCE_SQLITE_PATH": str(tmp_path / "history.sqlite"),
        "SEARCH_WEB_DEFAULT": "true",
        "RETRIEVAL_CONNECT_TIMEOUT_S": "3",
        "RETRIEVAL_READ_TIMEOUT_S": "9",
        "RETRIEVAL_MAX_RESPONSE_BYTES": "8192",
        "NCBI_TOOL": "education",
        "NCBI_EMAIL": "test@example.org",
        "UPLOAD_MAX_BYTES": "1024",
        "UPLOAD_MAX_PDF_PAGES": "2",
        "UPLOAD_MAX_PDF_DPI": "72",
        "UPLOAD_MAX_IMAGE_PIXELS": "10000",
        "UPLOAD_MAX_CSV_ROWS": "12",
        "UPLOAD_MAX_JSON_DEPTH": "3",
    }
    for name, value in env.items():
        monkeypatch.setenv(f"CLINICALGPT_{name}", value)
    monkeypatch.setenv("NCBI_API_KEY", "fallback")
    cfg = Settings()
    assert cfg.security.rate_limit_rpm == 81
    assert cfg.security.host == "localhost"
    assert cfg.security.trust_proxy_headers is False
    assert cfg.security.resolve_keyring_bytes() == {
        "active": base64.urlsafe_b64decode(master),
        "previous": base64.urlsafe_b64decode(previous),
    }
    assert cfg.oidc.scopes == ("openid", "profile")
    assert cfg.oidc.roles_claim == "groups"
    assert cfg.oidc.default_role == "uploader"
    assert cfg.oidc.session_ttl_seconds == 3600
    assert cfg.chat_persistence == ChatPersistenceConfig(
        enabled=True,
        retention_days=7,
        max_conversations_per_user=15,
        sqlite_path=tmp_path / "history.sqlite",
    )
    assert cfg.retrieval.search_web_default
    assert cfg.retrieval.connect_timeout_s == 3 and cfg.retrieval.read_timeout_s == 9
    assert cfg.retrieval.max_response_bytes == 8192
    assert cfg.retrieval.ncbi_api_key is not None
    assert cfg.retrieval.ncbi_api_key.get_secret_value() == "fallback"
    assert cfg.retrieval.ncbi_tool == "education"
    assert cfg.retrieval.ncbi_email == "test@example.org"
    assert cfg.upload.max_csv_rows == 12 and cfg.upload.max_json_depth == 3
    assert cfg.upload.max_pdf_dpi == 72 and cfg.upload.max_text_chars == 200_000
    assert master not in repr(cfg)
    monkeypatch.setenv("CLINICALGPT_RETRIEVAL__NCBI_API_KEY", "nested")
    nested_key = Settings().retrieval.ncbi_api_key
    assert nested_key is not None
    assert nested_key.get_secret_value() == "nested"


@pytest.mark.parametrize("bad", ["[]", '{"old": 12}', "{oops"])
def test_invalid_keyring_format_rejected_without_printing_secrets(bad: str) -> None:
    master = _b64_key()
    with pytest.raises(ValidationError) as err:
        Settings(master_key=master, keyring_json=bad)
    assert master not in str(err.value)


def test_key_material_and_host_validation() -> None:
    from clinicalgpt.config.settings import decode_base64_key, is_loopback_host

    assert is_loopback_host("[::1]") and is_loopback_host("LocalHost")
    assert not is_loopback_host("local.example.org")
    key = _b64_key()
    assert decode_base64_key(key.rstrip("=")) == base64.urlsafe_b64decode(key)
    for invalid in ("é", "YQ==", key + "!"):
        with pytest.raises(ValueError, match="key"):
            decode_base64_key(invalid)


def test_manifest_rejects_repository_paths_and_unknown_profiles(tmp_path: Path) -> None:
    manifest = load_models_manifest(REPO_ROOT / "models.toml")
    with pytest.raises(KeyError, match="available"):
        manifest.get_profile("missing")
    entry = manifest.get_profile().models["llm"]
    with pytest.raises(ValidationError, match="repo_id"):
        type(entry).model_validate({**entry.model_dump(), "repo_id": "../weights"})
    copy = tmp_path / "models.toml"
    copy.write_text(
        (REPO_ROOT / "models.toml")
        .read_text()
        .replace(f'default_profile = "{manifest.default_profile}"', 'default_profile = "missing"')
    )
    with pytest.raises(ValueError, match="default_profile"):
        load_models_manifest(copy)


def test_load_models_manifest_bundled_fallback_and_explicit_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import clinicalgpt.config.defaults as defaults_mod

    bundled = tmp_path / "_models.toml"
    bundled.write_text((REPO_ROOT / "models.toml").read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(defaults_mod, "_BUNDLED_MODELS_MANIFEST", bundled)

    # Empty working dir without models.toml activates bundled fallback for default path
    empty_cwd = tmp_path / "empty_cwd"
    empty_cwd.mkdir()
    monkeypatch.chdir(empty_cwd)
    loaded = load_models_manifest()
    assert loaded.default_profile == "local_8_16gb_haidef"

    # Explicit missing path MUST still raise FileNotFoundError even when bundled fallback exists
    with pytest.raises(FileNotFoundError):
        load_models_manifest(tmp_path / "explicit_missing.toml")

    # Missing bundled fallback with no local models.toml raises FileNotFoundError
    monkeypatch.setattr(defaults_mod, "_BUNDLED_MODELS_MANIFEST", tmp_path / "no_bundled.toml")
    with pytest.raises(FileNotFoundError):
        load_models_manifest()

    # Local models.toml in CWD takes precedence over bundled fallback
    local_manifest = empty_cwd / "models.toml"
    local_manifest.write_text(
        (REPO_ROOT / "models.toml")
        .read_text(encoding="utf-8")
        .replace('verified_at = "2026-12-21"', 'verified_at = "2099-01-01"'),
        encoding="utf-8",
    )
    monkeypatch.setattr(defaults_mod, "_BUNDLED_MODELS_MANIFEST", bundled)
    assert load_models_manifest().verified_at == "2099-01-01"
