# SPDX-License-Identifier: Apache-2.0
"""Security tests for upload validation, decompression guards, and private temp cleanup."""

from __future__ import annotations

import io
import stat

import pytest
from PIL import Image

from clinicalgpt.config.settings import UploadConfig
from clinicalgpt.security.uploads import (
    UploadValidationError,
    private_temp_dir,
    sanitize_filename,
    validate_upload,
    write_private_temp_file,
)


def _png_bytes(width: int = 16, height: int = 16) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color=(20, 40, 60)).save(buf, format="PNG")
    return buf.getvalue()


def test_accepts_valid_pdf_png_json_and_sanitizes_name() -> None:
    pdf = validate_upload("../../lab report (1).pdf", b"%PDF-1.7\n%ok\n")
    assert pdf.mime_type == "application/pdf"
    assert "/" not in pdf.safe_filename
    assert ".." not in pdf.safe_filename

    png = validate_upload("xray.png", _png_bytes(32, 24))
    assert png.image_dimensions == (32, 24)

    js = validate_upload("labs.json", b'{"hemoglobin": 13.5}')
    assert js.mime_type == "application/json"


def test_rejects_spoofed_extensions_and_unsupported_types() -> None:
    with pytest.raises(UploadValidationError, match="PDF magic"):
        validate_upload("evil.pdf", b"not a pdf at all")
    with pytest.raises(UploadValidationError, match="PNG magic"):
        validate_upload("fake.png", b"MZ\x90\x00binary")
    with pytest.raises(UploadValidationError, match="JPEG magic"):
        validate_upload("fake.jpg", _png_bytes())
    with pytest.raises(UploadValidationError, match="Unsupported file extension"):
        validate_upload("payload.exe", b"MZ\x90\x00")


def test_enforces_size_pixel_and_json_depth_limits() -> None:
    cfg = UploadConfig(max_bytes=1024, max_image_pixels=10_000, max_json_depth=4)
    with pytest.raises(UploadValidationError, match="exceeds maximum"):
        validate_upload("big.txt", b"a" * 2048, config=cfg)

    with pytest.raises(UploadValidationError, match=r"exceeds cap|decompression bomb"):
        validate_upload("huge.png", _png_bytes(120, 120), config=cfg)

    deep_json = b'{"a":' * 10 + b"1" + b"}" * 10
    with pytest.raises(UploadValidationError, match="nesting exceeds"):
        validate_upload("deep.json", deep_json, config=cfg)


def test_private_temp_dir_permissions_and_cleanup() -> None:
    captured_dir = None
    captured_file = None
    with private_temp_dir() as tmp:
        captured_dir = tmp
        assert stat.S_IMODE(tmp.stat().st_mode) == 0o700
        captured_file = write_private_temp_file(tmp, ".txt", b"sensitive")
        assert stat.S_IMODE(captured_file.stat().st_mode) == 0o600
        assert captured_file.read_bytes() == b"sensitive"

    assert captured_dir is not None and not captured_dir.exists()
    assert captured_file is not None and not captured_file.exists()


def test_private_temp_dir_cleans_up_on_exception() -> None:
    captured_dir = None
    captured_file = None
    with pytest.raises(RuntimeError, match="boom"), private_temp_dir() as tmp:
        captured_dir = tmp
        captured_file = write_private_temp_file(tmp, ".pdf", b"%PDF-1.7")
        raise RuntimeError("boom")

    assert captured_dir is not None and not captured_dir.exists()
    assert captured_file is not None and not captured_file.exists()


def test_rejects_mismatched_content_type_and_corrupt_image() -> None:
    with pytest.raises(UploadValidationError, match="Content-Type"):
        validate_upload("note.txt", b"hello", declared_content_type="application/pdf")
    with pytest.raises(UploadValidationError, match="could not be verified"):
        validate_upload("broken.png", b"\x89PNG\r\n\x1a\ncorrupt-payload")
    with pytest.raises(UploadValidationError, match="empty"):
        validate_upload("empty.txt", b"")


def test_sanitize_filename_strips_traversal() -> None:
    assert sanitize_filename("../../../etc/passwd") == "passwd"
    assert sanitize_filename("...") == "upload"
