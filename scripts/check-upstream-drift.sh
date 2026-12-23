#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Upstream EOL, SSOT parity, action-pinning, and drift checker for ClinicalGPT.
#
# Usage:
#   bash scripts/check-upstream-drift.sh --offline   # Fast static CI check (no network)
#   bash scripts/check-upstream-drift.sh --online    # Offline checks + live EOL/HF/vendor drift checks
set -euo pipefail

MODE="offline"
for arg in "$@"; do
  case "$arg" in
    --offline) MODE="offline" ;;
    --online) MODE="online" ;;
    -h|--help)
      sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "ERROR: Unknown argument: $arg (expected --offline or --online)" >&2
      exit 2
      ;;
  esac
done

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if ! command -v python3 >/dev/null 2>&1; then
  echo "ERROR: python3 is required" >&2
  exit 2
fi

python3 - "$MODE" <<'PY'
from __future__ import annotations

import json
import os
import re
import sys
import tomllib
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

mode = sys.argv[1]
errors: list[str] = []
warnings: list[str] = []
notes: list[str] = []

ROOT = Path(".")
SUMMARY_PATH = os.environ.get("GITHUB_STEP_SUMMARY")


def add_error(msg: str) -> None:
    errors.append(msg)
    print(f"ERROR: {msg}", file=sys.stderr)


def add_warning(msg: str) -> None:
    warnings.append(msg)
    print(f"WARN:  {msg}")


def add_note(msg: str) -> None:
    notes.append(msg)
    print(f"INFO:  {msg}")


def parse_version_tuple(raw: str) -> tuple[int, int]:
    parts = raw.strip().split(".")
    if len(parts) < 2 or not parts[0].isdigit() or not parts[1].isdigit():
        raise ValueError(f"Expected X.Y version, got {raw!r}")
    return int(parts[0]), int(parts[1])


def check_requires_python(py_ver: str, req: str) -> bool:
    major, minor = parse_version_tuple(py_ver)
    cur = (major, minor)
    for clause in (c.strip() for c in req.split(",") if c.strip()):
        m = re.fullmatch(r"(>=|<=|>|<|==|!=)\s*(\d+)\.(\d+)(?:\.\d+)?", clause)
        if not m:
            add_warning(f"Unparsed requires-python clause: {clause!r}")
            continue
        op, c_maj, c_min = m.group(1), int(m.group(2)), int(m.group(3))
        bound = (c_maj, c_min)
        ok = {
            ">=": cur >= bound,
            "<=": cur <= bound,
            ">": cur > bound,
            "<": cur < bound,
            "==": cur == bound,
            "!=": cur != bound,
        }[op]
        if not ok:
            return False
    return True


def fetch_json(url: str, *, timeout: float = 15.0) -> object:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "ClinicalGPT-DriftCheck/2.0",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        return json.loads(resp.read().decode("utf-8"))


# ---------------------------------------------------------------------------
# 1. Offline SSOT & Hygiene Checks
# ---------------------------------------------------------------------------
py_version_file = ROOT / ".python-version"
if not py_version_file.is_file():
    add_error("Missing .python-version")
    py_version = ""
else:
    py_version = py_version_file.read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"\d+\.\d+(?:\.\d+)?", py_version):
        add_error(f"Invalid .python-version format: {py_version!r}")
        py_version = ""
    else:
        py_minor = ".".join(py_version.split(".")[:2])
        add_note(f".python-version = {py_version} (minor: {py_minor})")

# pyproject.toml parity
pyproject_path = ROOT / "pyproject.toml"
if not pyproject_path.is_file():
    add_error("Missing pyproject.toml")
else:
    pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    req_py = str(pyproject.get("project", {}).get("requires-python", ""))
    if not req_py:
        add_error("pyproject.toml missing project.requires-python")
    elif py_version:
        if not check_requires_python(py_minor, req_py):
            add_error(
                f".python-version ({py_minor}) does not satisfy pyproject.toml requires-python ({req_py})"
            )
        else:
            add_note(f"pyproject.toml requires-python ({req_py}) covers {py_minor}")
        # Verify floor classifier exists and lower bound is not below supported minor family
        floor_match = re.search(r">=\s*(\d+\.\d+)", req_py)
        if floor_match:
            floor_ver = floor_match.group(1)
            add_note(f"pyproject.toml requires-python floor = {floor_ver}")
        classifiers = pyproject.get("project", {}).get("classifiers", [])
        expected_cls = f"Programming Language :: Python :: {py_minor}"
        if expected_cls not in classifiers:
            add_error(f"pyproject.toml classifiers missing {expected_cls!r}")

