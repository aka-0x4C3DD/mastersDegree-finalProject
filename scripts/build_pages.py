#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Assemble and verify the static Layer 1 GitHub Pages showcase bundle."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from collections.abc import Mapping, Sequence
from html.parser import HTMLParser
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SHOWCASE_DIR = REPO_ROOT / "showcase"
DEFAULT_VENDOR_DIR = REPO_ROOT / "src" / "clinicalgpt" / "static" / "vendor"
DEFAULT_SHARED_JS_PATHS: tuple[Path, ...] = (
    REPO_ROOT / "src" / "clinicalgpt" / "static" / "js" / "markdown-safety.js",
)
DEFAULT_SCREENSHOT_PATH = REPO_ROOT / "docs" / "clinicalgpt.png"
DEFAULT_OUT_DIR = REPO_ROOT / "dist" / "pages"

EXTERNAL_URL_RE = re.compile(
    r"(?:https?://|(?:src|href)\s*=\s*['\"]//|url\(\s*['\"]?//)",
    re.IGNORECASE,
)
SET_STYLE_ATTR_RE = re.compile(r"setAttribute\(\s*['\"]style['\"]", re.IGNORECASE)
STORAGE_REF_RE = re.compile(r"\b(?:localStorage|sessionStorage|indexedDB)\b", re.IGNORECASE)
DANGEROUS_SINK_RE = re.compile(
    r"\beval\s*\(|\bnew\s+Function\s*\(|\b(?:outerHTML|insertAdjacentHTML|document\.write)\b"
)
ES_IMPORT_FROM_RE = re.compile(
    r"""^\s*(?:import|export)\b[^;]*?\bfrom\s+(['"])([^'"]+)\1""",
    re.MULTILINE | re.DOTALL,
)
ES_SIDE_EFFECT_IMPORT_RE = re.compile(
    r"""^\s*import\s+(['"])([^'"]+)\1""",
    re.MULTILINE,
)
DYNAMIC_IMPORT_RE = re.compile(r"""\bimport\s*\(""")

_REQUIRED_CASE_KEYS = frozenset(
    {
        "id",
        "title",
        "category",
        "complexity",
        "prompt",
        "synthetic_note",
        "recorded_outputs",
    }
)
_REQUIRED_OUTPUT_KEYS = frozenset(
    {
        "profile",
        "mode",
        "model_id",
        "latency_ms",
        "answer_markdown",
        "safety",
        "citations",
        "medical_terms",
        "capability_warnings",
    }
)
_REQUIRED_DOC_DEMO_KEYS = frozenset(
    {"id", "file_name", "mime_type", "size_bytes", "raw_preview", "analysis"}
)
_REQUIRED_ARCH_KEYS = frozenset({"id", "title", "summary", "module_path", "invariant"})
_ASSET_ATTR_BY_TAG: dict[str, str] = {
    "script": "src",
    "link": "href",
    "img": "src",
    "source": "src",
    "iframe": "src",
    "embed": "src",
    "object": "data",
}


