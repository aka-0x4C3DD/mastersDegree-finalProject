# SPDX-License-Identifier: Apache-2.0
"""Pure-Python upload magic-byte validation, decompression guards, and private temp storage."""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import stat
import tempfile
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from PIL import Image

from clinicalgpt.config.settings import UploadConfig
from clinicalgpt.security.logging import get_logger

logger = get_logger("security.uploads")

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")

_CORE_EXTENSIONS: dict[str, str] = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".txt": "text/plain",
    ".csv": "text/csv",
    ".json": "application/json",
}

_OFFICE_EXTENSIONS: dict[str, str] = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"
_PDF_MAGIC = b"%PDF-"
_ZIP_MAGIC = b"PK\x03\x04"

_IMAGE_MAGIC: dict[str, tuple[bytes, str]] = {
    ".png": (_PNG_MAGIC, "PNG"),
    ".jpg": (_JPEG_MAGIC, "JPEG"),
    ".jpeg": (_JPEG_MAGIC, "JPEG"),
}

_EXTRA_COMPATIBLE_MIMES: dict[str, set[str]] = {
    ".jpg": {"image/jpg"},
    ".jpeg": {"image/jpg"},
    ".csv": {"text/plain", "application/vnd.ms-excel"},
}


class UploadValidationError(ValueError):
    """Raised when an uploaded file fails size, MIME, magic-byte, or structural validation."""


@dataclass(frozen=True)
class ValidatedUpload:
    """Result of validating an untrusted file upload."""

    safe_filename: str
    extension: str
    mime_type: str
    size_bytes: int
    data: bytes
    image_dimensions: tuple[int, int] | None = None


def sanitize_filename(filename: str) -> str:
    """Strip directories and unsafe characters from user-supplied filenames."""
    base = Path(filename or "upload").name
    cleaned = _SAFE_NAME_RE.sub("_", base).strip("._") or "upload"
    return cleaned[:128]


def _looks_like_text(data: bytes) -> bool:
    """Return True when bytes contain no NUL byte and decode strictly as UTF-8."""
    if b"\x00" in data:
        return False
    try:
        data.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def _check_json_depth(value: object, max_depth: int, _depth: int = 0) -> None:
    """Raise UploadValidationError if parsed JSON exceeds max_depth nesting."""
    if _depth > max_depth:
        raise UploadValidationError(f"JSON nesting exceeds maximum depth of {max_depth}")
    if isinstance(value, dict):
        for child in value.values():
            _check_json_depth(child, max_depth, _depth + 1)
    elif isinstance(value, list):
        for child in value:
            _check_json_depth(child, max_depth, _depth + 1)


def _validate_image(data: bytes, max_pixels: int) -> tuple[int, int]:
    """Verify image integrity and enforce pixel-count limits against bombs."""
    try:
        with Image.open(io.BytesIO(data)) as img:
            width, height = img.size
            if width <= 0 or height <= 0:
                raise UploadValidationError("Invalid image dimensions")
            if width * height > max_pixels:
                raise UploadValidationError(
                    f"Image pixel count {width * height} exceeds cap {max_pixels}"
                )
            img.verify()
            return width, height
    except Image.DecompressionBombError as exc:
        raise UploadValidationError("Image rejected as potential decompression bomb") from exc
    except UploadValidationError:
        raise
    except Exception as exc:
        raise UploadValidationError("Uploaded image could not be verified") from exc


def _is_unsafe_zip_member_name(name: str) -> bool:
    """Return True when a ZIP entry name contains absolute paths, backslashes, or '..'."""
    return name.startswith(("/", "\\")) or "\\" in name or ".." in PurePosixPath(name).parts


def _has_expected_office_structure(names: list[str], required_prefix: str) -> bool:
    """Return True when ZIP entries include [Content_Types].xml and the Office prefix."""
    return "[Content_Types].xml" in names and any(n.startswith(required_prefix) for n in names)


def _verify_office_zip_size(infos: list[zipfile.ZipInfo], max_uncompressed_bytes: int) -> None:
    """Reject Office archives whose total uncompressed payload exceeds the cap."""
    if sum(info.file_size for info in infos) > max_uncompressed_bytes:
        raise UploadValidationError("Office archive uncompressed size exceeds safety limit")


def _verify_office_zip_members(
    infos: list[zipfile.ZipInfo],
    *,
    ext: str,
    required_prefix: str,
    max_uncompressed_bytes: int,
) -> None:
    """Validate Office ZIP entry paths, required structure markers, and uncompressed size."""
    names = [info.filename for info in infos]
    if any(_is_unsafe_zip_member_name(name) for name in names):
        raise UploadValidationError("Office archive contains unsafe member path")
    if not _has_expected_office_structure(names, required_prefix):
        raise UploadValidationError(f"Archive structure does not match {ext}")
    _verify_office_zip_size(infos, max_uncompressed_bytes)


def _validate_office_zip(
    data: bytes,
    ext: str,
    max_uncompressed_bytes: int,
    *,
    max_entries: int = 2000,
) -> None:
    """Validate Office ZIP archive magic bytes, entry paths, and uncompressed size."""
    if not data.startswith(_ZIP_MAGIC):
        raise UploadValidationError(f"File extension {ext} does not match Office ZIP magic bytes")
    required_prefix = {".docx": "word/", ".pptx": "ppt/", ".xlsx": "xl/"}[ext]
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            if len(infos) > max_entries:
                raise UploadValidationError("Office archive entry count exceeds safety limit")
            _verify_office_zip_members(
                infos,
                ext=ext,
                required_prefix=required_prefix,
                max_uncompressed_bytes=max_uncompressed_bytes,
            )
    except zipfile.BadZipFile as exc:
        raise UploadValidationError("Corrupted Office archive") from exc