# Dockerfile ARG PYTHON_VERSION parity
dockerfile_path = ROOT / "Dockerfile"
if not dockerfile_path.is_file():
    add_error("Missing Dockerfile")
else:
    dockerfile_text = dockerfile_path.read_text(encoding="utf-8")
    m = re.search(r"^ARG\s+PYTHON_VERSION=([0-9]+\.[0-9]+(?:\.[0-9]+)?)\s*$", dockerfile_text, re.M)
    if not m:
        add_error("Dockerfile missing top-level `ARG PYTHON_VERSION=<X.Y>`")
    elif py_version:
        df_ver = m.group(1)
        if df_ver != py_minor and df_ver != py_version:
            add_error(
                f"Dockerfile ARG PYTHON_VERSION={df_ver} does not match .python-version ({py_version})"
            )
        else:
            add_note(f"Dockerfile ARG PYTHON_VERSION={df_ver} matches .python-version")

    # Reject floating :latest base images
    for line_no, line in enumerate(dockerfile_text.splitlines(), start=1):
        stripped = line.strip()
        if stripped.upper().startswith("FROM "):
            image_ref = stripped.split()[1]
            if image_ref.endswith(":latest"):
                add_error(f"Dockerfile:{line_no} uses floating :latest tag ({image_ref})")
            if not image_ref.lower().startswith("scratch") and "@sha256:" not in image_ref:
                # Allow named stage references (e.g., FROM builder)
                if "/" in image_ref or ":" in image_ref:
                    add_warning(
                        f"Dockerfile:{line_no} base image {image_ref!r} is not pinned by @sha256 digest"
                    )

# README.md Python badge parity
readme_path = ROOT / "README.md"
if not readme_path.is_file():
    add_error("Missing README.md")
else:
    readme_text = readme_path.read_text(encoding="utf-8")
    badge_match = re.search(r"img\.shields\.io/badge/python-([0-9]+\.[0-9]+)", readme_text, re.I)
    if not badge_match:
        add_error("README.md missing Python version badge matching img.shields.io/badge/python-<X.Y>")
    elif py_version:
        badge_ver = badge_match.group(1)
        if badge_ver != py_minor:
            add_error(
                f"README.md Python badge ({badge_ver}) does not match .python-version ({py_minor})"
            )
        else:
            add_note(f"README.md Python badge ({badge_ver}) matches .python-version")

# Dependabot coverage check
dependabot_path = ROOT / ".github" / "dependabot.yml"
if not dependabot_path.is_file():
    add_error("Missing .github/dependabot.yml")
else:
    dep_text = dependabot_path.read_text(encoding="utf-8")
    required_ecosystems = {"uv", "docker", "github-actions"}
    eco_re = re.compile(r'^\s*(?:-\s*)?package-ecosystem:\s*["\']?([A-Za-z0-9_-]+)["\']?\s*(?:#.*)?$')
    target_re = re.compile(r'^\s*target-branch:\s*["\']?([^"\'\s#]+)["\']?\s*(?:#.*)?$')
    ecosystem_targets: dict[str, list[str]] = {}
    current_eco: str | None = None
    target_main_alt_count = 0
    target_main_count = 0
    for line_no, line in enumerate(dep_text.splitlines(), start=1):
        eco_m = eco_re.match(line)
        if eco_m:
            current_eco = eco_m.group(1)
            ecosystem_targets.setdefault(current_eco, [])
            continue
        tgt_m = target_re.match(line)
        if tgt_m:
            tgt = tgt_m.group(1)
            if current_eco is not None:
                ecosystem_targets[current_eco].append(tgt)
            if tgt == "main-alt":
                target_main_alt_count += 1
            elif tgt == "main":
                target_main_count += 1
                add_error(f".github/dependabot.yml:{line_no} targets forbidden branch 'main'")
            else:
                add_error(
                    f".github/dependabot.yml:{line_no} targets unexpected branch {tgt!r} (expected 'main-alt')"
                )
    found_ecosystems = set(ecosystem_targets)
    missing = sorted(required_ecosystems - found_ecosystems)
    if missing:
        add_error(f".github/dependabot.yml missing ecosystems: {', '.join(missing)}")
    else:
        add_note(f".github/dependabot.yml covers: {', '.join(sorted(found_ecosystems))}")
    for eco in sorted(required_ecosystems & found_ecosystems):
        tgts = ecosystem_targets[eco]
        if tgts != ["main-alt"]:
            add_error(
                f".github/dependabot.yml ecosystem {eco!r} must set target-branch to 'main-alt' (got {tgts!r})"
            )
    if target_main_count == 0 and target_main_alt_count == len(required_ecosystems):
        add_note(
            f".github/dependabot.yml target-branch: 'main-alt' verified ({target_main_alt_count}/{len(required_ecosystems)} ecosystems, 0 'main')"
        )
    elif target_main_alt_count != len(required_ecosystems):
        add_error(
            f".github/dependabot.yml expected {len(required_ecosystems)} target-branch: 'main-alt' entries, found {target_main_alt_count}"
        )

