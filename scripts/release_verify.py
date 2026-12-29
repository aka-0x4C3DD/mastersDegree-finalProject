# SPDX-License-Identifier: Apache-2.0
"""Pure archive, SBOM, requirements, and SHA256SUMS verification helpers for release staging."""

from __future__ import annotations

import hashlib
import json
import tarfile
import zipfile
from pathlib import Path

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
    for raw in path.read_text(encoding="utf-8").splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith(("-e ", "clinicalgpt @")):
            raise RuntimeError(f"Runtime requirements must not emit project entry: {stripped!r}")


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


def write_sha256sums(out_dir: Path) -> Path:
    """Write sorted GNU-compatible SHA256SUMS for all staged files in out_dir."""
    resolved_dir = out_dir.resolve()
    lines = [
        f"{_sha256_file(item)}  {item.name}"
        for item in sorted(resolved_dir.iterdir(), key=lambda p: p.name)
        if item.is_file() and item.name != SHA256SUMS_FILENAME
    ]
    return _write_utf8_artifact(resolved_dir, SHA256SUMS_FILENAME, "\n".join(lines) + "\n")


def _parse_sha256_entry(line_no: int, raw: str) -> tuple[str, str]:
    """Parse one GNU SHA256SUMS line into (digest, filename) or raise RuntimeError."""
    parts = raw.split("  ", 1)
    if len(parts) != 2 or len(parts[0]) != 64:
        raise RuntimeError(f"Malformed SHA256SUMS line #{line_no}: {raw!r}")
    return parts[0], parts[1]


def _verify_artifact_digest(out_dir: Path, name: str, expected_digest: str) -> None:
    """Verify a checksummed artifact exists and matches its recorded SHA-256 digest."""
    target = out_dir / name
    if not target.is_file():
        raise RuntimeError(f"Missing checksummed artifact: {target}")
    actual = _sha256_file(target)
    if actual != expected_digest:
        raise RuntimeError(f"SHA-256 mismatch for {name}: expected {expected_digest}, got {actual}")


def verify_sha256sums(out_dir: Path) -> int:
    """Verify SHA256SUMS entries and confirm no unlisted files exist in out_dir."""
    sums_path = out_dir / SHA256SUMS_FILENAME
    if not sums_path.is_file():
        raise RuntimeError(f"Missing checksum file: {sums_path}")
    recorded: dict[str, str] = {}
    for line_no, raw in enumerate(sums_path.read_text(encoding="utf-8").splitlines(), start=1):
        if not raw.strip():
            continue
        digest, name = _parse_sha256_entry(line_no, raw)
        _verify_artifact_digest(out_dir, name, digest)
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