def _resolve_expected_mime(ext: str, *, allow_office: bool) -> str:
    """Resolve the expected MIME type for an allowed file extension."""
    if ext in _OFFICE_EXTENSIONS:
        if not allow_office:
            raise UploadValidationError(
                "Office document parsing requires optional extra: uv sync --extra office"
            )
        return _OFFICE_EXTENSIONS[ext]
    if ext in _CORE_EXTENSIONS:
        return _CORE_EXTENSIONS[ext]
    raise UploadValidationError(f"Unsupported file extension {ext!r}")


def _check_declared_content_type(
    ext: str,
    expected_mime: str,
    declared_content_type: str | None,
) -> None:
    """Ensure a non-empty declared Content-Type header is compatible with ext."""
    if not declared_content_type:
        return
    declared = declared_content_type.split(";", 1)[0].strip().lower()
    compatible = {expected_mime, "application/octet-stream"}
    compatible.update(_EXTRA_COMPATIBLE_MIMES.get(ext, ()))
    if declared and declared not in compatible:
        raise UploadValidationError(
            f"Declared Content-Type {declared!r} mismatches extension {ext!r}"
        )


def _validate_text_or_json(data: bytes, ext: str, max_json_depth: int) -> None:
    """Validate UTF-8 text uploads and enforce JSON syntax and nesting limits."""
    if not _looks_like_text(data):
        msg = (
            "JSON upload is not valid UTF-8"
            if ext == ".json"
            else f"File content is not valid UTF-8 text for {ext}"
        )
        raise UploadValidationError(msg)
    if ext != ".json":
        return
    try:
        parsed = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise UploadValidationError("Uploaded JSON is malformed") from exc
    _check_json_depth(parsed, max_json_depth)


def _validate_magic_and_structure(
    data: bytes,
    ext: str,
    cfg: UploadConfig,
) -> tuple[int, int] | None:
    """Verify magic bytes and structural safety limits for the validated extension."""
    if ext == ".pdf":
        if not data.startswith(_PDF_MAGIC):
            raise UploadValidationError("File content does not match PDF magic bytes")
        return None
    image_spec = _IMAGE_MAGIC.get(ext)
    if image_spec is not None:
        magic, label = image_spec
        if not data.startswith(magic):
            raise UploadValidationError(f"File content does not match {label} magic bytes")
        return _validate_image(data, cfg.max_image_pixels)
    if ext in {".txt", ".csv", ".json"}:
        _validate_text_or_json(data, ext, cfg.max_json_depth)
        return None
    _validate_office_zip(data, ext, max_uncompressed_bytes=cfg.max_bytes * 10)
    return None


def validate_upload(
    filename: str,
    data: bytes,
    *,
    config: UploadConfig | None = None,
    declared_content_type: str | None = None,
    allow_office: bool = False,
) -> ValidatedUpload:
    """Validate upload size, extension, magic bytes, image pixels, and JSON depth."""
    cfg = config or UploadConfig()
    if not data:
        raise UploadValidationError("Uploaded file is empty")
    if len(data) > cfg.max_bytes:
        raise UploadValidationError(
            f"Uploaded file size {len(data)} exceeds maximum {cfg.max_bytes} bytes"
        )

    safe_name = sanitize_filename(filename)
    ext = Path(safe_name).suffix.lower()
    expected_mime = _resolve_expected_mime(ext, allow_office=allow_office)
    _check_declared_content_type(ext, expected_mime, declared_content_type)
    dimensions = _validate_magic_and_structure(data, ext, cfg)

    return ValidatedUpload(
        safe_filename=safe_name,
        extension=ext,
        mime_type=expected_mime,
        size_bytes=len(data),
        data=data,
        image_dimensions=dimensions,
    )


@contextmanager
def private_temp_dir(prefix: str = "clinicalgpt_") -> Iterator[Path]:
    """Create a 0o700 temporary directory and log any cleanup failures."""
    tmp_path = Path(tempfile.mkdtemp(prefix=prefix))
    # Owner-only temp dir (CWE-732): prevents other local users from reading staged uploads.
    # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions
    os.chmod(tmp_path, 0o700)
    try:
        yield tmp_path
    finally:
        try:
            shutil.rmtree(tmp_path)
        except OSError as exc:
            logger.error(
                "temp_dir_cleanup_failed",
                extra={"error_type": type(exc).__name__},
            )


def write_private_temp_file(directory: Path, suffix: str, data: bytes) -> Path:
    """Write bytes to a 0o600 file inside directory using validated extension."""
    fd, raw_path = tempfile.mkstemp(dir=directory, suffix=suffix)
    path = Path(raw_path)
    try:
        with os.fdopen(fd, "wb") as handle:
            # The context owns the descriptor even when setting permissions fails.
            os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
            handle.write(data)
    except Exception:
        try:
            path.unlink(missing_ok=True)
        except OSError as unlink_exc:
            logger.error(
                "temp_file_cleanup_failed",
                extra={"error_type": type(unlink_exc).__name__},
            )
        raise
    return path
