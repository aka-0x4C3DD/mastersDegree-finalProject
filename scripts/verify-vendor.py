#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Verify self-hosted frontend vendor integrity and strict CSP / privacy invariants."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

REQUIRED_KEYS = {"package", "version", "license", "source_url", "path", "sha384"}
REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_ROOT = REPO_ROOT / "src" / "clinicalgpt" / "static"
VENDOR_ROOT = STATIC_ROOT / "vendor"
MANIFEST_PATH = VENDOR_ROOT / "vendor-manifest.json"
LEGACY_STATIC_ROOT = REPO_ROOT / "server" / "static"

EXTERNAL_URL_RE = re.compile(
    r"(?:https?://|(?:src|href)\s*=\s*['\"]//|url\(\s*['\"]?//)", re.IGNORECASE
)
SET_STYLE_ATTR_RE = re.compile(r"setAttribute\(\s*['\"]style['\"]", re.IGNORECASE)
STORAGE_REF_RE = re.compile(r"\b(?:localStorage|sessionStorage|indexedDB)\b", re.IGNORECASE)
DANGEROUS_SINK_RE = re.compile(
    r"\beval\s*\(|\bnew\s+Function\s*\(|\b(?:outerHTML|insertAdjacentHTML|document\.write)\b"
)
FA_WEBFONT_REF_RE = re.compile(r"url\(\.\./webfonts/([^)?#]+)")


class _StaticHTMLInspector(HTMLParser):
    """HTML5-aware static inspector for CSP, inline script/style, and asset invariants."""

    def __init__(self, rel: Path, errors: list[str]) -> None:
        """Initialize the HTML inspector for a relative path and shared error list."""
        super().__init__(convert_charrefs=True)
        self._rel = rel
        self._errors = errors
        self._in_script = False
        self._script_chunks: list[str] = []
        self.asset_refs: list[str] = []

    def _inspect_tag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
        *,
        self_closing: bool,
    ) -> None:
        """Validate a single HTML tag for forbidden inline styles, handlers, and scripts."""
        tag_lower = tag.lower()
        if tag_lower == "style":
            self._errors.append(f"Inline <style> tag found in {self._rel}")

        src_value: str | None = None
        for attr_name, attr_val in attrs:
            name_lower = attr_name.lower()
            if name_lower == "style":
                self._errors.append(f"Inline style= attribute found in {self._rel}")
            if name_lower.startswith("on"):
                self._errors.append(f"Inline on*= event handler attribute found in {self._rel}")
            if name_lower in ("src", "href") and attr_val:
                self.asset_refs.append(attr_val)
            if name_lower == "src" and src_value is None:
                src_value = attr_val

        if tag_lower == "script":
            if not src_value or not src_value.strip():
                self._errors.append(f"Inline <script> tag without src= found in {self._rel}")
            elif src_value.strip().startswith(("http:", "https:", "//")):
                self._errors.append(
                    f"External <script src> found in {self._rel}: {src_value.strip()}"
                )
            if not self_closing:
                self._in_script = True
                self._script_chunks = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Inspect an opening HTML tag."""
        self._inspect_tag(tag, attrs, self_closing=False)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Inspect a self-closing HTML tag."""
        self._inspect_tag(tag, attrs, self_closing=True)

    def handle_data(self, data: str) -> None:
        """Accumulate text content found inside an open script element."""
        if self._in_script:
            self._script_chunks.append(data)

    def handle_endtag(self, tag: str) -> None:
        """Verify that closed script tags have empty bodies."""
        if tag.lower() == "script" and self._in_script:
            if "".join(self._script_chunks).strip():
                self._errors.append(f"Non-empty inline <script> body found in {self._rel}")
            self._in_script = False
            self._script_chunks = []

    def finalize(self) -> None:
        """Flush parser state and report any unclosed script tag."""
        self.close()
        if self._in_script:
            self._errors.append(f"Unclosed <script> tag found in {self._rel}")


def compute_sha384(path: Path) -> str:
    """Return the SRI-formatted base64 SHA-384 digest for a file."""
    digest = hashlib.sha384(path.read_bytes()).digest()
    return "sha384-" + base64.b64encode(digest).decode("ascii")


