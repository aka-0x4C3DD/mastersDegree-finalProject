# SPDX-License-Identifier: Apache-2.0
"""Security tests for upload validation, decompression guards, and private temp cleanup."""

from __future__ import annotations

import io
import os
import stat
import sys
import zipfile
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from clinicalgpt.config.settings import UploadConfig
from clinicalgpt.security.uploads import (
    UploadValidationError,
    _validate_office_zip,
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


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("notes.txt", b"\x00"),
        ("notes.txt", b"a" * 5000 + b"\x00"),
        ("table.csv", b"\xff"),
        ("value.json", b"\xff"),
        ("value.json", b'{"a":'),
        ("nested.json", b"[" * 3000 + b"0" + b"]" * 3000),
        ("oversized.json", b"9" * 5000),
        ("report.tif", b"II*\x00"),
        ("report.tiff", b"MM\x00*"),
    ],
)
def test_unsupported_uploads_return_a_client_error(
    api_client: TestClient, name: str, data: bytes
) -> None:
    response = api_client.post(
        "/api/v1/documents", files={"file": (name, data, "application/octet-stream")}
    )
    assert response.status_code == 400


def test_jpeg_alias_depth_boundary_and_corrupt_dimensions(monkeypatch: pytest.MonkeyPatch) -> None:
    buf = io.BytesIO()
    Image.new("RGB", (24, 30)).save(buf, format="JPEG")
    assert validate_upload(
        "note.JPEG", buf.getvalue(), declared_content_type="image/jpg"
    ).image_dimensions == (24, 30)
    assert validate_upload("array.json", b"[1,2]", config=UploadConfig(max_json_depth=1))
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 10)
    with pytest.raises(UploadValidationError, match="decompression bomb"):
        validate_upload("note.jpg", buf.getvalue())
    with patch.object(Image, "open") as opened:
        opened.return_value.__enter__.return_value.size = (0, 12)
        with pytest.raises(UploadValidationError, match="dimensions"):
            validate_upload("note.jpg", buf.getvalue())


def _office_zip(member: str, content: bytes = b"<doc />") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr(member, content)
    return buf.getvalue()


@pytest.mark.parametrize(
    ("extension", "member"),
    [
        ("docx", "word/document.xml"),
        ("xlsx", "xl/workbook.xml"),
        ("pptx", "ppt/presentation.xml"),
    ],
)
async def test_office_preflight_and_private_conversion(
    extension: str, member: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clinicalgpt.providers.mocks import MockDocumentOCRProvider
    from clinicalgpt.services.document_service import DocumentService

    service = DocumentService(upload_config=UploadConfig(), ocr_provider=MockDocumentOCRProvider())
    data = _office_zip(member)
    name = f"notes.{extension}"
    monkeypatch.setitem(sys.modules, "docling", None)
    with pytest.raises(UploadValidationError, match="office"):
        await service.process_upload(filename=name, data=data)
    converter = Mock()
    paths = []

    def convert(filename: str) -> Mock:
        file = Path(filename)
        paths.append(file)
        assert file.suffix == f".{extension}" and file.read_bytes() == data
        assert stat.S_IMODE(file.stat().st_mode) == 0o600
        result = Mock()
        result.document.export_to_markdown.return_value = "Study results"
        return result

    converter.return_value.convert.side_effect = convert
    monkeypatch.setitem(
        sys.modules, "docling", SimpleNamespace(__spec__=ModuleSpec("docling", None))
    )
    monkeypatch.setitem(
        sys.modules, "docling.document_converter", SimpleNamespace(DocumentConverter=converter)
    )
    document = await service.process_upload(filename=name, data=data)
    assert document.extracted_text == "Study results" and document.chunks
    assert not paths[0].parent.exists()


def test_office_archive_rejects_wrong_container_and_enforces_decompressed_cap() -> None:
    for payload, reason in [
        (b"wrong", "magic bytes"),
        (b"PK\x03\x04broken", "Corrupted"),
        (_office_zip("xl/workbook.xml"), "structure"),
        (_office_zip("word/document.xml", b"x" * 11000), "uncompressed"),
    ]:
        with pytest.raises(UploadValidationError, match=reason):
            validate_upload(
                "notes.docx", payload, config=UploadConfig(max_bytes=1024), allow_office=True
            )


@pytest.mark.parametrize("unlink_fails", [True, False])
def test_write_failure_closes_file_and_preserves_original_error(
    tmp_path: Path,
    unlink_fails: bool,
) -> None:
    from contextlib import nullcontext

    descriptors = []
    original_fdopen = os.fdopen

    def capture(fd: int, mode: str) -> Any:
        descriptors.append(fd)
        return original_fdopen(fd, mode)

    with (
        patch("os.fdopen", side_effect=capture),
        patch("os.chmod", side_effect=PermissionError("permission denied")),
        patch.object(Path, "unlink", side_effect=OSError("busy"))
        if unlink_fails
        else nullcontext(),
        patch("clinicalgpt.security.uploads.logger.error") as log,
        pytest.raises(PermissionError, match="permission denied"),
    ):
        write_private_temp_file(tmp_path, ".txt", b"synthetic")
    assert log.called == unlink_fails
    assert bool(list(tmp_path.iterdir())) == unlink_fails
    assert len(descriptors) == 1
    with pytest.raises(OSError):
        os.fstat(descriptors[0])


def test_cleanup_failure_is_logged_without_path(tmp_path: Path) -> None:
    with (
        patch("tempfile.mkdtemp", return_value=str(tmp_path)),
        patch("shutil.rmtree", side_effect=OSError("busy")),
        patch("clinicalgpt.security.uploads.logger.error") as log,
        private_temp_dir(),
    ):
        pass
    log.assert_called_once_with("temp_dir_cleanup_failed", extra={"error_type": "OSError"})


def test_office_zip_rejects_excess_entries_and_zipslip_paths() -> None:
    many_buf = io.BytesIO()
    with zipfile.ZipFile(many_buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", "<w:document/>")
    with pytest.raises(UploadValidationError, match="entry count"):
        _validate_office_zip(many_buf.getvalue(), ".docx", 1024 * 1024, max_entries=1)

    slip_buf = io.BytesIO()
    with zipfile.ZipFile(slip_buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/../evil.xml", "<evil/>")
    with pytest.raises(UploadValidationError, match="unsafe member path"):
        _validate_office_zip(slip_buf.getvalue(), ".docx", 1024 * 1024)
