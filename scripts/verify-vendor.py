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
JS_ROOT = STATIC_ROOT / "js"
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
ES_IMPORT_FROM_RE = re.compile(
    r"""^\s*(?:import|export)\b[^;]*?\bfrom\s+(['"])([^'"]+)\1""",
    re.MULTILINE | re.DOTALL,
)
ES_SIDE_EFFECT_IMPORT_RE = re.compile(
    r"""^\s*import\s+(['"])([^'"]+)\1""",
    re.MULTILINE,
)
DYNAMIC_IMPORT_RE = re.compile(r"""\bimport\s*\(""")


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

    def _record_tag_violation(self, name: str, val: str | None) -> str | None:
        """Record any inline attribute violation or asset reference and return src value."""
        if name == "style":
            self._errors.append(f"Inline style= attribute found in {self._rel}")
        elif name.startswith("on"):
            self._errors.append(f"Inline on*= event handler attribute found in {self._rel}")
        if name in ("src", "href") and val:
            self.asset_refs.append(val)
        return val if name == "src" else None

    def _check_tag_attributes(
        self,
        attrs: list[tuple[str, str | None]],
    ) -> str | None:
        """Check tag attributes for inline styles/handlers, record asset refs, and return src."""
        src_value: str | None = None
        for raw_name, val in attrs:
            found_src = self._record_tag_violation(raw_name.lower(), val)
            if found_src is not None:
                src_value = found_src
        return src_value

    def _check_script_element(self, src_value: str | None, *, self_closing: bool) -> None:
        """Verify script elements have local src attributes and track open script bodies."""
        src_clean = (src_value or "").strip()
        if not src_clean:
            self._errors.append(f"Inline <script> tag without src= found in {self._rel}")
        elif src_clean.startswith(("http:", "https:", "//")):
            self._errors.append(f"External <script src> found in {self._rel}: {src_clean}")
        if not self_closing:
            self._in_script = True
            self._script_chunks = []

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
        src_value = self._check_tag_attributes(attrs)
        if tag_lower == "script":
            self._check_script_element(src_value, self_closing=self_closing)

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
        if tag.lower() != "script" or not self._in_script:
            return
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


def _load_manifest_json(errors: list[str]) -> list[object] | None:
    """Load and validate the top-level JSON array in vendor-manifest.json."""
    if not MANIFEST_PATH.is_file():
        errors.append(f"Missing vendor manifest: {MANIFEST_PATH}")
        return None

    try:
        entries: object = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        errors.append(f"Invalid JSON in {MANIFEST_PATH}: {exc}")
        return None

    if not isinstance(entries, list) or not entries:
        errors.append("vendor-manifest.json must be a non-empty JSON array")
        return None

    return entries


def _validate_manifest_schema(idx: int, entry: dict[object, object]) -> tuple[str, str] | str:
    """Validate manifest entry keys and string prefixes, returning fields or an error message."""
    missing = REQUIRED_KEYS - set(entry.keys())
    if missing:
        return f"Manifest entry #{idx} missing keys: {sorted(missing)}"

    rel_path = entry["path"]
    if not isinstance(rel_path, str) or not rel_path.startswith("vendor/"):
        return f"Manifest entry #{idx} has invalid path: {rel_path!r}"

    expected_hash = entry["sha384"]
    if not isinstance(expected_hash, str) or not expected_hash.startswith("sha384-"):
        return f"Manifest entry {rel_path} has invalid sha384 value"

    return rel_path, expected_hash


def _parse_manifest_entry(
    idx: int,
    entry: object,
    seen_paths: set[str],
    errors: list[str],
) -> tuple[str, str] | None:
    """Validate manifest entry fields and return (rel_path, expected_hash) when valid."""
    if not isinstance(entry, dict):
        errors.append(f"Manifest entry #{idx} is not an object")
        return None

    parsed = _validate_manifest_schema(idx, entry)
    if isinstance(parsed, str):
        errors.append(parsed)
        return None

    rel_path, _ = parsed
    if rel_path in seen_paths:
        errors.append(f"Duplicate manifest entry path: {rel_path}")
        return None
    seen_paths.add(rel_path)
    return parsed