class _ShowcaseHTMLInspector(HTMLParser):
    """HTML5 inspector verifying CSP invariants and local asset references."""

    def __init__(self, rel: Path, errors: list[str]) -> None:
        """Initialize HTML parser state for a single showcase HTML file."""
        super().__init__(convert_charrefs=True)
        self._rel = rel
        self._errors = errors
        self._in_script = False
        self._script_chunks: list[str] = []
        self.asset_refs: list[str] = []

    def _check_inline_attr(self, name: str) -> None:
        """Reject inline style= and on*= event handler attributes."""
        if name == "style":
            self._errors.append(f"Inline style= attribute found in {self._rel}")
        elif name.startswith("on"):
            self._errors.append(f"Inline on*= event handler attribute found in {self._rel}")

    def _check_url_attr(self, tag: str, name: str, val: str | None) -> None:
        """Validate anchor hrefs and collect local asset references."""
        if not val:
            return
        if tag == "a" and name == "href":
            self._check_anchor_href(val)
        elif _ASSET_ATTR_BY_TAG.get(tag) == name:
            self._record_asset_ref(tag, val)

    def _inspect_attr(self, tag: str, name: str, val: str | None) -> str | None:
        """Validate a single tag attribute and return script src when present."""
        self._check_inline_attr(name)
        self._check_url_attr(tag, name, val)
        return val if tag == "script" and name == "src" else None

    def _check_anchor_href(self, href: str) -> None:
        """Allow local anchors or safe https:// links while rejecting unsafe URI schemes."""
        clean = href.strip()
        lowered = clean.lower()
        if lowered.startswith(("javascript:", "data:", "vbscript:", "http://", "//")):
            self._errors.append(f"Unsafe anchor href in {self._rel}: {clean}")
        elif not lowered.startswith(("https://", "#")):
            self.asset_refs.append(clean)

    def _record_asset_ref(self, tag: str, ref: str) -> None:
        """Reject external asset URLs and collect local asset references for resolution."""
        clean = ref.strip()
        lowered = clean.lower()
        if lowered.startswith(("http://", "https://", "//", "data:")):
            self._errors.append(f"External or data <{tag}> asset URL in {self._rel}: {clean}")
        else:
            self.asset_refs.append(clean)

    def _check_script(self, src_value: str | None, *, self_closing: bool) -> None:
        """Ensure every <script> tag uses a local src attribute and an empty body."""
        if not (src_value or "").strip():
            self._errors.append(f"Inline <script> tag without src= found in {self._rel}")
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
        """Validate tag name, attributes, and script constraints."""
        tag_lower = tag.lower()
        if tag_lower == "style":
            self._errors.append(f"Inline <style> tag found in {self._rel}")
        src_value: str | None = None
        for raw_name, val in attrs:
            found_src = self._inspect_attr(tag_lower, raw_name.lower(), val)
            if found_src is not None:
                src_value = found_src
        if tag_lower == "script":
            self._check_script(src_value, self_closing=self_closing)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Inspect an opening HTML tag."""
        self._inspect_tag(tag, attrs, self_closing=False)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Inspect a self-closing HTML tag."""
        self._inspect_tag(tag, attrs, self_closing=True)

    def handle_data(self, data: str) -> None:
        """Capture script body text to verify script elements remain empty."""
        if self._in_script:
            self._script_chunks.append(data)

    def handle_endtag(self, tag: str) -> None:
        """Confirm closing script tags contain no inline JavaScript."""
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


def _validate_dict_list(
    items: object,
    *,
    label: str,
    required_keys: frozenset[str],
    errors: list[str],
) -> list[dict[str, object]]:
    """Validate that items is a non-empty list of dicts containing required keys."""
    if not isinstance(items, list) or not items:
        errors.append(f"cases.json '{label}' must be a non-empty array")
        return []
    valid: list[dict[str, object]] = []
    for idx, entry in enumerate(items):
        if not isinstance(entry, dict):
            errors.append(f"cases.json '{label}[{idx}]' must be an object")
            continue
        missing = sorted(required_keys - set(entry.keys()))
        if missing:
            errors.append(f"cases.json '{label}[{idx}]' missing keys: {missing}")
            continue
        valid.append(entry)
    return valid


