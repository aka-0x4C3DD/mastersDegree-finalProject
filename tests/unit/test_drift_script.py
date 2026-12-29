# SPDX-License-Identifier: Apache-2.0
"""Regression tests for scripts/check-upstream-drift.sh vendor-manifest parsing & semver drift."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "check-upstream-drift.sh"


def _make_mock_vendor_snippet() -> str:
    """Extract section 2c logic cleanly by invoking check-upstream-drift.sh via a tiny shim."""
    # Extract Python block from scripts/check-upstream-drift.sh and run it in a temp dir
    # against a local loopback HTTP server.
    text = SCRIPT_PATH.read_text(encoding="utf-8")
    marker_start = "python3 - \"$MODE\" <<'PY'\n"
    marker_end = "\nPY"
    start = text.index(marker_start) + len(marker_start)
    end = text.rindex(marker_end)
    return text[start:end]


def _write_drift_repo_fixture(tmp_path: Path, manifest_raw: str | None) -> None:
    """Create a minimal synthetic ClinicalGPT layout for drift-script tests."""
    (tmp_path / ".python-version").write_text("3.13\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nrequires-python = ">=3.12,<3.14"\n'
        'classifiers = ["Programming Language :: Python :: 3.13"]\n',
        encoding="utf-8",
    )
    (tmp_path / "Dockerfile").write_text(
        "ARG PYTHON_VERSION=3.13\n"
        "FROM python:3.13-slim-trixie@sha256:" + "0" * 64 + " AS runtime\n",
        encoding="utf-8",
    )
    (tmp_path / "README.md").write_text(
        "[![Python](https://img.shields.io/badge/python-3.13-blue.svg)](.python-version)\n",
        encoding="utf-8",
    )
    gh_wf = tmp_path / ".github" / "workflows"
    gh_wf.mkdir(parents=True)
    (tmp_path / ".github" / "dependabot.yml").write_text(
        "updates:\n"
        '  - package-ecosystem: "uv"\n'
        '    target-branch: "main-alt"\n'
        '  - package-ecosystem: "docker"\n'
        '    target-branch: "main-alt"\n'
        '  - package-ecosystem: "github-actions"\n'
        '    target-branch: "main-alt"\n',
        encoding="utf-8",
    )
    (gh_wf / "ci.yml").write_text(
        f"steps:\n  - uses: actions/checkout@{'a' * 40} # v7.0.1\n",
        encoding="utf-8",
    )
    (tmp_path / "models.toml").write_text("[profiles]\n", encoding="utf-8")
    if manifest_raw is not None:
        vdir = tmp_path / "src" / "clinicalgpt" / "static" / "vendor"
        vdir.mkdir(parents=True)
        (vdir / "vendor-manifest.json").write_text(manifest_raw, encoding="utf-8")


def _start_drift_server(
    responses: dict[str, tuple[int, Any]],
) -> tuple[HTTPServer, threading.Thread, int]:
    """Start a local loopback HTTP server returning canned JSON responses."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            status, payload = responses.get(self.path, (404, {"error": "not found"}))
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, port


def _run_drift_python(
    tmp_path: Path,
    *,
    manifest_raw: str | None,
    responses: dict[str, tuple[int, Any]],
) -> subprocess.CompletedProcess[str]:
    script_body = _make_mock_vendor_snippet()
    _write_drift_repo_fixture(tmp_path, manifest_raw)
    server, thread, port = _start_drift_server(responses)
    try:
        # Redirect script's external URLs strictly to the local loopback test server.
        patched_body = (
            script_body.replace(
                "https://endoflife.date",
                f"http://127.0.0.1:{port}",
            )
            .replace(
                "https://huggingface.co",
                f"http://127.0.0.1:{port}",
            )
            .replace(
                "https://api.github.com",
                f"http://127.0.0.1:{port}",
            )
        )
        env = dict(os.environ)
        env.pop("GITHUB_STEP_SUMMARY", None)
        probe_script = tmp_path / "_drift_probe.py"
        probe_script.write_text(patched_body, encoding="utf-8")
        try:
            return subprocess.run(  # noqa: S603
                ["/usr/bin/env", sys.executable, str(probe_script), "online"],
                cwd=tmp_path,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
        finally:
            probe_script.unlink(missing_ok=True)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_real_vendor_manifest_array_parses_all_files_and_4_packages(tmp_path: Path) -> None:
    real_manifest = (
        REPO_ROOT / "src" / "clinicalgpt" / "static" / "vendor" / "vendor-manifest.json"
    ).read_text(encoding="utf-8")
    expected_entries = len(json.loads(real_manifest))
    responses: dict[str, tuple[int, Any]] = {
        "/api/python.json": (
            200,
            [{"cycle": "3.13", "latest": "3.13.18", "eol": "2029-10-31"}],
        ),
        "/repos/twbs/bootstrap/releases/latest": (200, {"tag_name": "v5.3.9"}),
        "/repos/FortAwesome/Font-Awesome/releases/latest": (200, {"tag_name": "v7.4.0"}),
        "/repos/markedjs/marked/releases/latest": (200, {"tag_name": "v18.4.1"}),
        "/repos/cure53/DOMPurify/releases/latest": (
            200,
            {"tag_name": "v4.0.0-rc.1", "prerelease": True},
        ),
    }
    res = _run_drift_python(tmp_path, manifest_raw=real_manifest, responses=responses)
    assert res.returncode == 0, res.stderr
    # Dynamically match repo manifest count (FA 7.3.1 = 9 entries).
    assert expected_entries >= 4
    assert f"parsed ({expected_entries} file entries across 4 unique packages)" in res.stdout
    assert "Vendor bootstrap: up to date at 5.3.9" in res.stdout
    assert (
        "Vendor @fortawesome/fontawesome-free: newer upstream release 7.4.0 (pinned=7.3.1)"
        in res.stdout
    )
    assert "Vendor marked: pinned 18.4.2 is ahead of latest GitHub release 18.4.1" in res.stdout
    assert "Vendor dompurify: skipping prerelease upstream tag 4.0.0-rc.1" in res.stdout


def test_vendor_manifest_rejects_empty_array(tmp_path: Path) -> None:
    responses = {
        "/api/python.json": (200, [{"cycle": "3.13", "latest": "3.13.18", "eol": "2029-10-31"}])
    }
    res = _run_drift_python(tmp_path, manifest_raw="[]", responses=responses)
    assert res.returncode == 1
    assert "0 asset entries" in res.stderr


def test_vendor_manifest_rejects_malformed_json(tmp_path: Path) -> None:
    responses = {
        "/api/python.json": (200, [{"cycle": "3.13", "latest": "3.13.18", "eol": "2029-10-31"}])
    }
    res = _run_drift_python(tmp_path, manifest_raw="{not-json", responses=responses)
    assert res.returncode == 1
    assert "Failed to parse vendor-manifest.json" in res.stderr


def test_vendor_manifest_handles_unavailable_upstream_as_warning(tmp_path: Path) -> None:
    manifest = json.dumps(
        [{"package": "bootstrap", "version": "5.3.9", "path": "vendor/bootstrap.css"}]
    )
    responses = {
        "/api/python.json": (200, [{"cycle": "3.13", "latest": "3.13.18", "eol": "2029-10-31"}]),
        "/repos/twbs/bootstrap/releases/latest": (503, {"message": "unavailable"}),
    }
    res = _run_drift_python(tmp_path, manifest_raw=manifest, responses=responses)
    assert res.returncode == 0
    assert "Vendor bootstrap: GitHub release check failed" in res.stdout