def _validate_manifest_entry(
    idx: int,
    entry: object,
    static_resolved: Path,
    seen_paths: set[str],
    errors: list[str],
) -> Path | None:
    """Validate a manifest entry, verify its file and SHA-384 digest, and return resolved path."""
    parsed = _parse_manifest_entry(idx, entry, seen_paths, errors)
    if parsed is None:
        return None
    rel_path, expected_hash = parsed

    target = STATIC_ROOT / rel_path
    if target.is_symlink():
        errors.append(f"Vendor asset must not be a symlink: {rel_path}")
        return None

    resolved = target.resolve()
    if static_resolved not in resolved.parents:
        errors.append(f"Manifest path escapes static root: {rel_path}")
        return None
    if not resolved.is_file():
        errors.append(f"Missing vendored file: {rel_path}")
        return None

    actual_hash = compute_sha384(resolved)
    if actual_hash != expected_hash:
        errors.append(
            f"SHA-384 mismatch for {rel_path}: expected {expected_hash}, got {actual_hash}"
        )
    return resolved


def _check_unmanifested_vendor_files(expected_files: set[Path], errors: list[str]) -> None:
    """Report any files or symlinks under vendor/ that are absent from the manifest."""
    if not VENDOR_ROOT.is_dir():
        return
    allowed_paths = expected_files | {MANIFEST_PATH.resolve()}
    unexpected = [
        item.relative_to(STATIC_ROOT)
        for item in VENDOR_ROOT.rglob("*")
        if (item.is_file() or item.is_symlink()) and item.resolve() not in allowed_paths
    ]
    errors.extend(f"Unexpected unmanifested file in vendor/: {rel}" for rel in unexpected)


def _check_fontawesome_webfonts(expected_files: set[Path], errors: list[str]) -> None:
    """Verify Font Awesome CSS ../webfonts/ references exist on disk and in the manifest."""
    fa_css = VENDOR_ROOT / "fontawesome" / "css" / "all.min.css"
    if not fa_css.is_file():
        return
    css_text = fa_css.read_text(encoding="utf-8")
    refs = sorted(set(FA_WEBFONT_REF_RE.findall(css_text)))
    if not refs:
        errors.append("No ../webfonts/ references found in fontawesome/css/all.min.css")
    webfonts_dir = fa_css.parent / ".." / "webfonts"
    missing_fonts = [
        name
        for name in refs
        if not (font_path := (webfonts_dir / name).resolve()).is_file()
        or font_path not in expected_files
    ]
    errors.extend(
        f"Font Awesome CSS reference missing from vendor manifest: {name}" for name in missing_fonts
    )


def verify_manifest(errors: list[str]) -> set[Path]:
    """Validate vendor-manifest.json entries, SHA-384 hashes, and Font Awesome webfonts."""
    expected_files: set[Path] = set()
    entries = _load_manifest_json(errors)
    if entries is None:
        return expected_files

    static_resolved = STATIC_ROOT.resolve()
    seen_paths: set[str] = set()
    for idx, entry in enumerate(entries):
        resolved = _validate_manifest_entry(idx, entry, static_resolved, seen_paths, errors)
        if resolved is not None:
            expected_files.add(resolved)

    _check_unmanifested_vendor_files(expected_files, errors)
    _check_fontawesome_webfonts(expected_files, errors)
    return expected_files


def _check_common_asset_text(rel: Path, text: str, errors: list[str]) -> None:
    """Scan frontend asset text for external URLs and forbidden browser storage references."""
    url_hits = EXTERNAL_URL_RE.findall(text)
    if url_hits:
        errors.append(f"External URL reference(s) in {rel}: {url_hits[:5]}")

    storage_hits = STORAGE_REF_RE.findall(text)
    if storage_hits:
        errors.append(
            f"Forbidden browser storage reference(s) in {rel}: {sorted(set(storage_hits))}"
        )