def _load_cases_payload(cases_path: Path, errors: list[str]) -> dict[str, object] | None:
    """Load and parse cases.json, returning a top-level dict or recording an error."""
    if not cases_path.is_file():
        errors.append(f"Missing showcase data file: {cases_path}")
        return None
    try:
        payload: object = json.loads(cases_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        errors.append(f"Invalid JSON in {cases_path}: {exc}")
        return None
    if not isinstance(payload, dict):
        errors.append("cases.json top-level value must be an object")
        return None
    return payload


def _validate_cases_header(payload: dict[str, object], errors: list[str]) -> None:
    """Validate schema_version and generated_at top-level metadata fields."""
    schema_ver = payload.get("schema_version")
    if isinstance(schema_ver, bool) or not isinstance(schema_ver, int) or schema_ver != 1:
        errors.append("cases.json 'schema_version' must equal 1")
    generated_at = payload.get("generated_at")
    if not isinstance(generated_at, str) or not generated_at.strip():
        errors.append("cases.json 'generated_at' must be a non-empty ISO-8601 string")


def validate_cases_schema(cases_path: Path, errors: list[str]) -> None:
    """Validate showcase/data/cases.json against the showcase dataset schema."""
    payload = _load_cases_payload(cases_path, errors)
    if payload is None:
        return
    _validate_cases_header(payload, errors)

    cases = _validate_dict_list(
        payload.get("clinical_cases"),
        label="clinical_cases",
        required_keys=_REQUIRED_CASE_KEYS,
        errors=errors,
    )
    for case_idx, case in enumerate(cases):
        _validate_dict_list(
            case.get("recorded_outputs"),
            label=f"clinical_cases[{case_idx}].recorded_outputs",
            required_keys=_REQUIRED_OUTPUT_KEYS,
            errors=errors,
        )

    demos = _validate_dict_list(
        payload.get("document_demos"),
        label="document_demos",
        required_keys=_REQUIRED_DOC_DEMO_KEYS,
        errors=errors,
    )
    for demo_idx, demo in enumerate(demos):
        if not isinstance(demo.get("analysis"), dict):
            errors.append(f"cases.json 'document_demos[{demo_idx}].analysis' must be an object")

    _validate_dict_list(
        payload.get("architecture_highlights"),
        label="architecture_highlights",
        required_keys=_REQUIRED_ARCH_KEYS,
        errors=errors,
    )


def _resolve_showcase_ref(
    ref: str,
    *,
    root_dir: Path,
    vendor_dir: Path,
    screenshot_path: Path,
) -> Path | None:
    """Resolve a relative HTML asset path inside showcase/ or assembled dist/pages/."""
    clean = ref.split("#", 1)[0].split("?", 1)[0].lstrip("./")
    if not clean:
        return None
    if clean.startswith("vendor/"):
        return vendor_dir / clean.removeprefix("vendor/")
    if clean == "assets/clinicalgpt.png":
        in_root = root_dir / "assets" / "clinicalgpt.png"
        return in_root if in_root.is_file() else screenshot_path
    return root_dir / clean


def _check_html_file(
    html_path: Path,
    *,
    root_dir: Path,
    vendor_dir: Path,
    screenshot_path: Path,
    errors: list[str],
) -> None:
    """Inspect an HTML file for CSP violations, storage refs, and broken local links."""
    rel = html_path.relative_to(root_dir)
    text = html_path.read_text(encoding="utf-8")
    if STORAGE_REF_RE.search(text):
        errors.append(f"Forbidden browser storage reference in {rel}")

    inspector = _ShowcaseHTMLInspector(rel, errors)
    inspector.feed(text)
    inspector.finalize()

    for ref in inspector.asset_refs:
        target = _resolve_showcase_ref(
            ref,
            root_dir=root_dir,
            vendor_dir=vendor_dir,
            screenshot_path=screenshot_path,
        )
        if target is None:
            continue
        if target.is_symlink() or not target.is_file():
            errors.append(f"Broken local asset reference in {rel}: {ref}")


def _is_valid_local_js_specifier(spec: str) -> bool:
    """Return True when spec is a flat relative './<filename>.js' ES module specifier."""
    return spec.startswith("./") and spec.endswith(".js") and "/" not in spec.removeprefix("./")


def _validate_single_js_import(
    rel: Path,
    spec: str,
    js_dir: Path,
    shared_js_map: Mapping[str, Path],
    errors: list[str],
) -> None:
    """Validate one ES import specifier against local js_dir or allowed shared JS modules."""
    if not _is_valid_local_js_specifier(spec):
        errors.append(f"ES module import must be local './<file>.js' in {rel}: {spec}")
        return
    module_name = spec.removeprefix("./")
    target = js_dir / module_name
    if not target.is_symlink() and target.resolve().parent == js_dir.resolve() and target.is_file():
        return
    shared_target = shared_js_map.get(module_name)
    if shared_target is not None and not shared_target.is_symlink() and shared_target.is_file():
        return
    errors.append(f"Missing ES module import target in {rel}: {spec}")


def _check_js_imports(
    rel: Path,
    text: str,
    js_dir: Path,
    shared_js_map: Mapping[str, Path],
    errors: list[str],
) -> None:
    """Ensure showcase JS uses only local ./<module>.js ES imports and no dynamic import()."""
    if DYNAMIC_IMPORT_RE.search(text):
        errors.append(f"Dynamic import() call is disallowed in {rel}")
    specs = [match.group(2) for match in ES_IMPORT_FROM_RE.finditer(text)]
    specs.extend(match.group(2) for match in ES_SIDE_EFFECT_IMPORT_RE.finditer(text))
    for spec in specs:
        _validate_single_js_import(rel, spec, js_dir, shared_js_map, errors)


def _list_asset_files(directory: Path, pattern: str, label: str, errors: list[str]) -> list[Path]:
    """Return sorted matching files in directory or record a missing-assets error."""
    files = sorted(directory.glob(pattern)) if directory.is_dir() else []
    if not files:
        errors.append(f"No {label} files found under {directory}")
    return files


def _check_single_asset(
    path: Path,
    root_dir: Path,
    js_dir: Path,
    shared_js_map: Mapping[str, Path],
    errors: list[str],
) -> None:
    """Inspect a single CSS or JS file for external URLs, storage refs, sinks, and imports."""
    rel = path.relative_to(root_dir)
    text = path.read_text(encoding="utf-8")
    if EXTERNAL_URL_RE.search(text):
        errors.append(f"External URL reference(s) found in {rel}")
    if STORAGE_REF_RE.search(text):
        errors.append(f"Forbidden browser storage reference(s) in {rel}")
    if path.suffix != ".js":
        return
    if SET_STYLE_ATTR_RE.search(text):
        errors.append(f"setAttribute('style', ...) call found in {rel}")
    if DANGEROUS_SINK_RE.search(text):
        errors.append(f"Dangerous JS sink(s) found in {rel}")
    _check_js_imports(rel, text, js_dir, shared_js_map, errors)


def _check_css_and_js(
    root_dir: Path,
    shared_js_map: Mapping[str, Path],
    errors: list[str],
) -> None:
    """Verify showcase CSS and JS files contain no external URLs, storage, or sinks."""
    css_files = _list_asset_files(root_dir / "css", "*.css", "CSS", errors)
    js_dir = root_dir / "js"
    js_files = _list_asset_files(js_dir, "*.js", "JS", errors)
    for path in [*css_files, *js_files]:
        _check_single_asset(path, root_dir, js_dir, shared_js_map, errors)


def verify_showcase_tree(
    root_dir: Path,
    *,
    vendor_dir: Path = DEFAULT_VENDOR_DIR,
    screenshot_path: Path = DEFAULT_SCREENSHOT_PATH,
    shared_js_paths: Sequence[Path] = DEFAULT_SHARED_JS_PATHS,
    allow_shared_js_fallback: bool = True,
) -> list[str]:
    """Validate a showcase source or assembled Pages output directory."""
    errors: list[str] = []
    if not root_dir.is_dir():
        return [f"Missing showcase directory: {root_dir}"]

    index_path = root_dir / "index.html"
    if not index_path.is_file():
        errors.append(f"Missing required HTML entrypoint: {index_path}")
    else:
        _check_html_file(
            index_path,
            root_dir=root_dir,
            vendor_dir=vendor_dir,
            screenshot_path=screenshot_path,
            errors=errors,
        )

    shared_js_map = {p.name: p for p in shared_js_paths} if allow_shared_js_fallback else {}
    _check_css_and_js(root_dir, shared_js_map, errors)
    validate_cases_schema(root_dir / "data" / "cases.json", errors)
    return errors


def _copy_tree_files(
    src_dir: Path, dst_dir: Path, *, skip_names: frozenset[str] = frozenset()
) -> int:
    """Copy non-symlink files recursively from src_dir to dst_dir and return count."""
    copied = 0
    for src_path in sorted(src_dir.rglob("*")):
        if src_path.is_symlink() or not src_path.is_file():
            continue
        if src_path.name in skip_names:
            continue
        rel = src_path.relative_to(src_dir)
        dest_path = dst_dir / rel
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_path, dest_path)
        copied += 1
    return copied


