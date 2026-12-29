#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Stage a secret-free Hugging Face Space bundle derived from the root Dockerfile SSOT."""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

ROOT_OFFLINE_ANCHOR = "    HF_HUB_OFFLINE=1"
ROOT_ENTRYPOINT = (
    'ENTRYPOINT ["/usr/bin/python3", "-m", "uvicorn", '
    '"clinicalgpt.main:app", "--host", "0.0.0.0", "--port", "8000"]'
)
SPACE_ENTRYPOINT = (
    'ENTRYPOINT ["/usr/bin/python3", "-m", "uvicorn", '
    '"clinicalgpt.main:app", "--host", "0.0.0.0", "--port", "8000", '
    '"--proxy-headers", "--forwarded-allow-ips", "*"]'
)

SPACE_ENV_LINES: tuple[str, ...] = (
    "HF_HUB_OFFLINE=0",
    "CLINICALGPT_HOST=0.0.0.0",
    "CLINICALGPT_PORT=8000",
    "CLINICALGPT_AUTH_MODE=oidc",
    "CLINICALGPT_SHOWCASE_MODE=true",
    "CLINICALGPT_SHOWCASE_ALLOW_UPLOADS=false",
    "CLINICALGPT_SHOWCASE_MAX_TOKENS=512",
    "CLINICALGPT_SHOWCASE_MOCK_FALLBACK=true",
    "CLINICALGPT_EXECUTION_MODE=hf_router",
    "CLINICALGPT_MODEL_PROFILE=remote_hf_router",
    "CLINICALGPT_PERSISTENCE_ENABLED=false",
    "CLINICALGPT_SEARCH_WEB_DEFAULT=false",
    "CLINICALGPT_TRUST_PROXY_HEADERS=true",
    "CLINICALGPT_RATE_LIMIT_RPM=20",
    "CLINICALGPT_LANCEDB_PATH=/tmp/lancedb_data",
)

ROOT_COPY_FILES: tuple[str, ...] = (
    "pyproject.toml",
    "uv.lock",
    ".python-version",
    "models.toml",
    "LICENSE",
    "LICENSE-APACHE",
    "NOTICE",
    "THIRD_PARTY_NOTICES.md",
)

SECRET_PATTERN = re.compile(r"(?:hf_[A-Za-z0-9]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)")


def render_space_dockerfile(root_dockerfile_text: str) -> str:
    """Derive the Hugging Face Space Dockerfile from the canonical root Dockerfile."""
    if ROOT_OFFLINE_ANCHOR not in root_dockerfile_text:
        raise ValueError("Root Dockerfile is missing expected HF_HUB_OFFLINE=1 anchor")
    if ROOT_ENTRYPOINT not in root_dockerfile_text:
        raise ValueError("Root Dockerfile is missing expected uvicorn ENTRYPOINT anchor")

    env_block = " \\\n".join(f"    {item}" for item in SPACE_ENV_LINES)
    derived = root_dockerfile_text.replace(ROOT_OFFLINE_ANCHOR, env_block, 1)
    return derived.replace(ROOT_ENTRYPOINT, SPACE_ENTRYPOINT, 1)


def _validate_bundle_file(file_path: Path) -> None:
    """Fail closed if a staged Space file is an env file or matches secret patterns."""
    if file_path.name.startswith(".env"):
        raise RuntimeError(f"Forbidden env file in Space bundle: {file_path}")
    try:
        text = file_path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return
    if SECRET_PATTERN.search(text):
        raise RuntimeError(f"Potential secret detected in Space bundle: {file_path}")


def verify_bundle_secret_free(bundle_dir: Path) -> None:
    """Verify every regular file in bundle_dir contains no env files or leaked secrets."""
    for file_path in sorted(bundle_dir.rglob("*")):
        if file_path.is_file():
            _validate_bundle_file(file_path)


def _resolve_safe_out_dir(repo_root: Path, out_dir: Path) -> Path:
    """Resolve out_dir and refuse destructive writes to repo_root or filesystem root."""
    resolved_out = out_dir.resolve()
    resolved_repo = repo_root.resolve()
    if resolved_out in {resolved_repo, resolved_out.parent}:
        raise ValueError(f"Refusing unsafe output directory: {out_dir}")
    if resolved_repo in resolved_out.parents:
        raise ValueError(f"Refusing output directory inside repository root: {out_dir}")
    return resolved_out


def _write_bundle_file(resolved_out: Path, filename: str, content: str) -> Path:
    """Safely write a UTF-8 file strictly inside resolved_out."""
    safe_name = Path(filename).name
    target = (resolved_out / safe_name).resolve()
    if target.parent != resolved_out:
        raise ValueError(f"Unsafe bundle path outside output directory: {target}")
    with target.open("w", encoding="utf-8") as fh:
        fh.write(content)
    return target


def stage_hf_space_bundle(*, repo_root: Path = REPO_ROOT, out_dir: Path) -> Path:
    """Assemble and verify a secret-free Hugging Face Space bundle in out_dir."""
    resolved_out = _resolve_safe_out_dir(repo_root, out_dir)
    root_dockerfile = repo_root / "Dockerfile"
    space_readme = repo_root / "deploy" / "hf-space" / "README.md"

    if resolved_out.exists():
        shutil.rmtree(resolved_out)
    resolved_out.mkdir(parents=True, exist_ok=True)

    derived_dockerfile = render_space_dockerfile(root_dockerfile.read_text(encoding="utf-8"))
    _write_bundle_file(resolved_out, "Dockerfile", derived_dockerfile)
    shutil.copy2(space_readme, resolved_out / "README.md")

    for rel_name in ROOT_COPY_FILES:
        shutil.copy2(repo_root / rel_name, resolved_out / rel_name)

    shutil.copytree(
        repo_root / "src",
        resolved_out / "src",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".env*"),
    )
    verify_bundle_secret_free(resolved_out)
    return resolved_out


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    """Parse command-line options for the Hugging Face Space bundle stager."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out-dir",
        type=Path,
        required=True,
        help="Destination directory outside the repository for the staged Space bundle.",
    )
    return parser.parse_args(list(argv) if argv is not None else None)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint to stage and verify a Hugging Face Space bundle."""
    args = _parse_args(argv)
    try:
        staged = stage_hf_space_bundle(out_dir=args.out_dir)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"stage_hf_space: ERROR: {exc}", file=sys.stderr)
        return 1
    print(f"stage_hf_space: OK (verified secret-free Space bundle in {staged})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
