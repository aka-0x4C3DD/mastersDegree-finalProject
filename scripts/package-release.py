#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Build, stage, checksum, SBOM-export, and smoke-verify ClinicalGPT release artifacts."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess  # nosec B404
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent

REQUIRED_WHEEL_ENTRIES: tuple[str, ...] = (
    "clinicalgpt/_models.toml",
    "clinicalgpt/static/vendor/vendor-manifest.json",
)

REQUIRED_SDIST_ENTRIES: tuple[str, ...] = (
    "models.toml",
    "uv.lock",
    ".python-version",
    "README.md",
    "LICENSE",
    "LICENSE-APACHE",
    "NOTICE",
    "THIRD_PARTY_NOTICES.md",
)

STAGED_REFERENCE_FILES: tuple[tuple[Path, str], ...] = (
    (Path("models.toml"), "models.toml"),
    (Path(".env.example"), ".env.example"),
    (Path("src/clinicalgpt/static/vendor/vendor-manifest.json"), "vendor-manifest.json"),
    (Path("LICENSE"), "LICENSE"),
    (Path("LICENSE-APACHE"), "LICENSE-APACHE"),
    (Path("NOTICE"), "NOTICE"),
    (Path("THIRD_PARTY_NOTICES.md"), "THIRD_PARTY_NOTICES.md"),
)

SBOM_CORE_FILENAME = "clinicalgpt-python-sbom.cdx.json"
SBOM_ALL_EXTRAS_FILENAME = "clinicalgpt-python-all-extras-sbom.cdx.json"
REQUIREMENTS_RUNTIME_FILENAME = "requirements-runtime.txt"
PACKAGING_MANIFEST_FILENAME = "packaging-manifest.json"
SHA256SUMS_FILENAME = "SHA256SUMS"

NON_BUNDLEABLE_REQUIREMENTS: tuple[dict[str, str], ...] = (
    {
        "category": "container_and_vm_runtimes",
        "summary": "Docker or Podman (with Compose and rootless user-namespace setup).",
        "reason": "Host OS virtualization runtime cannot be embedded in a Python wheel.",
    },
    {
        "category": "gpu_hardware_and_drivers",
        "summary": "Host NVIDIA driver + NVIDIA Container Toolkit, ROCm, or Apple MPS runtime.",
        "reason": "Kernel/hardware-specific drivers must be provisioned on the target host.",
    },
    {
        "category": "inference_engines_and_weights",
        "summary": (
            "External OpenAI-compatible servers (llama-server/vLLM/SGLang) and Hugging Face "
            "weights pinned in models.toml (including gated Google HAI-DEF models)."
        ),
        "reason": "Multi-GB weights and upstream Terms of Use click-through cannot be bundled.",
    },
    {
        "category": "credentials_and_secrets",
        "summary": (
            "HF_TOKEN, NCBI_API_KEY, CLINICALGPT_OIDC_* provider settings, and "
            "CLINICALGPT_MASTER_KEY / CLINICALGPT_KEYRING_JSON."
        ),
        "reason": "Secrets and deployment identity must never be packaged in release artifacts.",
    },
    {
        "category": "optional_runtime_downloads",
        "summary": "Playwright Chromium headless shell and optional [office] Docling assets.",
        "reason": "Large platform-specific binaries downloaded on demand when extras are enabled.",
    },
    {
        "category": "host_local_agent_state",
        "summary": "Private ~/.gemini history, local caches, and MCP service OAuth/API tokens.",
        "reason": "Host-specific personal state and credentials stay strictly outside releases.",
    },
)


def _resolve_executable(name: str) -> str:
    """Resolve an executable name via PATH or raise RuntimeError when unavailable."""
    resolved = shutil.which(name)
    if resolved is None:
        raise RuntimeError(f"Required executable not found on PATH: {name}")
    return resolved


