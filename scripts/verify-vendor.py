#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Verify self-hosted frontend vendor integrity and strict CSP / privacy invariants."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import sys
from pathlib import Path

REQUIRED_KEYS = {"package", "version", "license", "source_url", "path", "sha384"}
REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_ROOT = REPO_ROOT / "src" / "clinicalgpt" / "static"
VENDOR_ROOT = STATIC_ROOT / "vendor"
MANIFEST_PATH = VENDOR_ROOT / "vendor-manifest.json"
LEGACY_STATIC_ROOT = REPO_ROOT / "server" / "static"

EXTERNAL_URL_RE = re.compile(r"(?:https?://|(?:src|href)\s*=\s*['\"]//|url\(\s*['\"]?//)", re.I)
SCRIPT_TAG_RE = re.compile(r"<script\b([^>]*)>(.*?)</script>", re.I | re.S)
STYLE_TAG_RE = re.compile(r"<style\b[^>]*>", re.I)
INLINE_STYLE_ATTR_RE = re.compile(r"\sstyle\s*=", re.I)
INLINE_EVENT_ATTR_RE = re.compile(r"\son[a-z]+\s*=", re.I)
SET_STYLE_ATTR_RE = re.compile(r"setAttribute\(\s*['\"]style['\"]", re.I)
STORAGE_REF_RE = re.compile(r"\b(?:localStorage|sessionStorage|indexedDB)\b", re.I)
DANGEROUS_SINK_RE = re.compile(
    r"\beval\s*\(|\bnew\s+Function\s*\(|\b(?:outerHTML|insertAdjacentHTML|document\.write)\b"
)
SRC_ATTR_RE = re.compile(r"\bsrc\s*=\s*['\"]([^'\"]+)['\"]", re.I)
ASSET_ATTR_RE = re.compile(r"\b(?:src|href)\s*=\s*['\"]([^'\"]+)['\"]", re.I)
FA_WEBFONT_REF_RE = re.compile(r"url\(\.\./webfonts/([^)?#]+)")


def compute_sha384(path: Path) -> str:
    digest = hashlib.sha384(path.read_bytes()).digest()
    return "sha384-" + base64.b64encode(digest).decode("ascii")


def verify_manifest(errors: list[str]) -> set[Path]:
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
            if STYLE_TAG_RE.search(text):
                errors.append(f"Inline <style> tag found in {rel}")
            if INLINE_STYLE_ATTR_RE.search(text):
                errors.append(f"Inline style= attribute found in {rel}")
            if INLINE_EVENT_ATTR_RE.search(text):
                errors.append(f"Inline on*= event handler attribute found in {rel}")

            for match in SCRIPT_TAG_RE.finditer(text):
                attrs, body = match.group(1), match.group(2)
                src_match = SRC_ATTR_RE.search(attrs)
                if not src_match:
                    errors.append(f"Inline <script> tag without src= found in {rel}")
                elif src_match.group(1).startswith(("http:", "https:", "//")):
                    errors.append(f"External <script src> found in {rel}: {src_match.group(1)}")
                if body.strip():
                    errors.append(f"Non-empty inline <script> body found in {rel}")

            for asset_ref in ASSET_ATTR_RE.findall(text):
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
