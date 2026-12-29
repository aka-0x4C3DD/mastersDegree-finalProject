# SPDX-License-Identifier: Apache-2.0
"""Black-box and static invariant tests for scripts/build_pages.py and showcase/Space bundles."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BUILD_PAGES_SCRIPT = REPO_ROOT / "scripts" / "build_pages.py"
STAGE_SPACE_SCRIPT = REPO_ROOT / "scripts" / "stage_hf_space.py"
SHOWCASE_DIR = REPO_ROOT / "showcase"
VENDOR_DIR = REPO_ROOT / "src" / "clinicalgpt" / "static" / "vendor"
SCREENSHOT_PATH = REPO_ROOT / "docs" / "clinicalgpt.png"


def _load_script_module(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_build_pages() -> ModuleType:
    return _load_script_module("build_pages", BUILD_PAGES_SCRIPT)


def _load_stage_hf_space() -> ModuleType:
    return _load_script_module("stage_hf_space", STAGE_SPACE_SCRIPT)


def _copy_valid_showcase(dest: Path) -> Path:
    shutil.copytree(SHOWCASE_DIR, dest)
    return dest


def test_verify_only_succeeds_on_repo_showcase_and_full_build_assembles_bundle(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = _load_build_pages()
    assert mod.main(["--verify-only"]) == 0
    assert "build_pages: OK (showcase source verified)" in capsys.readouterr().out

    out_dir = tmp_path / "pages_out"
    stale_file = out_dir / "stale.txt"
    out_dir.mkdir()
    stale_file.write_text("stale", encoding="utf-8")

    assert mod.main(["--out-dir", str(out_dir)]) == 0
    build_stdout = capsys.readouterr().out
    assert "files assembled and verified" in build_stdout
    assert not stale_file.exists()

    assembled_files = [p for p in out_dir.rglob("*") if p.is_file()]
    assert len(assembled_files) >= 14
    assert (out_dir / "index.html").is_file()
    assert (out_dir / "css" / "showcase.css").is_file()
    assert (out_dir / "js" / "showcase.js").is_file()
    assert (out_dir / "js" / "inspector.js").is_file()
    assert (out_dir / "js" / "markdown-safety.js").is_file()
    assert (out_dir / "data" / "cases.json").is_file()
    assert (out_dir / "assets" / "clinicalgpt.png").is_file()
    assert (out_dir / "vendor" / "bootstrap" / "css" / "bootstrap.min.css").is_file()
    assert (out_dir / "vendor" / "marked" / "marked.min.js").is_file()
    assert (out_dir / "vendor" / "dompurify" / "purify.min.js").is_file()
    assert not (out_dir / "vendor" / "vendor-manifest.json").exists()

    # --verify-only with existing --out-dir verifies both source and output
    assert mod.main(["--verify-only", "--out-dir", str(out_dir)]) == 0


def test_repo_cases_json_matches_showcase_schema_and_synthetic_cases() -> None:
    mod = _load_build_pages()
    errors: list[str] = []
    cases_path = SHOWCASE_DIR / "data" / "cases.json"
    mod.validate_cases_schema(cases_path, errors)
    assert errors == []

    payload = json.loads(cases_path.read_text(encoding="utf-8"))
    assert payload["schema_version"] == 1
    assert len(payload["clinical_cases"]) >= 4
    assert len(payload["document_demos"]) >= 3
    assert len(payload["architecture_highlights"]) >= 1


@pytest.mark.parametrize(
    ("mutator", "expected_error"),
    [
        (
            lambda root: (root / "index.html").write_text(
                '<script src="https://cdn.example.org/app.js"></script>', encoding="utf-8"
            ),
            "External or data <script>",
        ),
        (
            lambda root: (root / "index.html").write_text(
                '<link rel="stylesheet" href="//cdn.example.org/s.css">', encoding="utf-8"
            ),
            "External or data <link>",
        ),
        (
            lambda root: (root / "index.html").write_text(
                "<style>body { color: red; }</style>", encoding="utf-8"
            ),
            "Inline <style> tag",
        ),
        (
            lambda root: (root / "index.html").write_text(
                '<div style="color:red">hi</div>', encoding="utf-8"
            ),
            "Inline style= attribute",
        ),
        (
            lambda root: (root / "index.html").write_text(
                '<button type="button" onclick="alert(1)">go</button>', encoding="utf-8"
            ),
            "Inline on*= event handler",
        ),
        (
            lambda root: (root / "index.html").write_text(
                "<script>console.log(1);</script>", encoding="utf-8"
            ),
            "Inline <script> tag without src=",
        ),
        (
            lambda root: (root / "index.html").write_text(
                '<script src="./js/showcase.js">alert(1)</script>', encoding="utf-8"
            ),
            "Non-empty inline <script> body",
        ),
        (
            lambda root: (root / "index.html").write_text(
                '<script src="./js/showcase.js">', encoding="utf-8"
            ),
            "Unclosed <script> tag",
        ),
        (
            lambda root: (root / "index.html").write_text(
                '<a href="javascript:alert(1)">bad</a>', encoding="utf-8"
            ),
            "Unsafe anchor href",
        ),
        (
            lambda root: (root / "index.html").write_text(
                '<img src="./assets/nonexistent.png" alt="x">', encoding="utf-8"
            ),
            "Broken local asset reference",
        ),
        (
            lambda root: (root / "index.html").write_text(
                "<div>localStorage</div>", encoding="utf-8"
            ),
            "Forbidden browser storage reference",
        ),
        (
            lambda root: (root / "css" / "showcase.css").write_text(
                "body { background: url('https://evil.example/bg.png'); }", encoding="utf-8"
            ),
            "External URL reference(s) found in css/showcase.css",
        ),
        (
            lambda root: (root / "js" / "showcase.js").write_text(
                "window.localStorage.setItem('k', 'v');", encoding="utf-8"
            ),
            "Forbidden browser storage reference(s) in js/showcase.js",
        ),
        (
            lambda root: (root / "js" / "showcase.js").write_text(
                "const f = new Function('return 1');", encoding="utf-8"
            ),
            "Dangerous JS sink(s) found in js/showcase.js",
        ),
        (
            lambda root: (root / "js" / "showcase.js").write_text(
                "document.body.setAttribute('style', 'color:red');", encoding="utf-8"
            ),
            "setAttribute('style', ...) call found in js/showcase.js",
        ),
        (
            lambda root: (root / "js" / "showcase.js").write_text(
                "import('https://evil.example/mod.js');", encoding="utf-8"
            ),
            "Dynamic import() call is disallowed",
        ),
        (
            lambda root: (root / "js" / "showcase.js").write_text(
                "import x from '../outside.js';", encoding="utf-8"
            ),
            "ES module import must be local",
        ),
        (
            lambda root: (root / "js" / "showcase.js").write_text(
                "import './missing_mod.js';", encoding="utf-8"
            ),
            "Missing ES module import target",
        ),
    ],
)
def test_verify_showcase_tree_rejects_csp_storage_sink_and_asset_violations(
    tmp_path: Path,
    mutator: object,
    expected_error: str,
) -> None:
    mod = _load_build_pages()
    showcase_copy = _copy_valid_showcase(tmp_path / "showcase")
    assert callable(mutator)
    mutator(showcase_copy)
    errors = mod.verify_showcase_tree(
        showcase_copy, vendor_dir=VENDOR_DIR, screenshot_path=SCREENSHOT_PATH
    )
    assert any(expected_error in err for err in errors), errors


@pytest.mark.parametrize(
    ("cases_payload", "expected_error"),
    [
        ("{bad json", "Invalid JSON"),
        ("[]", "top-level value must be an object"),
        (json.dumps({"schema_version": 2, "generated_at": "2026-12-27"}), "schema_version"),
        (json.dumps({"schema_version": True, "generated_at": "2026-12-27"}), "schema_version"),
        (json.dumps({"schema_version": 1, "generated_at": " "}), "generated_at"),
        (
            json.dumps(
                {
                    "schema_version": 1,
                    "generated_at": "2026-12-27",
                    "clinical_cases": [],
                    "document_demos": [],
                    "architecture_highlights": [],
                }
            ),
            "clinical_cases",
        ),
        (
            json.dumps(
                {
                    "schema_version": 1,
                    "generated_at": "2026-12-27",
                    "clinical_cases": [{"id": "c1"}],
                    "document_demos": [
                        {
                            "id": "d1",
                            "file_name": "a.txt",
                            "mime_type": "text/plain",
                            "size_bytes": 1,
                            "raw_preview": "x",
                            "analysis": "not-a-dict",
                        }
                    ],
                    "architecture_highlights": ["bad"],
                }
            ),
            "missing keys",
        ),
    ],
)
def test_validate_cases_schema_rejects_invalid_datasets(
    tmp_path: Path, cases_payload: str, expected_error: str
) -> None:
    mod = _load_build_pages()
    bad_cases = tmp_path / "cases.json"
    bad_cases.write_text(cases_payload, encoding="utf-8")
    errors: list[str] = []
    mod.validate_cases_schema(bad_cases, errors)
    assert any(expected_error in err for err in errors), errors


def test_build_pages_error_paths_and_cli_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = _load_build_pages()

    missing_errors = mod.verify_showcase_tree(tmp_path / "missing")
    assert any("Missing showcase directory" in err for err in missing_errors)

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    empty_errors = mod.verify_showcase_tree(empty_dir)
    assert any("Missing required HTML entrypoint" in err for err in empty_errors)
    assert any("No CSS files found" in err for err in empty_errors)
    assert any("No JS files found" in err for err in empty_errors)
    assert any("Missing showcase data file" in err for err in empty_errors)

    with pytest.raises(ValueError, match="Refusing unsafe output directory"):
        mod.build_pages(out_dir=REPO_ROOT)

    minimal_showcase = _copy_valid_showcase(tmp_path / "minimal_showcase")
    (minimal_showcase / "index.html").write_text(
        '<!doctype html><html lang="en"><body>'
        '<link rel="stylesheet" href="./css/showcase.css">'
        '<script type="module" src="./js/showcase.js"></script>'
        "</body></html>",
        encoding="utf-8",
    )

    with pytest.raises(RuntimeError, match="Missing vendor directory"):
        mod.build_pages(
            showcase_dir=minimal_showcase,
            vendor_dir=tmp_path / "no_vendor",
            out_dir=tmp_path / "out",
        )

    with pytest.raises(RuntimeError, match="Missing showcase screenshot"):
        mod.build_pages(
            showcase_dir=minimal_showcase,
            screenshot_path=tmp_path / "missing.png",
            out_dir=tmp_path / "out",
        )

    broken_showcase = _copy_valid_showcase(tmp_path / "broken_showcase")
    (broken_showcase / "index.html").write_text("<style>a{}</style>", encoding="utf-8")
    monkeypatch.setattr(mod, "DEFAULT_SHOWCASE_DIR", broken_showcase)
    assert mod.main(["--verify-only"]) == 1
    assert "build_pages: ERROR:" in capsys.readouterr().err

    assert mod.main(["--out-dir", str(REPO_ROOT)]) == 1
    assert "build_pages: ERROR:" in capsys.readouterr().err


def test_hf_space_bundle_and_showcase_workflows_preserve_invariants(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    space_readme = (REPO_ROOT / "deploy" / "hf-space" / "README.md").read_text(encoding="utf-8")
    assert space_readme.startswith("---\n")
    frontmatter = space_readme.split("---\n", 2)[1]
    for expected_line in (
        "sdk: docker",
        "app_port: 8000",
        "pinned: false",
        "license: apache-2.0",
        "short_description:",
    ):
        assert expected_line in frontmatter

    # Root Dockerfile is the canonical SSOT (no duplicate deploy/hf-space/Dockerfile in git)
    assert not (REPO_ROOT / "deploy" / "hf-space" / "Dockerfile").exists()

    stager = _load_stage_hf_space()
    staged_dir = tmp_path / "hf_space_bundle"
    assert stager.main(["--out-dir", str(staged_dir)]) == 0
    assert "stage_hf_space: OK" in capsys.readouterr().out

    root_dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    space_dockerfile = (staged_dir / "Dockerfile").read_text(encoding="utf-8")
    digest_re = re.compile(r"@sha256:[0-9a-f]{64}")
    root_digests = digest_re.findall(root_dockerfile)
    space_digests = digest_re.findall(space_dockerfile)
    assert len(space_digests) == 3
    assert space_digests == root_digests

    for required_line in (
        "USER 65532:65532",
        "CLINICALGPT_AUTH_MODE=oidc",
        "CLINICALGPT_SHOWCASE_MODE=true",
        "CLINICALGPT_SHOWCASE_ALLOW_UPLOADS=false",
        "CLINICALGPT_PERSISTENCE_ENABLED=false",
        "CLINICALGPT_SEARCH_WEB_DEFAULT=false",
        "CLINICALGPT_TRUST_PROXY_HEADERS=true",
        "CLINICALGPT_LANCEDB_PATH=/tmp/lancedb_data",
        "--proxy-headers",
        "--forwarded-allow-ips",
    ):
        assert required_line in space_dockerfile

    assert (staged_dir / "README.md").is_file()
    assert (staged_dir / "src" / "clinicalgpt" / "main.py").is_file()

    sha_uses_re = re.compile(r"uses:\s+[A-Za-z0-9._-]+/[A-Za-z0-9._-]+@[0-9a-f]{40}\s+#\s+v\d+")
    for workflow_name in ("pages.yml", "deploy-hf-space.yml"):
        wf_text = (REPO_ROOT / ".github" / "workflows" / workflow_name).read_text(encoding="utf-8")
        assert 'branches: ["main-alt"]' in wf_text
        assert "persist-credentials: false" in wf_text
        assert sha_uses_re.search(wf_text)
        # Never evaluate secrets.* directly inside if: expressions
        for line in wf_text.splitlines():
            if line.lstrip().startswith("if:"):
                assert "secrets." not in line


def test_stage_hf_space_error_guards(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    stager = _load_stage_hf_space()

    with pytest.raises(ValueError, match="HF_HUB_OFFLINE=1"):
        stager.render_space_dockerfile("FROM scratch\n")
    with pytest.raises(ValueError, match="ENTRYPOINT"):
        stager.render_space_dockerfile("    HF_HUB_OFFLINE=1\n")

    assert stager.main(["--out-dir", str(REPO_ROOT)]) == 1
    assert "stage_hf_space: ERROR:" in capsys.readouterr().err
    assert stager.main(["--out-dir", str(REPO_ROOT / "dist" / "unsafe")]) == 1
    assert "stage_hf_space: ERROR:" in capsys.readouterr().err

    env_bundle = tmp_path / "env_bundle"
    env_bundle.mkdir()
    (env_bundle / ".env.local").write_text("KEY=1\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Forbidden env file"):
        stager.verify_bundle_secret_free(env_bundle)

    secret_bundle = tmp_path / "secret_bundle"
    secret_bundle.mkdir()
    (secret_bundle / "bin.dat").write_bytes(b"\xff\xfe\x00\x01")
    (secret_bundle / "leak.txt").write_text("hf_" + "A" * 24, encoding="utf-8")
    with pytest.raises(RuntimeError, match="Potential secret"):
        stager.verify_bundle_secret_free(secret_bundle)
