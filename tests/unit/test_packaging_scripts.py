# SPDX-License-Identifier: Apache-2.0
"""Unit tests for scripts/package-release.py and scripts/bootstrap.sh."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import tarfile
import zipfile
from collections.abc import Sequence
from pathlib import Path
from subprocess import CompletedProcess
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_SCRIPT = REPO_ROOT / "scripts" / "package-release.py"
BOOTSTRAP_SCRIPT = REPO_ROOT / "scripts" / "bootstrap.sh"


def _load_package_release() -> ModuleType:
    spec = importlib.util.spec_from_file_location("package_release", PACKAGE_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_synthetic_wheel(path: Path, entries: Sequence[str]) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        for entry in entries:
            zf.writestr(entry, "{}")


def _write_synthetic_sdist(path: Path, root_dir: str, entries: Sequence[str]) -> None:
    with tarfile.open(path, "w:gz") as tf:
        for entry in entries:
            tmp_data = path.parent / f"_tmp_{entry.replace('/', '_')}"
            tmp_data.write_text("data\n", encoding="utf-8")
            tf.add(tmp_data, arcname=f"{root_dir}/{entry}")
            tmp_data.unlink()


def test_wheel_and_sdist_archive_verification(tmp_path: Path) -> None:
    mod = _load_package_release()
    good_whl = tmp_path / "clinicalgpt-2.0.0-py3-none-any.whl"
    _write_synthetic_wheel(good_whl, mod.REQUIRED_WHEEL_ENTRIES)
    assert mod.verify_wheel_contents(good_whl) == sorted(mod.REQUIRED_WHEEL_ENTRIES)

    bad_whl = tmp_path / "bad.whl"
    _write_synthetic_wheel(bad_whl, ["clinicalgpt/__init__.py"])
    with pytest.raises(RuntimeError, match="missing required entries"):
        mod.verify_wheel_contents(bad_whl)

    good_sdist = tmp_path / "clinicalgpt-2.0.0.tar.gz"
    _write_synthetic_sdist(good_sdist, "clinicalgpt-2.0.0", mod.REQUIRED_SDIST_ENTRIES)
    assert mod.verify_sdist_contents(good_sdist) == sorted(mod.REQUIRED_SDIST_ENTRIES)

    bad_sdist = tmp_path / "bad.tar.gz"
    _write_synthetic_sdist(bad_sdist, "clinicalgpt-2.0.0", ["README.md"])
    with pytest.raises(RuntimeError, match="missing required entries"):
        mod.verify_sdist_contents(bad_sdist)


def test_sha256sums_generation_and_verification_errors(tmp_path: Path) -> None:
    mod = _load_package_release()
    out_dir = tmp_path / "release"
    out_dir.mkdir()
    (out_dir / "a.txt").write_text("alpha", encoding="utf-8")
    (out_dir / "b.txt").write_text("beta", encoding="utf-8")

    sums_path = mod.write_sha256sums(out_dir)
    assert mod.verify_sha256sums(out_dir) == 2

    # Unlisted file fails verification
    extra = out_dir / "extra.txt"
    extra.write_text("unexpected", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Unlisted"):
        mod.verify_sha256sums(out_dir)
    extra.unlink()

    # Tampered file fails verification
    (out_dir / "a.txt").write_text("tampered", encoding="utf-8")
    with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
        mod.verify_sha256sums(out_dir)
    (out_dir / "a.txt").write_text("alpha", encoding="utf-8")

    # Missing file fails verification
    (out_dir / "b.txt").unlink()
    with pytest.raises(RuntimeError, match="Missing checksummed artifact"):
        mod.verify_sha256sums(out_dir)

    # Malformed line fails verification
    sums_path.write_text("bad-line\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Malformed"):
        mod.verify_sha256sums(out_dir)

    # Missing SHA256SUMS fails verification
    sums_path.unlink()
    with pytest.raises(RuntimeError, match="Missing checksum file"):
        mod.verify_sha256sums(out_dir)


def test_source_date_epoch_and_container_skip(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_package_release()
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1700000000")
    ts, epoch = mod._resolve_timestamp()
    assert ts == "2023-11-14T22:13:20Z"
    assert epoch == 1700000000

    monkeypatch.setenv("SOURCE_DATE_EPOCH", "not-an-int")
    with pytest.raises(ValueError, match="Invalid SOURCE_DATE_EPOCH"):
        mod._resolve_timestamp()

    monkeypatch.setenv("SOURCE_DATE_EPOCH", "-5")
    with pytest.raises(ValueError, match="non-negative"):
        mod._resolve_timestamp()

    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    ts_now, epoch_none = mod._resolve_timestamp()
    assert ts_now.endswith("Z") and epoch_none is None

    assert (
        mod._handle_container_option(REPO_ROOT, with_container=False)["status"] == "not_requested"
    )
    monkeypatch.setattr(mod.shutil, "which", lambda _name: None)
    skipped = mod._handle_container_option(REPO_ROOT, with_container=True)
    assert skipped["runtime"] is None and "skipped" in skipped["status"]

    with pytest.raises(ValueError, match="Disallowed executable"):
        mod._run_command(["/bin/rm", "-rf", "/"])


def test_package_release_main_and_smoke_wheel_with_mocked_subprocess(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_package_release()
    out_dir = tmp_path / "staged"
    calls: list[list[str]] = []

    def fake_which(name: str) -> str | None:
        return f"/usr/bin/{name}" if name in {"uv", "python3"} else None

    def fake_run(
        cmd: Sequence[str],
        *,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
        check: bool = True,
        capture_output: bool = True,
        text: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        del cwd, env, check, capture_output, text
        cmd_list = [str(part) for part in cmd]
        calls.append(cmd_list)
        exe_name = Path(cmd_list[0]).name

        if exe_name == "uv" and cmd_list[1] == "build":
            target_dir = Path(cmd_list[cmd_list.index("--out-dir") + 1])
            _write_synthetic_wheel(
                target_dir / "clinicalgpt-2.0.0-py3-none-any.whl",
                mod.REQUIRED_WHEEL_ENTRIES,
            )
            _write_synthetic_sdist(
                target_dir / "clinicalgpt-2.0.0.tar.gz",
                "clinicalgpt-2.0.0",
                mod.REQUIRED_SDIST_ENTRIES,
            )
        elif exe_name == "uv" and cmd_list[1] == "export":
            out_file = Path(cmd_list[cmd_list.index("--output-file") + 1])
            if out_file.name.endswith(".cdx.json"):
                out_file.write_text(
                    json.dumps({"bomFormat": "CycloneDX", "specVersion": "1.5"}),
                    encoding="utf-8",
                )
            else:
                out_file.write_text("fastapi==0.115.0\n", encoding="utf-8")
        elif exe_name == "uv" and cmd_list[1] == "pip" and "--offline" in cmd_list:
            raise subprocess.CalledProcessError(1, cmd_list, stderr="offline cache miss")
        elif exe_name == "clinicalgpt" and cmd_list[1] == "doctor":
            return CompletedProcess(["mock"], 0, stdout="models.toml:    OK\n", stderr="")
        elif exe_name == "clinicalgpt" and cmd_list[1] == "smoke":
            return CompletedProcess(["mock"], 0, stdout="llm_ready: True\n", stderr="")

        return CompletedProcess(["mock"], 0, stdout="", stderr="")

    monkeypatch.setattr(mod.shutil, "which", fake_which)
    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1700000000")

    rc = mod.main(["--out-dir", str(out_dir), "--smoke-wheel"])
    assert rc == 0
    assert (out_dir / "SHA256SUMS").is_file()
    assert (out_dir / "packaging-manifest.json").is_file()
    assert (out_dir / "models.toml").is_file()
    assert (out_dir / ".env.example").is_file()
    assert (out_dir / "vendor-manifest.json").is_file()
    assert (out_dir / "requirements-runtime.txt").is_file()

    # Verify --verify-only and --skip-build work on staged directory
    assert mod.main(["--out-dir", str(out_dir), "--verify-only", "--smoke-wheel"]) == 0
    assert mod.main(["--out-dir", str(out_dir), "--skip-build"]) == 0

    # Ensure offline fallback to online pip install was exercised
    pip_calls = [c for c in calls if Path(c[0]).name == "uv" and c[1] == "pip"]
    assert any("--offline" in c for c in pip_calls)
    assert any("--offline" not in c for c in pip_calls)


def test_install_wheel_without_uv_uses_venv_pip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_package_release()
    recorded: list[list[str]] = []

    def fake_run(
        cmd: Sequence[str],
        *,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
        check: bool = True,
        capture_output: bool = True,
        text: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        del cwd, env, check, capture_output, text
        recorded.append([str(part) for part in cmd])
        return CompletedProcess(["mock"], 0, stdout="", stderr="")

    monkeypatch.setattr(mod.shutil, "which", lambda _name: None)
    monkeypatch.setattr(mod.subprocess, "run", fake_run)

    venv_dir = tmp_path / "venv"
    wheel_path = tmp_path / "clinicalgpt-2.0.0-py3-none-any.whl"
    reqs_path = tmp_path / "requirements-runtime.txt"
    reqs_path.write_text("fastapi==0.115.0\n", encoding="utf-8")

    py_path = mod._install_wheel_into_venv(venv_dir, wheel_path, reqs_path)
    assert py_path == venv_dir / "bin" / "python"
    assert recorded[0][1:3] == ["-m", "venv"]
    assert recorded[1][1:4] == ["install", "-r", str(reqs_path)]
    assert recorded[2][1:3] == ["install", "--no-deps"]


def _run_bootstrap(
    args: Sequence[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    run_env = dict(os.environ) if env is None else dict(env)
    return subprocess.run(  # noqa: S603
        ["/usr/bin/env", "bash", str(BOOTSTRAP_SCRIPT), *args],
        cwd=cwd or REPO_ROOT,
        env=run_env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_bootstrap_help_dry_run_and_invalid_args(tmp_path: Path) -> None:
    help_res = _run_bootstrap(["--help"])
    assert help_res.returncode == 0
    assert "--mode" in help_res.stdout and "--uninstall" in help_res.stdout

    bad_flag = _run_bootstrap(["--does-not-exist"])
    assert bad_flag.returncode == 2

    bad_mode = _run_bootstrap(["--mode", "invalid"])
    assert bad_mode.returncode == 2

    custom_prefix = tmp_path / "custom-venv"
    dev_dry = _run_bootstrap(
        ["--mode", "dev", "--extras", "office,browser", "--prefix", str(custom_prefix), "--dry-run"]
    )
    assert dev_dry.returncode == 0
    assert f"UV_PROJECT_ENVIRONMENT={custom_prefix}" in dev_dry.stdout
    assert "--extra dev" in dev_dry.stdout
    assert "--extra office" in dev_dry.stdout

    wheel_dry = _run_bootstrap(["--mode", "wheel", "--dry-run"])
    assert wheel_dry.returncode == 0
    assert ".venv-dist" in wheel_dry.stdout

    mock_dry = _run_bootstrap(["--mode", "mock", "--init-env", "--verify", "--dry-run"])
    assert mock_dry.returncode == 0
    assert "--no-dev" in mock_dry.stdout
    assert "CLINICALGPT_EXECUTION_MODE=mock" in mock_dry.stdout
    assert "doctor --no-check-endpoints" in mock_dry.stdout


def test_bootstrap_init_env_and_no_overwrite(tmp_path: Path) -> None:
    fake_bin = tmp_path / "fake_bin"
    fake_bin.mkdir()
    fake_uv = fake_bin / "uv"
    fake_uv.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    fake_uv.chmod(0o755)

    env_with_fake_uv: dict[str, str] = dict(os.environ)
    env_with_fake_uv["PATH"] = f"{fake_bin}:{os.environ.get('PATH', '')}"

    # Missing .env.example fails cleanly outside checkout
    empty_dir = tmp_path / "no_env_example"
    empty_dir.mkdir()
    missing_env = _run_bootstrap(
        ["--mode", "mock", "--init-env", "--prefix", str(tmp_path / "p")],
        cwd=empty_dir,
        env=env_with_fake_uv,
    )
    assert missing_env.returncode != 0
    assert ".env.example not found" in missing_env.stderr

    work_dir = tmp_path / "deploy"
    work_dir.mkdir()
    (work_dir / ".env.example").write_text(
        "CLINICALGPT_EXECUTION_MODE=local_openai\nCLINICALGPT_HOST=127.0.0.1\n",
        encoding="utf-8",
    )

    init_res = _run_bootstrap(
        ["--mode", "mock", "--init-env", "--prefix", str(tmp_path / "mock-venv")],
        cwd=work_dir,
        env=env_with_fake_uv,
    )
    assert init_res.returncode == 0, init_res.stderr
    assert "CLINICALGPT_EXECUTION_MODE=mock" in (work_dir / ".env").read_text(encoding="utf-8")

    # Existing .env must NEVER be overwritten
    (work_dir / ".env").write_text("CLINICALGPT_EXECUTION_MODE=custom_keep\n", encoding="utf-8")
    no_overwrite = _run_bootstrap(
        ["--mode", "mock", "--init-env", "--prefix", str(tmp_path / "mock-venv")],
        cwd=work_dir,
        env=env_with_fake_uv,
    )
    assert no_overwrite.returncode == 0
    assert (work_dir / ".env").read_text(
        encoding="utf-8"
    ) == "CLINICALGPT_EXECUTION_MODE=custom_keep\n"


def test_bootstrap_safe_uninstall(tmp_path: Path) -> None:
    work_dir = tmp_path / "deploy"
    work_dir.mkdir()
    (work_dir / ".env").write_text("KEEP=1\n", encoding="utf-8")
    (work_dir / "lancedb_data").mkdir()
    (work_dir / "lancedb_data" / "keep.bin").write_text("keep", encoding="utf-8")
    (work_dir / "data").mkdir()
    (work_dir / "data" / "keep.sqlite3").write_text("keep", encoding="utf-8")

    prefix_dir = work_dir / ".venv-dist"
    (prefix_dir / "bin").mkdir(parents=True)
    marker = work_dir / "clean_called.txt"
    stub_cli = prefix_dir / "bin" / "clinicalgpt"
    stub_cli.write_text(f'#!/usr/bin/env bash\necho "$@" > "{marker}"\n', encoding="utf-8")
    stub_cli.chmod(0o755)

    # Without --clean-caches, non-repo-.venv uninstall MUST NOT run clinicalgpt clean
    uninstall_res = _run_bootstrap(["--uninstall", "--prefix", str(prefix_dir)], cwd=work_dir)
    assert uninstall_res.returncode == 0
    assert not prefix_dir.exists()
    assert not marker.exists()
    assert (work_dir / ".env").is_file()
    assert (work_dir / "lancedb_data" / "keep.bin").is_file()
    assert (work_dir / "data" / "keep.sqlite3").is_file()

    # With --clean-caches, stub clinicalgpt clean runs before rm -rf
    (prefix_dir / "bin").mkdir(parents=True)
    stub_cli.write_text(f'#!/usr/bin/env bash\necho "$@" > "{marker}"\n', encoding="utf-8")
    stub_cli.chmod(0o755)
    uninstall_clean = _run_bootstrap(
        ["--uninstall", "--clean-caches", "--prefix", str(prefix_dir)],
        cwd=work_dir,
    )
    assert uninstall_clean.returncode == 0
    assert not prefix_dir.exists()
    assert "clean --root" in marker.read_text(encoding="utf-8")
    assert "--no-dry-run" in marker.read_text(encoding="utf-8")

    # Refuses unsafe root or repo-root uninstall
    assert _run_bootstrap(["--uninstall", "--prefix", "/"]).returncode == 2
    assert _run_bootstrap(["--uninstall", "--prefix", str(REPO_ROOT)]).returncode == 2


def _stage_minimal_release_dir(mod: ModuleType, out_dir: Path) -> tuple[Path, Path]:
    """Create minimal valid release artifacts in out_dir for --skip-build / --verify-only tests."""
    out_dir.mkdir(parents=True, exist_ok=True)
    wheel_path = out_dir / "clinicalgpt-2.0.0-py3-none-any.whl"
    sdist_path = out_dir / "clinicalgpt-2.0.0.tar.gz"
    _write_synthetic_wheel(wheel_path, mod.REQUIRED_WHEEL_ENTRIES)
    _write_synthetic_sdist(sdist_path, "clinicalgpt-2.0.0", mod.REQUIRED_SDIST_ENTRIES)
    for filename in (mod.SBOM_CORE_FILENAME, mod.SBOM_ALL_EXTRAS_FILENAME):
        (out_dir / filename).write_text(
            json.dumps({"bomFormat": "CycloneDX", "specVersion": "1.5"}),
            encoding="utf-8",
        )
    (out_dir / mod.REQUIREMENTS_RUNTIME_FILENAME).write_text("fastapi==0.115.0\n", encoding="utf-8")
    mod._stage_reference_files(REPO_ROOT, out_dir)
    (out_dir / mod.PACKAGING_MANIFEST_FILENAME).write_text(
        '{"schema_version": 1}\n', encoding="utf-8"
    )
    mod.write_sha256sums(out_dir)
    return wheel_path, sdist_path


def test_package_release_main_verify_and_epoch_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = _load_package_release()

    with pytest.raises(SystemExit) as help_exc:
        mod.main(["--help"])
    assert help_exc.value.code == 0

    with pytest.raises(SystemExit) as bad_exc:
        mod.main(["--unknown-release-flag"])
    assert bad_exc.value.code == 2
    capsys.readouterr()

    # Missing directory -> exit 1 with diagnostic
    missing_dir = tmp_path / "does-not-exist"
    assert mod.main(["--out-dir", str(missing_dir), "--verify-only"]) == 1
    assert "package-release: ERROR:" in capsys.readouterr().err

    # Corrupt wheel (zipfile.BadZipFile) -> exit 1
    bad_wheel_dir = tmp_path / "bad-wheel"
    wheel_path, _ = _stage_minimal_release_dir(mod, bad_wheel_dir)
    wheel_path.write_bytes(b"not-a-zip-archive")
    mod.write_sha256sums(bad_wheel_dir)
    assert mod.main(["--out-dir", str(bad_wheel_dir), "--verify-only"]) == 1
    assert "package-release: ERROR:" in capsys.readouterr().err

    # Corrupt sdist (tarfile.TarError) -> exit 1
    bad_sdist_dir = tmp_path / "bad-sdist"
    _, sdist_path = _stage_minimal_release_dir(mod, bad_sdist_dir)
    sdist_path.write_bytes(b"not-a-gzip-tar-archive")
    mod.write_sha256sums(bad_sdist_dir)
    assert mod.main(["--out-dir", str(bad_sdist_dir), "--verify-only"]) == 1
    assert "package-release: ERROR:" in capsys.readouterr().err

    # Invalid SOURCE_DATE_EPOCH (ValueError) during --skip-build -> exit 1
    epoch_dir = tmp_path / "bad-epoch"
    _stage_minimal_release_dir(mod, epoch_dir)
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "not-an-int")
    assert mod.main(["--out-dir", str(epoch_dir), "--skip-build"]) == 1
    err = capsys.readouterr().err
    assert "package-release: ERROR:" in err
    assert "SOURCE_DATE_EPOCH" in err


@pytest.mark.parametrize(
    "exc",
    [
        RuntimeError("boom runtime"),
        OSError("disk full"),
        KeyError("version"),
        subprocess.CalledProcessError(2, ["uv", "build"]),
    ],
)
def test_package_release_main_handles_pipeline_exceptions(
    exc: Exception, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = _load_package_release()

    def _raise(_args: object) -> None:
        raise exc

    monkeypatch.setattr(mod, "_execute_release_pipeline", _raise)
    assert mod.main(["--verify-only"]) == 1
    assert "package-release: ERROR:" in capsys.readouterr().err


def _setup_bootstrap_verify_stubs(
    tmp_path: Path, name: str
) -> tuple[Path, Path, Path, dict[str, str]]:
    """Create isolated work_dir, stub uv, and logging stub clinicalgpt binary."""
    case_dir = tmp_path / name
    work_dir = case_dir / "work"
    prefix = case_dir / "venv"
    fake_bin = case_dir / "fake_bin"
    log_path = case_dir / "cli_calls.jsonl"

    work_dir.mkdir(parents=True)
    (prefix / "bin").mkdir(parents=True)
    fake_bin.mkdir(parents=True)

    (work_dir / ".env.example").write_text(
        "CLINICALGPT_EXECUTION_MODE=local_openai\nCLINICALGPT_HOST=127.0.0.1\n",
        encoding="utf-8",
    )

    fake_uv = fake_bin / "uv"
    fake_uv.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    fake_uv.chmod(0o755)

    stub_py = prefix / "bin" / "python"
    stub_py.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    stub_py.chmod(0o755)

    stub_cli = prefix / "bin" / "clinicalgpt"
    stub_cli.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        f"with open({str(log_path)!r}, 'a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps({'mode': os.environ.get('CLINICALGPT_EXECUTION_MODE'), "
        "'argv': sys.argv[1:]}) + '\\n')\n",
        encoding="utf-8",
    )
    stub_cli.chmod(0o755)

    env = dict(os.environ)
    env["PATH"] = f"{fake_bin}:{os.environ.get('PATH', '')}"
    env.pop("CLINICALGPT_MODELS_MANIFEST", None)
    env.pop("CLINICALGPT_EXECUTION_MODE", None)
    return work_dir, prefix, log_path, env


def _read_cli_calls(log_path: Path) -> list[dict[str, object]]:
    """Read logged JSON lines from the stub clinicalgpt binary."""
    return [
        json.loads(line)
        for line in log_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_bootstrap_verify_isolated_cwd_mock_and_manifest_precedence(tmp_path: Path) -> None:
    expected_manifest = str((REPO_ROOT / "models.toml").resolve())

    # Isolated cwd without models.toml and CLINICALGPT_MODELS_MANIFEST unset
    work_dir, prefix, log_path, env = _setup_bootstrap_verify_stubs(tmp_path, "mock_isolated")
    res = _run_bootstrap(
        ["--mode", "mock", "--prefix", str(prefix), "--init-env", "--verify"],
        cwd=work_dir,
        env=env,
    )
    assert res.returncode == 0, res.stderr
    assert "CLINICALGPT_EXECUTION_MODE=mock" in (work_dir / ".env").read_text(encoding="utf-8")
    calls = _read_cli_calls(log_path)
    assert calls == [
        {
            "mode": "mock",
            "argv": ["doctor", "--no-check-endpoints", "--manifest", expected_manifest],
        },
        {"mode": "mock", "argv": ["smoke"]},
    ]

    # Precedence: local ./models.toml in cwd suppresses --manifest
    work_local, prefix_local, log_local, env_local = _setup_bootstrap_verify_stubs(
        tmp_path, "local_manifest"
    )
    (work_local / "models.toml").write_text("schema_version = 1\n", encoding="utf-8")
    res_local = _run_bootstrap(
        ["--mode", "mock", "--prefix", str(prefix_local), "--verify"],
        cwd=work_local,
        env=env_local,
    )
    assert res_local.returncode == 0, res_local.stderr
    assert _read_cli_calls(log_local) == [
        {"mode": "mock", "argv": ["doctor", "--no-check-endpoints"]},
        {"mode": "mock", "argv": ["smoke"]},
    ]


@pytest.mark.parametrize("manifest_override", ["", "/custom/models.toml"])
def test_bootstrap_verify_respects_explicit_manifest_env_override(
    tmp_path: Path, manifest_override: str
) -> None:
    work_dir, prefix, log_path, env = _setup_bootstrap_verify_stubs(tmp_path, "env_override")
    env["CLINICALGPT_MODELS_MANIFEST"] = manifest_override
    res = _run_bootstrap(
        ["--mode", "mock", "--prefix", str(prefix), "--verify"],
        cwd=work_dir,
        env=env,
    )
    assert res.returncode == 0, res.stderr
    assert _read_cli_calls(log_path) == [
        {"mode": "mock", "argv": ["doctor", "--no-check-endpoints"]},
        {"mode": "mock", "argv": ["smoke"]},
    ]


def test_bootstrap_verify_wheel_dev_and_dry_run_modes(tmp_path: Path) -> None:
    expected_manifest = str((REPO_ROOT / "models.toml").resolve())

    # Wheel mode: never appends --manifest and does not force mock on doctor
    work_w, prefix_w, log_w, env_w = _setup_bootstrap_verify_stubs(tmp_path, "wheel_mode")
    wheel_file = work_w / "clinicalgpt-2.0.0-py3-none-any.whl"
    wheel_file.write_bytes(b"wheel")
    res_w = _run_bootstrap(
        ["--mode", "wheel", "--wheel", str(wheel_file), "--prefix", str(prefix_w), "--verify"],
        cwd=work_w,
        env=env_w,
    )
    assert res_w.returncode == 0, res_w.stderr
    assert _read_cli_calls(log_w) == [
        {"mode": None, "argv": ["doctor", "--no-check-endpoints"]},
        {"mode": "mock", "argv": ["smoke"]},
    ]

    # Dev mode: appends --manifest outside repo, does not force mock on doctor
    work_d, prefix_d, log_d, env_d = _setup_bootstrap_verify_stubs(tmp_path, "dev_mode")
    res_d = _run_bootstrap(
        ["--mode", "dev", "--prefix", str(prefix_d), "--verify"],
        cwd=work_d,
        env=env_d,
    )
    assert res_d.returncode == 0, res_d.stderr
    assert _read_cli_calls(log_d) == [
        {"mode": None, "argv": ["doctor", "--no-check-endpoints", "--manifest", expected_manifest]},
        {"mode": "mock", "argv": ["smoke"]},
    ]

    # Dry-run in isolated cwd prints mock doctor --manifest and smoke without running stub
    work_dry, prefix_dry, log_dry, env_dry = _setup_bootstrap_verify_stubs(tmp_path, "dry_run")
    res_dry = _run_bootstrap(
        ["--mode", "mock", "--prefix", str(prefix_dry), "--verify", "--dry-run"],
        cwd=work_dry,
        env=env_dry,
    )
    assert res_dry.returncode == 0, res_dry.stderr
    assert "CLINICALGPT_EXECUTION_MODE=mock" in res_dry.stdout
    assert "doctor --no-check-endpoints --manifest" in res_dry.stdout
    assert "smoke" in res_dry.stdout
    assert not log_dry.exists()