def _run_command(
    cmd: Sequence[str],
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Execute a command without a shell, raising RuntimeError with diagnostics on failure."""
    if not cmd:
        raise ValueError("Command sequence must not be empty")
    exe = cmd[0] if Path(cmd[0]).is_absolute() else _resolve_executable(cmd[0])
    resolved_cmd = [exe, *cmd[1:]]
    try:
        # Executable resolved via shutil.which / absolute path; shell=False enforced.
        return subprocess.run(  # noqa: S603  # nosec B603
            resolved_cmd,
            cwd=cwd,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip()
        raise RuntimeError(
            f"Command failed (exit {exc.returncode}): {' '.join(resolved_cmd)}\n{detail}"
        ) from exc


def _read_project_metadata(repo_root: Path) -> tuple[str, str, str]:
    """Read package name, version, and .python-version from repository manifests."""
    pyproject_data = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    project = pyproject_data.get("project", {})
    name = str(project["name"])
    version = str(project["version"])
    py_ver_path = repo_root / ".python-version"
    py_ver = py_ver_path.read_text(encoding="utf-8").strip() if py_ver_path.is_file() else ""
    return name, version, py_ver


def _resolve_timestamp() -> tuple[str, int | None]:
    """Return ISO-8601 UTC timestamp and optional parsed SOURCE_DATE_EPOCH."""
    raw_epoch = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    if not raw_epoch:
        return datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), None
    try:
        epoch = int(raw_epoch)
    except ValueError as exc:
        raise ValueError(f"Invalid SOURCE_DATE_EPOCH value: {raw_epoch!r}") from exc
    if epoch < 0:
        raise ValueError(f"SOURCE_DATE_EPOCH must be non-negative, got {epoch}")
    ts = datetime.fromtimestamp(epoch, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return ts, epoch


def _sha256_file(path: Path) -> str:
    """Return lowercase hexadecimal SHA-256 digest of a file."""
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            hasher.update(chunk)
    return hasher.hexdigest()


def _find_single_artifact(out_dir: Path, pattern: str, label: str) -> Path:
    """Return the unique file matching pattern in out_dir or raise RuntimeError."""
    matches = sorted(p for p in out_dir.glob(pattern) if p.is_file())
    if len(matches) != 1:
        raise RuntimeError(
            f"Expected exactly 1 {label} matching {pattern!r} in {out_dir}, found {len(matches)}"
        )
    return matches[0]


def verify_wheel_contents(wheel_path: Path) -> list[str]:
    """Verify required bundled manifest and vendor files exist inside the built wheel."""
    with zipfile.ZipFile(wheel_path) as zf:
        names = set(zf.namelist())
    missing = [entry for entry in REQUIRED_WHEEL_ENTRIES if entry not in names]
    if missing:
        raise RuntimeError(f"Wheel {wheel_path.name} missing required entries: {missing}")
    return sorted(REQUIRED_WHEEL_ENTRIES)


def verify_sdist_contents(sdist_path: Path) -> list[str]:
    """Verify required manifest, lockfile, and legal files exist inside the built sdist."""
    relative_names: set[str] = set()
    with tarfile.open(sdist_path, mode="r:gz") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            parts = member.name.split("/", 1)
            rel = parts[1] if len(parts) == 2 else parts[0]
            relative_names.add(rel)
    missing = [entry for entry in REQUIRED_SDIST_ENTRIES if entry not in relative_names]
    if missing:
        raise RuntimeError(f"Sdist {sdist_path.name} missing required entries: {missing}")
    return sorted(REQUIRED_SDIST_ENTRIES)


def _remove_stale_archives(out_dir: Path, package_name: str) -> None:
    """Remove previously built wheel and sdist archives for package_name in out_dir."""
    for pattern in (f"{package_name}-*.whl", f"{package_name}-*.tar.gz"):
        for old in out_dir.glob(pattern):
            if old.is_file():
                old.unlink()


def _build_distributions(repo_root: Path, out_dir: Path, package_name: str) -> tuple[Path, Path]:
    """Build wheel and sdist into out_dir using uv build and verify their contents."""
    _remove_stale_archives(out_dir, package_name)
    _run_command(
        [
            "uv",
            "build",
            "--wheel",
            "--sdist",
            "--no-create-gitignore",
            "--out-dir",
            str(out_dir),
        ],
        cwd=repo_root,
    )
    wheel_path = _find_single_artifact(out_dir, f"{package_name}-*.whl", "wheel")
    sdist_path = _find_single_artifact(out_dir, f"{package_name}-*.tar.gz", "sdist")
    verify_wheel_contents(wheel_path)
    verify_sdist_contents(sdist_path)
    return wheel_path, sdist_path


def _validate_sbom_file(path: Path) -> None:
    """Validate that a generated CycloneDX 1.5 SBOM file parses cleanly."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("bomFormat") != "CycloneDX":
        raise RuntimeError(f"Invalid CycloneDX SBOM in {path}")
    if payload.get("specVersion") != "1.5":
        raise RuntimeError(
            f"Unexpected CycloneDX specVersion in {path}: {payload.get('specVersion')!r}"
        )


def _validate_requirements_file(path: Path) -> None:
    """Verify exported runtime requirements omit editable or project self-references."""
    lines = path.read_text(encoding="utf-8").splitlines()
    for raw in lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith(("-e ", "clinicalgpt @")):
            raise RuntimeError(f"Runtime requirements must not emit project entry: {stripped!r}")


def _export_sboms_and_requirements(
    repo_root: Path, out_dir: Path, *, skip_if_present: bool
) -> None:
    """Export CycloneDX 1.5 SBOMs and hash-pinned runtime requirements via uv export."""
    sbom_core = out_dir / SBOM_CORE_FILENAME
    sbom_all = out_dir / SBOM_ALL_EXTRAS_FILENAME
    reqs_path = out_dir / REQUIREMENTS_RUNTIME_FILENAME

    if not (skip_if_present and sbom_core.is_file()):
        _run_command(
            [
                "uv",
                "export",
                "--frozen",
                "--no-dev",
                "--format",
                "cyclonedx1.5",
                "--output-file",
                str(sbom_core),
            ],
            cwd=repo_root,
        )
    if not (skip_if_present and sbom_all.is_file()):
        _run_command(
            [
                "uv",
                "export",
                "--frozen",
                "--all-extras",
                "--no-dev",
                "--format",
                "cyclonedx1.5",
                "--output-file",
                str(sbom_all),
            ],
            cwd=repo_root,
        )
    if not (skip_if_present and reqs_path.is_file()):
        _run_command(
            [
                "uv",
                "export",
                "--frozen",
                "--no-dev",
                "--no-emit-project",
                "--format",
                "requirements.txt",
                "--output-file",
                str(reqs_path),
            ],
            cwd=repo_root,
        )

    _validate_sbom_file(sbom_core)
    _validate_sbom_file(sbom_all)
    _validate_requirements_file(reqs_path)


def _stage_reference_files(repo_root: Path, out_dir: Path) -> None:
    """Stage read-only copies of manifest, env template, vendor manifest, and legal files."""
    for src_rel, dest_name in STAGED_REFERENCE_FILES:
        src_path = repo_root / src_rel
        if not src_path.is_file():
            raise RuntimeError(f"Required staging source file missing: {src_path}")
        dest_path = out_dir / dest_name
        if dest_path.exists():
            dest_path.chmod(0o644)
        shutil.copy2(src_path, dest_path)
        dest_path.chmod(0o444)


def _collect_host_tool_availability() -> dict[str, bool]:
    """Probe availability of relevant build, container, and security tools on PATH."""
    tools = ("uv", "python3", "docker", "podman", "syft", "trivy", "shellcheck")
    return {tool: shutil.which(tool) is not None for tool in tools}


def _handle_container_option(repo_root: Path, *, with_container: bool) -> dict[str, Any]:
    """Optionally run an unpushed OCI build check when --with-container is requested."""
    if not with_container:
        return {"requested": False, "runtime": None, "status": "not_requested"}
    runtime = shutil.which("podman") or shutil.which("docker")
    if runtime is None:
        msg = "skipped (neither podman nor docker executable found on PATH)"
        print(f"package-release: container check {msg}")
        return {"requested": True, "runtime": None, "status": msg}
    _run_command(
        [
            runtime,
            "build",
            "-f",
            str(repo_root / "Dockerfile"),
            "-t",
            "clinicalgpt:staged-local",
            ".",
        ],
        cwd=repo_root,
    )
    return {"requested": True, "runtime": Path(runtime).name, "status": "built_local_no_push"}


def _write_utf8_artifact(out_dir: Path, filename: str, content: str) -> Path:
    """Safely write a UTF-8 artifact file strictly within out_dir."""
    resolved_dir = out_dir.resolve()
    safe_name = Path(filename).name
    target = (resolved_dir / safe_name).resolve()
    if target.parent != resolved_dir:
        raise ValueError(f"Unsafe artifact path outside output directory: {target}")
    with target.open("w", encoding="utf-8") as fh:
        fh.write(content)
    return target


def _write_packaging_manifest(
    out_dir: Path,
    *,
    package_name: str,
    package_version: str,
    python_version_file: str,
    container_info: dict[str, Any],
) -> Path:
    """Write deterministic packaging-manifest.json summarizing artifacts and host tooling."""
    resolved_dir = out_dir.resolve()
    timestamp, epoch = _resolve_timestamp()
    excluded = {PACKAGING_MANIFEST_FILENAME, SHA256SUMS_FILENAME}
    artifacts = [
        {
            "name": item.name,
            "size_bytes": item.stat().st_size,
            "sha256": _sha256_file(item),
        }
        for item in sorted(resolved_dir.iterdir(), key=lambda p: p.name)
        if item.is_file() and item.name not in excluded
    ]
    manifest: dict[str, Any] = {
        "schema_version": 1,
        "package_name": package_name,
        "package_version": package_version,
        "generated_at": timestamp,
        "source_date_epoch": epoch,
        "python_version_file": python_version_file,
        "build_python": platform.python_version(),
        "host_tools": _collect_host_tool_availability(),
        "container": container_info,
        "artifacts": artifacts,
        "non_bundleable_requirements": list(NON_BUNDLEABLE_REQUIREMENTS),
    }
    return _write_utf8_artifact(
        resolved_dir,
        PACKAGING_MANIFEST_FILENAME,
        json.dumps(manifest, indent=2) + "\n",
    )


def write_sha256sums(out_dir: Path) -> Path:
    """Write sorted GNU-compatible SHA256SUMS for all staged files in out_dir."""
    resolved_dir = out_dir.resolve()
    lines = [
        f"{_sha256_file(item)}  {item.name}"
        for item in sorted(resolved_dir.iterdir(), key=lambda p: p.name)
        if item.is_file() and item.name != SHA256SUMS_FILENAME
    ]
    return _write_utf8_artifact(resolved_dir, SHA256SUMS_FILENAME, "\n".join(lines) + "\n")


def verify_sha256sums(out_dir: Path) -> int:
    """Verify SHA256SUMS entries and confirm no unlisted files exist in out_dir."""
    sums_path = out_dir / SHA256SUMS_FILENAME
    if not sums_path.is_file():
        raise RuntimeError(f"Missing checksum file: {sums_path}")
    recorded: dict[str, str] = {}
    for line_no, raw in enumerate(sums_path.read_text(encoding="utf-8").splitlines(), start=1):
        if not raw.strip():
            continue
        parts = raw.split("  ", 1)
        if len(parts) != 2 or len(parts[0]) != 64:
            raise RuntimeError(f"Malformed SHA256SUMS line #{line_no}: {raw!r}")
        digest, name = parts
        target = out_dir / name
        if not target.is_file():
            raise RuntimeError(f"Missing checksummed artifact: {target}")
        actual = _sha256_file(target)
        if actual != digest:
            raise RuntimeError(f"SHA-256 mismatch for {name}: expected {digest}, got {actual}")
        recorded[name] = digest

    actual_files = {
        p.name for p in out_dir.iterdir() if p.is_file() and p.name != SHA256SUMS_FILENAME
    }
    unlisted = sorted(actual_files - set(recorded))
    if unlisted:
        raise RuntimeError(f"Unlisted artifact(s) absent from SHA256SUMS: {unlisted}")
    return len(recorded)


def verify_release_directory(out_dir: Path, package_name: str) -> int:
    """Verify SHA256SUMS, required files, archive contents, and SBOMs in out_dir."""
    if not out_dir.is_dir():
        raise RuntimeError(f"Release directory does not exist: {out_dir}")
    count = verify_sha256sums(out_dir)

    wheel_path = _find_single_artifact(out_dir, f"{package_name}-*.whl", "wheel")
    sdist_path = _find_single_artifact(out_dir, f"{package_name}-*.tar.gz", "sdist")
    verify_wheel_contents(wheel_path)
    verify_sdist_contents(sdist_path)

    _validate_sbom_file(out_dir / SBOM_CORE_FILENAME)
    _validate_sbom_file(out_dir / SBOM_ALL_EXTRAS_FILENAME)
    _validate_requirements_file(out_dir / REQUIREMENTS_RUNTIME_FILENAME)

    manifest_path = out_dir / PACKAGING_MANIFEST_FILENAME
    if not manifest_path.is_file():
        raise RuntimeError(f"Missing {PACKAGING_MANIFEST_FILENAME} in {out_dir}")
    json.loads(manifest_path.read_text(encoding="utf-8"))

    for _, staged_name in STAGED_REFERENCE_FILES:
        if not (out_dir / staged_name).is_file():
            raise RuntimeError(f"Missing staged reference file: {out_dir / staged_name}")
    return count


def _install_wheel_into_venv(venv_dir: Path, wheel_path: Path, reqs_path: Path | None) -> Path:
    """Create a clean virtualenv and install wheel with locked runtime dependencies."""
    uv_exe = shutil.which("uv")
    if uv_exe is not None:
        _run_command([uv_exe, "venv", "--python", sys.executable, str(venv_dir)])
        venv_python = venv_dir / "bin" / "python"
        _install_with_uv(uv_exe, venv_python, wheel_path, reqs_path)
        return venv_python

    _run_command([sys.executable, "-m", "venv", str(venv_dir)])
    venv_python = venv_dir / "bin" / "python"
    pip_exe = venv_dir / "bin" / "pip"
    if reqs_path is not None and reqs_path.is_file():
        _run_command([str(pip_exe), "install", "-r", str(reqs_path)])
        _run_command([str(pip_exe), "install", "--no-deps", str(wheel_path)])
    else:
        _run_command([str(pip_exe), "install", str(wheel_path)])
    return venv_python


def _install_with_uv(
    uv_exe: str, venv_python: Path, wheel_path: Path, reqs_path: Path | None
) -> None:
    """Install wheel + locked runtime dependencies using uv pip install (offline first)."""
    if reqs_path is not None and reqs_path.is_file():
        try:
            _run_command(
                [
                    uv_exe,
                    "pip",
                    "install",
                    "--python",
                    str(venv_python),
                    "--offline",
                    "-r",
                    str(reqs_path),
                ]
            )
            _run_command(
                [
                    uv_exe,
                    "pip",
                    "install",
                    "--python",
                    str(venv_python),
                    "--offline",
                    "--no-deps",
                    str(wheel_path),
                ]
            )
            return
        except RuntimeError:
            _run_command(
                [uv_exe, "pip", "install", "--python", str(venv_python), "-r", str(reqs_path)]
            )
            _run_command(
                [
                    uv_exe,
                    "pip",
                    "install",
                    "--python",
                    str(venv_python),
                    "--no-deps",
                    str(wheel_path),
                ]
            )
            return
    try:
        _run_command(
            [uv_exe, "pip", "install", "--python", str(venv_python), "--offline", str(wheel_path)]
        )
    except RuntimeError:
        _run_command([uv_exe, "pip", "install", "--python", str(venv_python), str(wheel_path)])


def _smoke_test_wheel(wheel_path: Path, reqs_path: Path | None) -> None:
    """Install built wheel into a clean temporary venv outside repo root and smoke-verify CLI."""
    with tempfile.TemporaryDirectory(prefix="clinicalgpt-wheel-smoke-") as tmp_root_str:
        tmp_root = Path(tmp_root_str)
        venv_dir = tmp_root / "venv"
        work_dir = tmp_root / "work"
        work_dir.mkdir()

        venv_python = _install_wheel_into_venv(venv_dir, wheel_path, reqs_path)
        cli_bin = venv_dir / "bin" / "clinicalgpt"

        base_env = dict(os.environ)
        base_env.pop("CLINICALGPT_MODELS_MANIFEST", None)
        base_env.pop("PYTHONPATH", None)

        doc_res = _run_command(
            [str(cli_bin), "doctor", "--no-check-endpoints"],
            cwd=work_dir,
            env=base_env,
        )
        if "models.toml:    OK" not in doc_res.stdout:
            raise RuntimeError(f"Wheel doctor check failed:\n{doc_res.stdout}")

        mock_env = {**base_env, "CLINICALGPT_EXECUTION_MODE": "mock"}
        smoke_res = _run_command([str(cli_bin), "smoke"], cwd=work_dir, env=mock_env)
        if "llm_ready: True" not in smoke_res.stdout:
            raise RuntimeError(f"Wheel smoke check failed:\n{smoke_res.stdout}")

        probe_code = (
            "from pathlib import Path; "
            "import sys; "
            "import clinicalgpt; "
            "from clinicalgpt.config import defaults; "
            "pkg = Path(clinicalgpt.__file__).resolve().parent; "
            "venv = Path(sys.argv[1]).resolve(); "
            "assert pkg.is_relative_to(venv), pkg; "
            "assert defaults._BUNDLED_MODELS_MANIFEST.is_file(); "
            "assert (pkg / 'static' / 'vendor' / 'vendor-manifest.json').is_file(); "
            "assert defaults.load_models_manifest().default_profile == 'local_8_16gb_haidef'"
        )
        _run_command(
            [str(venv_python), "-c", probe_code, str(venv_dir)],
            cwd=work_dir,
            env=base_env,
        )


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse command-line options for release packaging and verification."""
    parser = argparse.ArgumentParser(
        description="Build, stage, checksum, SBOM-export, and verify ClinicalGPT release artifacts."
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("dist/release"),
        help="Staging directory for release artifacts (default: dist/release).",
    )
    parser.add_argument(
        "--skip-build",
        action="store_true",
        help=(
            "Skip uv build (and uv export if outputs exist) and re-stage/checksum "
            "existing artifacts."
        ),
    )
    parser.add_argument(
        "--with-container",
        action="store_true",
        help="Optionally verify an unpushed OCI build via podman or docker when available.",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Verify SHA256SUMS, archive contents, SBOMs, and staged files in --out-dir.",
    )
    parser.add_argument(
        "--smoke-wheel",
        action="store_true",
        help="Install the built wheel into a clean temporary venv and run doctor + mock smoke.",
    )
    return parser.parse_args(list(argv) if argv is not None else None)


def _execute_release_pipeline(args: argparse.Namespace) -> None:
    """Execute the release build, staging, checksum, and verification pipeline."""
    out_dir = args.out_dir if args.out_dir.is_absolute() else (REPO_ROOT / args.out_dir)
    package_name, package_version, py_ver = _read_project_metadata(REPO_ROOT)

    if args.verify_only:
        verified_count = verify_release_directory(out_dir, package_name)
        wheel_path = _find_single_artifact(out_dir, f"{package_name}-*.whl", "wheel")
        if args.smoke_wheel:
            _smoke_test_wheel(wheel_path, out_dir / REQUIREMENTS_RUNTIME_FILENAME)
        print(f"package-release: VERIFIED ({verified_count} checksummed files in {out_dir})")
        return

    out_dir.mkdir(parents=True, exist_ok=True)
    if args.skip_build:
        wheel_path = _find_single_artifact(out_dir, f"{package_name}-*.whl", "wheel")
        sdist_path = _find_single_artifact(out_dir, f"{package_name}-*.tar.gz", "sdist")
        verify_wheel_contents(wheel_path)
        verify_sdist_contents(sdist_path)
    else:
        wheel_path, sdist_path = _build_distributions(REPO_ROOT, out_dir, package_name)

    _export_sboms_and_requirements(REPO_ROOT, out_dir, skip_if_present=args.skip_build)
    _stage_reference_files(REPO_ROOT, out_dir)
    container_info = _handle_container_option(REPO_ROOT, with_container=args.with_container)
    _write_packaging_manifest(
        out_dir,
        package_name=package_name,
        package_version=package_version,
        python_version_file=py_ver,
        container_info=container_info,
    )
    write_sha256sums(out_dir)
    verified_count = verify_release_directory(out_dir, package_name)

    if args.smoke_wheel:
        _smoke_test_wheel(wheel_path, out_dir / REQUIREMENTS_RUNTIME_FILENAME)

    print(
        f"package-release: OK ({package_name} {package_version}, {verified_count} files staged in "
        f"{out_dir}, wheel={wheel_path.name}, sdist={sdist_path.name})"
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Run the release packaging or verification pipeline and return process exit code."""
    args = parse_args(argv)
    try:
        _execute_release_pipeline(args)
    except (
        RuntimeError,
        ValueError,
        OSError,
        KeyError,
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        tarfile.TarError,
        subprocess.CalledProcessError,
    ) as exc:
        print(f"package-release: ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