def verify_manifest(errors: list[str]) -> set[Path]:
    """Validate vendor-manifest.json entries, SHA-384 hashes, and Font Awesome webfonts."""
    expected_files: set[Path] = set()
    if not MANIFEST_PATH.is_file():
        errors.append(f"Missing vendor manifest: {MANIFEST_PATH}")
        return expected_files

    try:
        entries = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        errors.append(f"Invalid JSON in {MANIFEST_PATH}: {exc}")
        return expected_files

    if not isinstance(entries, list) or not entries:
        errors.append("vendor-manifest.json must be a non-empty JSON array")
        return expected_files

    static_resolved = STATIC_ROOT.resolve()
    seen_paths: set[str] = set()

    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            errors.append(f"Manifest entry #{idx} is not an object")
            continue
        missing = REQUIRED_KEYS - set(entry.keys())
        if missing:
            errors.append(f"Manifest entry #{idx} missing keys: {sorted(missing)}")
            continue

        rel_path = entry["path"]
        expected_hash = entry["sha384"]
        if not isinstance(rel_path, str) or not rel_path.startswith("vendor/"):
            errors.append(f"Manifest entry #{idx} has invalid path: {rel_path!r}")
            continue
        if rel_path in seen_paths:
            errors.append(f"Duplicate manifest entry path: {rel_path}")
            continue
        seen_paths.add(rel_path)

        if not isinstance(expected_hash, str) or not expected_hash.startswith("sha384-"):
            errors.append(f"Manifest entry {rel_path} has invalid sha384 value")
            continue

        target = STATIC_ROOT / rel_path
        if target.is_symlink():
            errors.append(f"Vendor asset must not be a symlink: {rel_path}")
            continue
        resolved = target.resolve()
        if static_resolved not in resolved.parents:
            errors.append(f"Manifest path escapes static root: {rel_path}")
            continue
        if not resolved.is_file():
            errors.append(f"Missing vendored file: {rel_path}")
            continue

        actual_hash = compute_sha384(resolved)
        if actual_hash != expected_hash:
            errors.append(
                f"SHA-384 mismatch for {rel_path}: expected {expected_hash}, got {actual_hash}"
            )
        expected_files.add(resolved)

    if VENDOR_ROOT.is_dir():
        manifest_resolved = MANIFEST_PATH.resolve()
        for item in VENDOR_ROOT.rglob("*"):
            if item.is_file() or item.is_symlink():
                item_resolved = item.resolve()
                if item_resolved == manifest_resolved:
                    continue
                if item_resolved not in expected_files:
                    rel = item.relative_to(STATIC_ROOT)
                    errors.append(f"Unexpected unmanifested file in vendor/: {rel}")

    fa_css = VENDOR_ROOT / "fontawesome" / "css" / "all.min.css"
    if fa_css.is_file():
        css_text = fa_css.read_text(encoding="utf-8")
        refs = sorted(set(FA_WEBFONT_REF_RE.findall(css_text)))
        if not refs:
            errors.append("No ../webfonts/ references found in fontawesome/css/all.min.css")
        for font_name in refs:
            font_path = (fa_css.parent / ".." / "webfonts" / font_name).resolve()
            if not font_path.is_file() or font_path not in expected_files:
                errors.append(
                    f"Font Awesome CSS reference missing from vendor manifest: {font_name}"
                )

    return expected_files


def verify_app_sources(errors: list[str]) -> None:
    """Scan frontend HTML, CSS, and JS files for CSP, URL, storage, and sink violations."""
    targets = [
        STATIC_ROOT / "index.html",
        STATIC_ROOT / "css" / "style.css",
        STATIC_ROOT / "js" / "app.js",
    ]
    for path in targets:
        if not path.is_file():
            errors.append(f"Missing frontend file: {path.relative_to(REPO_ROOT)}")
            continue
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(REPO_ROOT)

        url_hits = EXTERNAL_URL_RE.findall(text)
        if url_hits:
            errors.append(f"External URL reference(s) in {rel}: {url_hits[:5]}")

        storage_hits = STORAGE_REF_RE.findall(text)
        if storage_hits:
            errors.append(
                f"Forbidden browser storage reference(s) in {rel}: {sorted(set(storage_hits))}"
            )

        if path.suffix == ".html":
            inspector = _StaticHTMLInspector(rel, errors)
            inspector.feed(text)
            inspector.finalize()

            for asset_ref in inspector.asset_refs:
                if asset_ref.startswith(("vendor/", "css/", "js/")):
                    errors.append(
                        f"Unprefixed relative asset path in {rel} (use /static/): {asset_ref}"
                    )
                if asset_ref.startswith("/static/"):
                    target_asset = STATIC_ROOT / asset_ref.removeprefix("/static/")
                    if not target_asset.is_file():
                        errors.append(f"Missing referenced static asset in {rel}: {asset_ref}")
        elif path.suffix == ".js":
            if SET_STYLE_ATTR_RE.search(text):
                errors.append(f"setAttribute('style', ...) call found in {rel}")
            sink_hits = DANGEROUS_SINK_RE.findall(text)
            if sink_hits:
                errors.append(f"Dangerous JS sink(s) in {rel}: {sorted(set(sink_hits))}")

    if LEGACY_STATIC_ROOT.exists():
        errors.append(
            f"Legacy static directory still exists: {LEGACY_STATIC_ROOT.relative_to(REPO_ROOT)}"
        )


def main() -> int:
    """Run manifest and frontend source verification and return a process exit code."""
    errors: list[str] = []
    verified_files = verify_manifest(errors)
    verify_app_sources(errors)

    if errors:
        print("verify-vendor: FAILED", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print(
        f"verify-vendor: OK ({len(verified_files)} vendored files SHA-384 verified, "
        "0 unexpected files, 0 external URLs, 0 inline scripts/styles/handlers, "
        "0 browser storage refs)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