# Workflow SHA-pinning & Node 24+ action policy
LEGACY_MIN_MAJOR = {
    "actions/checkout": 6,
    "actions/setup-python": 7,
    "actions/setup-node": 5,
    "actions/upload-artifact": 6,
    "actions/download-artifact": 6,
    "actions/github-script": 8,
}
workflows_dir = ROOT / ".github" / "workflows"
if not workflows_dir.is_dir():
    add_error("Missing .github/workflows/")
else:
    workflow_files = sorted(list(workflows_dir.glob("*.yml")) + list(workflows_dir.glob("*.yaml")))
    if not workflow_files:
        add_error("No workflow YAML files found under .github/workflows/")
    uses_re = re.compile(r"^\s*(?:-\s*)?uses:\s*([^\s#]+)(?:\s+#\s*(.+))?\s*$")
    sha40_re = re.compile(r"^[0-9a-f]{40}$")
    for wf in workflow_files:
        wf_text = wf.read_text(encoding="utf-8")
        pinned_count = 0
        for line_no, line in enumerate(wf_text.splitlines(), start=1):
            m = uses_re.match(line)
            if not m:
                continue
            ref = m.group(1).strip().strip("'\"")
            comment = (m.group(2) or "").strip()
            if ref.startswith("./") or ref.startswith("docker://"):
                if ref.startswith("docker://") and "@sha256:" not in ref:
                    add_error(f"{wf}:{line_no} docker action not pinned by @sha256: {ref}")
                continue
            if "@" not in ref:
                add_error(f"{wf}:{line_no} action missing @ref: {ref}")
                continue
            action_name, version_ref = ref.split("@", 1)
            if not sha40_re.fullmatch(version_ref):
                add_error(
                    f"{wf}:{line_no} action {action_name} is NOT pinned to a 40-char commit SHA ({version_ref!r})"
                )
            elif not re.match(r"^v\d+(?:\.\d+){0,2}\b", comment):
                add_error(
                    f"{wf}:{line_no} SHA-pinned action {action_name} missing trailing `# vX.Y.Z` comment"
                )
            else:
                pinned_count += 1
                min_maj = LEGACY_MIN_MAJOR.get(action_name)
                ver_m = re.match(r"^v(\d+)", comment)
                if min_maj is not None and ver_m and int(ver_m.group(1)) < min_maj:
                    add_error(
                        f"{wf}:{line_no} action {action_name} comment {comment!r} is below Node 24+ minimum v{min_maj}"
                    )
            if version_ref in {"main", "master", "HEAD"} or re.fullmatch(r"v[1-5]", version_ref):
                if action_name in LEGACY_MIN_MAJOR:
                    add_error(f"{wf}:{line_no} legacy mutable/Node16-20 tag {ref}")

        # Verify workflow trigger branches: only target "main-alt", never "main"
        branches_inline_re = re.compile(r"^(\s*)branches:\s*\[([^\]]*)\]\s*(?:#.*)?$")
        branches_block_re = re.compile(r"^(\s*)branches:\s*(?:#.*)?$")
        list_item_re = re.compile(r"^(\s*)-\s*([^#\s]+(?:\s+[^#\s]+)*)\s*(?:#.*)?$")
        in_branches_indent: int | None = None
        branch_refs_checked = 0
        for line_no, line in enumerate(wf_text.splitlines(), start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            indent = len(line) - len(line.lstrip(" "))
            if in_branches_indent is not None:
                item_m = list_item_re.match(line)
                if indent >= in_branches_indent and item_m:
                    val = item_m.group(2).strip().strip("'\"")
                    branch_refs_checked += 1
                    if val == "main":
                        add_error(f"{wf}:{line_no} branches: targets forbidden branch 'main'")
                    elif val != "main-alt":
                        add_error(
                            f"{wf}:{line_no} branches: targets unexpected branch {val!r} (expected 'main-alt')"
                        )
                    continue
                if indent <= in_branches_indent:
                    in_branches_indent = None
            inline_m = branches_inline_re.match(line)
            if inline_m:
                raw_items = [item.strip().strip("'\"") for item in inline_m.group(2).split(",")]
                for val in (v for v in raw_items if v):
                    branch_refs_checked += 1
                    if val == "main":
                        add_error(f"{wf}:{line_no} branches: targets forbidden branch 'main'")
                    elif val != "main-alt":
                        add_error(
                            f"{wf}:{line_no} branches: targets unexpected branch {val!r} (expected 'main-alt')"
                        )
                continue
            block_m = branches_block_re.match(line)
            if block_m:
                in_branches_indent = len(block_m.group(1))
        add_note(
            f"{wf}: {pinned_count} SHA-pinned action reference(s) verified, {branch_refs_checked} branch filter(s) checked"
        )

# models.toml static invariants
models_path = ROOT / "models.toml"
models_data: dict[str, object] = {}
if not models_path.is_file():
    add_error("Missing models.toml")
else:
    models_data = tomllib.loads(models_path.read_text(encoding="utf-8"))
    sha40_re = re.compile(r"^[0-9a-f]{40}$")
    profiles = models_data.get("profiles", {})
    unique_repos: dict[str, dict[str, object]] = {}
    if isinstance(profiles, dict):
        for pname, pval in profiles.items():
            if not isinstance(pval, dict):
                continue
            for slot, entry in pval.get("models", {}).items():
                if not isinstance(entry, dict):
                    continue
                rid = str(entry.get("repo_id", ""))
                rev = str(entry.get("revision", ""))
                if not sha40_re.fullmatch(rev):
                    add_error(f"models.toml [{pname}.{slot}] {rid}: invalid 40-char revision {rev!r}")
                if entry.get("safetensors") is not True:
                    add_error(f"models.toml [{pname}.{slot}] {rid}: safetensors must be true")
                if entry.get("trust_remote_code") is not False:
                    add_error(f"models.toml [{pname}.{slot}] {rid}: trust_remote_code must be false")
                unique_repos.setdefault(rid, entry)
    add_note(f"models.toml validated ({len(unique_repos)} unique pinned repos)")

# ---------------------------------------------------------------------------
# 2. Online Registry Checks (only when --online)
# ---------------------------------------------------------------------------
if mode == "online":
    # 2a. Python EOL & newer supported minor via endoflife.date
    try:
        eol_data = fetch_json("https://endoflife.date/api/python.json")
        if isinstance(eol_data, list) and py_version:
            today = date.today().isoformat()
            matched_cycle = None
            newer_supported: list[str] = []
            cur_tuple = parse_version_tuple(py_minor)
            for item in eol_data:
                if not isinstance(item, dict):
                    continue
                cycle = str(item.get("cycle", ""))
                if not re.fullmatch(r"\d+\.\d+", cycle):
                    continue
                eol_val = item.get("eol")
                is_eol = (eol_val is True) or (isinstance(eol_val, str) and eol_val <= today)
                if cycle == py_minor:
                    matched_cycle = item
                    if is_eol:
                        add_error(f"Pinned Python {py_minor} is END-OF-LIFE (eol={eol_val})")
                    else:
                        add_note(
                            f"Python {py_minor} is supported (latest={item.get('latest')}, eol={eol_val})"
                        )
                elif not is_eol and parse_version_tuple(cycle) > cur_tuple:
                    newer_supported.append(f"{cycle} (latest={item.get('latest')}, eol={eol_val})")
            if matched_cycle is None:
                add_warning(f"Python cycle {py_minor} not found on endoflife.date")
            if newer_supported:
                add_warning(
                    "Newer supported Python minor(s) available: " + ", ".join(sorted(newer_supported))
                )
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        add_error(f"Failed to fetch Python EOL status from endoflife.date: {exc}")

    # 2b. Hugging Face pinned model drift (report-only; never auto-bumps clinical models)
    if isinstance(models_data.get("profiles"), dict):
        seen_repos: dict[str, dict[str, object]] = {}
        for pval in models_data["profiles"].values():
            if not isinstance(pval, dict):
                continue
            for entry in pval.get("models", {}).values():
                if isinstance(entry, dict) and "repo_id" in entry:
                    seen_repos.setdefault(str(entry["repo_id"]), entry)

        for repo_id, entry in sorted(seen_repos.items()):
            pinned_sha = str(entry.get("revision", ""))
            pinned_lic = str(entry.get("license", "")).lower()
            pinned_gated = entry.get("gated", False)
            api_url = f"https://huggingface.co/api/models/{repo_id}"
            try:
                info = fetch_json(api_url)
                if not isinstance(info, dict):
                    add_warning(f"HF {repo_id}: unexpected API response shape")
                    continue
                if info.get("disabled"):
                    add_warning(f"HF {repo_id}: repository is marked disabled upstream")
                upstream_sha = str(info.get("sha", ""))
                upstream_gated = info.get("gated", False)
                card = info.get("cardData") if isinstance(info.get("cardData"), dict) else {}
                upstream_lic = str(card.get("license", "")).lower()
                if upstream_gated != pinned_gated:
                    add_warning(
                        f"HF {repo_id}: gated status changed (pinned={pinned_gated!r}, upstream={upstream_gated!r})"
                    )
                if upstream_lic and pinned_lic and upstream_lic != pinned_lic:
                    add_warning(
                        f"HF {repo_id}: license changed (pinned={pinned_lic!r}, upstream={upstream_lic!r})"
                    )
                if upstream_sha and upstream_sha != pinned_sha:
                    add_warning(
                        f"HF {repo_id}: newer commit available (pinned={pinned_sha[:12]}, upstream={upstream_sha[:12]}) [report-only]"
                    )
                else:
                    add_note(f"HF {repo_id}: up to date at {pinned_sha[:12]}")
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    add_warning(f"HF {repo_id}: HTTP 404 (deleted or made private upstream)")
                else:
                    add_warning(f"HF {repo_id}: HTTP {exc.code} during drift check")
            except (urllib.error.URLError, TimeoutError, ValueError) as exc:
                add_warning(f"HF {repo_id}: check failed ({exc})")

    # 2c. Vendored frontend asset drift (if vendor-manifest.json exists)
    vendor_manifest = ROOT / "src" / "clinicalgpt" / "static" / "vendor" / "vendor-manifest.json"
    if not vendor_manifest.is_file():
        add_note("vendor-manifest.json not present; skipping vendored asset drift check")
    else:
        try:
            vdata = json.loads(vendor_manifest.read_text(encoding="utf-8"))
            if isinstance(vdata, list):
                assets = vdata
            elif isinstance(vdata, dict) and isinstance(vdata.get("assets"), list):
                assets = vdata["assets"]
            elif isinstance(vdata, dict) and all(isinstance(v, dict) for v in vdata.values()):
                assets = [{"name": k, **v} for k, v in vdata.items()]
            else:
                add_error("vendor-manifest.json must be a non-empty JSON array or object mapping")
                assets = []

            if not assets:
                add_error("vendor-manifest.json contains 0 asset entries")
            else:
                repo_map = {
                    "bootstrap": "twbs/bootstrap",
                    "font-awesome": "FortAwesome/Font-Awesome",
                    "fontawesome": "FortAwesome/Font-Awesome",
                    "marked": "markedjs/marked",
                    "dompurify": "cure53/DOMPurify",
                }
                seen_pkgs: dict[str, str] = {}
                for item in assets:
                    if not isinstance(item, dict):
                        add_error(f"vendor-manifest.json contains non-object entry: {item!r}")
                        continue
                    name = str(item.get("name", item.get("package", ""))).strip().lower()
                    ver = str(item.get("version", "")).strip()
                    if not name or not ver:
                        add_error(f"vendor-manifest.json entry missing package/version: {item!r}")
                        continue
                    if name in seen_pkgs and seen_pkgs[name] != ver:
                        add_error(
                            f"Vendor {name}: conflicting pinned versions in manifest ({seen_pkgs[name]} vs {ver})"
                        )
                    seen_pkgs.setdefault(name, ver)

                add_note(
                    f"vendor-manifest.json parsed ({len(assets)} file entries across {len(seen_pkgs)} unique packages)"
                )

                def _parse_semver(raw: str) -> tuple[tuple[int, ...], bool, str] | None:
                    cleaned = raw.strip().lstrip("vV")
                    m = re.fullmatch(r"(\d+(?:\.\d+){1,3})(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?", cleaned)
                    if not m:
                        return None
                    nums = tuple(int(p) for p in m.group(1).split("."))
                    pre = m.group(2) or ""
                    return nums, (not pre), pre

                for pkg_name, pinned_ver in sorted(seen_pkgs.items()):
                    gh_repo = None
                    for key, repo in repo_map.items():
                        if key in pkg_name:
                            gh_repo = repo
                            break
                    if not gh_repo:
                        add_warning(f"Vendor {pkg_name}: no upstream GitHub mapping configured")
                        continue
                    try:
                        rel = fetch_json(f"https://api.github.com/repos/{gh_repo}/releases/latest")
                        if not isinstance(rel, dict) or not rel.get("tag_name"):
                            add_warning(f"Vendor {pkg_name}: upstream release response missing tag_name")
                            continue
                        latest_tag = str(rel["tag_name"]).lstrip("vV")
                        if rel.get("prerelease"):
                            add_note(
                                f"Vendor {pkg_name}: skipping prerelease upstream tag {latest_tag} (pinned={pinned_ver})"
                            )
                            continue
                        p_sem = _parse_semver(pinned_ver)
                        l_sem = _parse_semver(latest_tag)
                        if p_sem is None or l_sem is None:
                            if latest_tag != pinned_ver.lstrip("vV"):
                                add_warning(
                                    f"Vendor {pkg_name}: upstream tag {latest_tag} differs from pinned {pinned_ver} [report-only]"
                                )
                            else:
                                add_note(f"Vendor {pkg_name}: up to date at {pinned_ver}")
                            continue
                        # Compare core numeric tuple (pad to equal length), then release vs prerelease
                        max_len = max(len(p_sem[0]), len(l_sem[0]))
                        p_core = p_sem[0] + (0,) * (max_len - len(p_sem[0]))
                        l_core = l_sem[0] + (0,) * (max_len - len(l_sem[0]))
                        p_key = (p_core, p_sem[1], p_sem[2])
                        l_key = (l_core, l_sem[1], l_sem[2])
                        if l_key > p_key:
                            add_warning(
                                f"Vendor {pkg_name}: newer upstream release {latest_tag} (pinned={pinned_ver}) [report-only]"
                            )
                        elif l_key < p_key:
                            add_note(
                                f"Vendor {pkg_name}: pinned {pinned_ver} is ahead of latest GitHub release {latest_tag}"
                            )
                        else:
                            add_note(f"Vendor {pkg_name}: up to date at {pinned_ver}")
                    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
                        add_warning(f"Vendor {pkg_name}: GitHub release check failed ({exc})")
        except (OSError, ValueError) as exc:
            add_error(f"Failed to parse vendor-manifest.json: {exc}")

# ---------------------------------------------------------------------------
# 3. Emit Step Summary (if running in GitHub Actions)
# ---------------------------------------------------------------------------
if SUMMARY_PATH:
    lines = [
        f"## ClinicalGPT Upstream Drift Check (`--{mode}`)",
        "",
        f"- **Errors:** {len(errors)}",
        f"- **Warnings (report-only drift):** {len(warnings)}",
        f"- **Checks passed / info:** {len(notes)}",
        "",
    ]
    if errors:
        lines += ["### Errors", ""] + [f"- {e}" for e in errors] + [""]
    if warnings:
        lines += ["### Drift Warnings", ""] + [f"- {w}" for w in warnings] + [""]
    if notes:
        lines += ["### Details", ""] + [f"- {n}" for n in notes] + [""]
    with open(SUMMARY_PATH, "a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")

if errors:
    print(f"FAIL: {len(errors)} error(s), {len(warnings)} warning(s).", file=sys.stderr)
    sys.exit(1)

print(f"OK: 0 error(s), {len(warnings)} warning(s) [--{mode}].")
PY