def _check_html_asset(rel: Path, text: str, errors: list[str]) -> None:
    """Inspect HTML content for CSP violations and broken or unprefixed asset references."""
    inspector = _StaticHTMLInspector(rel, errors)
    inspector.feed(text)
    inspector.finalize()

    unprefixed = [ref for ref in inspector.asset_refs if ref.startswith(("vendor/", "css/", "js/"))]
    errors.extend(
        f"Unprefixed relative asset path in {rel} (use /static/): {ref}" for ref in unprefixed
    )
    missing_static = [
        ref
        for ref in inspector.asset_refs
        if ref.startswith("/static/") and not (STATIC_ROOT / ref.removeprefix("/static/")).is_file()
    ]
    errors.extend(f"Missing referenced static asset in {rel}: {ref}" for ref in missing_static)


def _validate_js_import_specifier(
    rel: Path,
    spec: str,
    js_resolved: Path,
    errors: list[str],
) -> None:
    """Verify an ES module import specifier resolves strictly to an existing ./<file>.js."""
    if not spec.startswith("./") or not spec.endswith(".js") or "/" in spec.removeprefix("./"):
        errors.append(
            f"ES module import must use a local './<module>.js' specifier in {rel}: {spec}"
        )
        return
    target = JS_ROOT / spec.removeprefix("./")
    if target.is_symlink():
        errors.append(f"ES module import target must not be a symlink in {rel}: {spec}")
        return
    resolved = target.resolve()
    if resolved.parent != js_resolved or not resolved.is_file():
        errors.append(f"Missing or invalid ES module import target in {rel}: {spec}")


def _check_js_module_imports(rel: Path, text: str, errors: list[str]) -> None:
    """Validate ES module import specifiers and reject dynamic import() calls."""
    if DYNAMIC_IMPORT_RE.search(text):
        errors.append(f"Dynamic import() call is disallowed in {rel}")
    js_resolved = JS_ROOT.resolve()
    specs = [match.group(2) for match in ES_IMPORT_FROM_RE.finditer(text)]
    specs.extend(match.group(2) for match in ES_SIDE_EFFECT_IMPORT_RE.finditer(text))
    for spec in specs:
        _validate_js_import_specifier(rel, spec, js_resolved, errors)


def _check_js_asset(rel: Path, text: str, errors: list[str]) -> None:
    """Scan JavaScript source for inline style mutations, dangerous sinks, and bad imports."""
    if SET_STYLE_ATTR_RE.search(text):
        errors.append(f"setAttribute('style', ...) call found in {rel}")
    sink_hits = DANGEROUS_SINK_RE.findall(text)
    if sink_hits:
        errors.append(f"Dangerous JS sink(s) in {rel}: {sorted(set(sink_hits))}")
    _check_js_module_imports(rel, text, errors)


def _collect_frontend_targets(errors: list[str]) -> list[Path]:
    """Collect static HTML, CSS, and all JS module files under static/js/."""
    targets = [STATIC_ROOT / "index.html", STATIC_ROOT / "css" / "style.css"]
    js_files = sorted(JS_ROOT.glob("*.js")) if JS_ROOT.is_dir() else []
    if not js_files:
        errors.append(f"No JavaScript files found under {JS_ROOT.relative_to(REPO_ROOT)}")
    elif not (JS_ROOT / "app.js").is_file():
        errors.append(f"Missing frontend entrypoint: {(JS_ROOT / 'app.js').relative_to(REPO_ROOT)}")
    targets.extend(js_files)
    return targets


def verify_app_sources(errors: list[str]) -> None:
    """Scan frontend HTML, CSS, and JS files for CSP, URL, storage, and sink violations."""
    suffix_checks = {".html": _check_html_asset, ".js": _check_js_asset}
    for path in _collect_frontend_targets(errors):
        if not path.is_file():
            errors.append(f"Missing frontend file: {path.relative_to(REPO_ROOT)}")
            continue
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(REPO_ROOT)
        _check_common_asset_text(rel, text, errors)
        checker = suffix_checks.get(path.suffix)
        if checker is not None:
            checker(rel, text, errors)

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
        details = "\n".join(f"  - {err}" for err in errors)
        print(f"verify-vendor: FAILED\n{details}", file=sys.stderr)
        return 1

    print(
        f"verify-vendor: OK ({len(verified_files)} vendored files SHA-384 verified, "
        "0 unexpected files, 0 external URLs, 0 inline scripts/styles/handlers, "
        "0 browser storage refs)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
