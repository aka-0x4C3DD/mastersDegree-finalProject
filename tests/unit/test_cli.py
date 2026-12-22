# SPDX-License-Identifier: Apache-2.0
"""Unit tests for the Typer CLI (serve, doctor, clean, smoke)."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from clinicalgpt.cli import _build_serve_settings, app

runner = CliRunner()


def test_cli_serve_refuses_debug_on_non_loopback() -> None:
    res = runner.invoke(app, ["serve", "--host", "0.0.0.0", "--debug"])  # noqa: S104
    assert res.exit_code == 2
    assert "non-loopback" in res.output.lower()


def test_cli_serve_aligns_loopback_origins_for_custom_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CLINICALGPT_ALLOWED_ORIGINS", raising=False)
    monkeypatch.delenv("CLINICALGPT_ALLOWED_HOSTS", raising=False)
    settings = _build_serve_settings(host="127.0.0.1", port=8001, debug=False)
    assert "http://127.0.0.1:8001" in settings.security.allowed_origins
    assert "http://localhost:8001" in settings.security.allowed_origins
    assert "127.0.0.1" in settings.security.allowed_hosts


def test_cli_doctor_redacts_hf_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLINICALGPT_HF_TOKEN", "hf_super_secret_should_never_print")
    res = runner.invoke(app, ["doctor", "--no-check-endpoints"])
    assert res.exit_code == 0
    assert "hf_super_secret_should_never_print" not in res.output
    assert "redacted" in res.output


def test_doctor_uses_configured_manifest_unless_overridden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLINICALGPT_MODELS_MANIFEST", str(tmp_path / "absent.toml"))
    args = ["doctor", "--no-check-endpoints"]
    result = runner.invoke(app, args)
    assert result.exit_code == 1 and "INVALID" in result.output
    assert runner.invoke(app, [*args, "--manifest", "models.toml"]).exit_code == 0


def test_cli_clean_dry_run_only_targets_project_local(tmp_path: Path) -> None:
    cache_dir = tmp_path / ".pytest_cache"
    cache_dir.mkdir()
    keep_file = tmp_path / "keep.txt"
    keep_file.write_text("do not delete")

    res_dry = runner.invoke(app, ["clean", "--dry-run", "--root", str(tmp_path)])
    assert res_dry.exit_code == 0
    assert cache_dir.exists()
    assert "would remove" in res_dry.output

    res_rm = runner.invoke(app, ["clean", "--no-dry-run", "--root", str(tmp_path)])
    assert res_rm.exit_code == 0
    assert not cache_dir.exists()
    assert keep_file.exists()


def test_cli_smoke_mock_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLINICALGPT_EXECUTION_MODE", "mock")
    res = runner.invoke(app, ["smoke"])
    assert res.exit_code == 0
    assert "llm_ready: True" in res.output


def test_cli_smoke_offline_unreachable_local_openai(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("CLINICALGPT_EXECUTION_MODE", "local_openai")
    # Use a guaranteed-closed loopback port (0 is invalid for connect / immediately refused)
    monkeypatch.setenv("CLINICALGPT_LOCAL_OPENAI_BASE_URL", "http://127.0.0.1:9/v1")
    res = runner.invoke(app, ["smoke"])
    assert res.exit_code == 1
    assert "llm_ready: False" in res.output


@pytest.mark.parametrize(
    ("host", "origin"),
    [("::1", "http://[::1]:8040"), ("127.0.0.3", "http://127.0.0.3:8040")],
)
def test_serve_custom_loopback_hosts(
    host: str, origin: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CLINICALGPT_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("CLINICALGPT_ALLOWED_ORIGINS", raising=False)
    settings = _build_serve_settings(host, 8040, False)
    assert host in settings.security.allowed_hosts
    assert origin in settings.security.allowed_origins


def test_serve_uses_explicit_allowlists_and_refuses_unsafe_bind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import Mock

    monkeypatch.setenv("CLINICALGPT_ALLOWED_HOSTS", '["localhost"]')
    monkeypatch.setenv("CLINICALGPT_ALLOWED_ORIGINS", '["http://localhost:8010"]')
    monkeypatch.setenv("CLINICALGPT_EXECUTION_MODE", "mock")
    run = Mock()
    monkeypatch.setattr("uvicorn.run", run)
    assert runner.invoke(app, ["serve", "--host", "example.org"]).exit_code == 2
    run.assert_not_called()
    result = runner.invoke(app, ["serve", "--host", "localhost", "--port", "8010"])
    assert result.exit_code == 0
    run.assert_called_once()
    assert run.call_args.kwargs["port"] == 8010
    security = run.call_args.args[0].state.settings.security
    assert security.allowed_origins == ("http://localhost:8010",)
    assert security.allowed_hosts == ("localhost",)


def test_doctor_reports_errors_and_connectivity_without_exposing_tokens(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import httpx

    monkeypatch.setenv("CLINICALGPT_EXECUTION_MODE", "local_openai")
    monkeypatch.setenv("CLINICALGPT_LOCAL_OPENAI_BASE_URL", "http://localhost:8080/v1/")
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.delenv("CLINICALGPT_HF_TOKEN", raising=False)

    async def get_models(client: httpx.AsyncClient, url: str) -> httpx.Response:
        assert url == "http://localhost:8080/v1/models"
        assert not client.trust_env
        return httpx.Response(401)

    monkeypatch.setattr(httpx.AsyncClient, "get", get_models)
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0 and "reachable (HTTP 401)" in result.output
    assert "unset" in result.output

    async def offline(*args: object) -> None:
        raise httpx.ConnectError("synthetic detail")

    monkeypatch.setattr(httpx.AsyncClient, "get", offline)
    result = runner.invoke(app, ["doctor", "--manifest", str(tmp_path / "missing.toml")])
    assert result.exit_code == 1 and "INVALID" in result.output
    assert "unreachable (ConnectError)" in result.output
    assert "synthetic detail" not in result.output
    monkeypatch.setenv("CLINICALGPT_UPLOAD_MAX_PDF_DPI", "0")
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 1 and "settings:" in result.output


def test_clean_removes_only_named_files_and_is_idempotent(tmp_path: Path) -> None:
    args = ["clean", "--root", str(tmp_path), "--no-dry-run"]
    cache_file = tmp_path / ".clinicalgpt_tmp"
    cache_file.write_text("scratch")
    assert runner.invoke(app, args).exit_code == 0
    assert not cache_file.exists()
    result = runner.invoke(app, args)
    assert result.exit_code == 0 and "No project-local" in result.output