def _copy_shared_js_files(shared_js_paths: Sequence[Path], dst_js_dir: Path) -> int:
    """Copy canonical shared JS modules into the assembled Pages js/ directory."""
    dst_js_dir.mkdir(parents=True, exist_ok=True)
    copied = 0
    for shared_path in shared_js_paths:
        if shared_path.is_symlink() or not shared_path.is_file():
            raise RuntimeError(f"Missing shared JS module: {shared_path}")
        shutil.copy2(shared_path, dst_js_dir / shared_path.name)
        copied += 1
    return copied


def build_pages(
    *,
    showcase_dir: Path = DEFAULT_SHOWCASE_DIR,
    vendor_dir: Path = DEFAULT_VENDOR_DIR,
    screenshot_path: Path = DEFAULT_SCREENSHOT_PATH,
    shared_js_paths: Sequence[Path] = DEFAULT_SHARED_JS_PATHS,
    out_dir: Path = DEFAULT_OUT_DIR,
) -> int:
    """Assemble and verify the static GitHub Pages output directory."""
    source_errors = verify_showcase_tree(
        showcase_dir,
        vendor_dir=vendor_dir,
        screenshot_path=screenshot_path,
        shared_js_paths=shared_js_paths,
        allow_shared_js_fallback=True,
    )
    if source_errors:
        raise RuntimeError("\n".join(source_errors))

    if not vendor_dir.is_dir():
        raise RuntimeError(f"Missing vendor directory: {vendor_dir}")
    if not screenshot_path.is_file():
        raise RuntimeError(f"Missing showcase screenshot: {screenshot_path}")

    resolved_out = out_dir.resolve()
    if resolved_out in {REPO_ROOT.resolve(), resolved_out.parent}:
        raise ValueError(f"Refusing unsafe output directory: {out_dir}")
    if resolved_out.exists():
        shutil.rmtree(resolved_out)
    resolved_out.mkdir(parents=True, exist_ok=True)

    copied = _copy_tree_files(showcase_dir, resolved_out)
    copied += _copy_shared_js_files(shared_js_paths, resolved_out / "js")
    copied += _copy_tree_files(
        vendor_dir,
        resolved_out / "vendor",
        skip_names=frozenset({"vendor-manifest.json"}),
    )
    assets_dir = resolved_out / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(screenshot_path, assets_dir / screenshot_path.name)
    copied += 1

    output_errors = verify_showcase_tree(
        resolved_out,
        vendor_dir=resolved_out / "vendor",
        screenshot_path=assets_dir / screenshot_path.name,
        allow_shared_js_fallback=False,
    )
    if output_errors:
        raise RuntimeError("\n".join(output_errors))
    return copied


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    """Parse CLI arguments for the GitHub Pages showcase builder."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="Destination directory for assembled static site (default: dist/pages).",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Verify showcase source (and existing --out-dir if passed) without writing files.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for assembling and verifying the Layer 1 GitHub Pages bundle."""
    args = _parse_args(argv)
    if args.verify_only:
        errors = verify_showcase_tree(DEFAULT_SHOWCASE_DIR)
        if args.out_dir is not None and args.out_dir.exists():
            errors.extend(
                verify_showcase_tree(
                    args.out_dir,
                    vendor_dir=args.out_dir / "vendor",
                    screenshot_path=args.out_dir / "assets" / DEFAULT_SCREENSHOT_PATH.name,
                    allow_shared_js_fallback=False,
                )
            )
        if errors:
            for err in errors:
                print(f"build_pages: ERROR: {err}", file=sys.stderr)
            return 1
        print("build_pages: OK (showcase source verified)")
        return 0

    target_dir = args.out_dir if args.out_dir is not None else DEFAULT_OUT_DIR
    try:
        file_count = build_pages(out_dir=target_dir)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"build_pages: ERROR: {exc}", file=sys.stderr)
        return 1
    print(f"build_pages: OK ({file_count} files assembled and verified in {target_dir})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
