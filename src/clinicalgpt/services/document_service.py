# SPDX-License-Identifier: Apache-2.0
"""Safe document upload processing: magic-byte validation, parsers, pypdfium2/OCR, vision."""

from __future__ import annotations

import asyncio
import importlib.util
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

from clinicalgpt.config.settings import UploadConfig
from clinicalgpt.providers.base import (
    DocumentOCRProvider,
    MedicalVisionProvider,
    ProviderNotReadyError,
)
from clinicalgpt.schemas.documents import (
    ChunkInfo,
    DocumentAnalysisResponse,
    DocumentMetadata,
    ExtractedTable,
    ModalityPrediction,
)
from clinicalgpt.schemas.medical_terms import MedicalEntity
from clinicalgpt.security.clinical_safety import build_safety_banner, detect_obvious_phi_markers
from clinicalgpt.security.logging import get_logger
from clinicalgpt.security.uploads import (
    UploadValidationError,
    ValidatedUpload,
    private_temp_dir,
    validate_upload,
    write_private_temp_file,
)
from clinicalgpt.services.parsers import (
    parse_csv_bytes,
    parse_json_bytes,
    parse_text_bytes,
)
from clinicalgpt.services.retrieval.chunking import chunk_text
from clinicalgpt.services.term_service import TermService

logger = get_logger("services.document")


def is_office_extra_installed() -> bool:
    """Return True if optional [office] dependency (docling) is installed."""
    return importlib.util.find_spec("docling") is not None


def _convert_office_with_docling_sync(data: bytes, extension: str) -> str:
    """Convert DOCX/PPTX/XLSX safely inside a 0o700 private temp dir via optional docling."""
    from docling.document_converter import DocumentConverter

    with private_temp_dir(prefix="clinicalgpt_office_") as tmp_dir:
        tmp_file = write_private_temp_file(tmp_dir, extension, data)
        converter = DocumentConverter()
        result = converter.convert(str(tmp_file))
        return str(result.document.export_to_markdown())


@dataclass
class _ExtractedContent:
    """Intermediate document extraction output aggregated before safety/metadata assembly."""

    text: str = ""
    tables: list[ExtractedTable] = field(default_factory=list)
    chunks: list[ChunkInfo] = field(default_factory=list)
    modality: ModalityPrediction | None = None
    warnings: list[str] = field(default_factory=list)
    ocr_used: bool = False
    page_count: int | None = None
    row_count: int | None = None
    column_count: int | None = None
    headers: list[str] = field(default_factory=list)


class DocumentService:
    """Orchestrates validated upload ingestion across parsers, OCR, vision, and BioNER."""

    def __init__(
        self,
        *,
        upload_config: UploadConfig,
        ocr_provider: DocumentOCRProvider,
        vision_provider: MedicalVisionProvider | None = None,
        term_service: TermService | None = None,
        is_remote_mode: bool = False,
        showcase_mode: bool = False,
    ) -> None:
        """Initialize the document ingestion service with config and optional providers."""
        self._config = upload_config
        self._ocr = ocr_provider
        self._vision = vision_provider
        self._terms = term_service
        self._is_remote_mode = is_remote_mode
        self._showcase_mode = showcase_mode

    def _ingest_txt(self, data: bytes, doc_prefix: str) -> _ExtractedContent:
        """Parse UTF-8 plain text bytes into bounded text and chunks."""
        parsed = parse_text_bytes(data, max_chars=self._config.max_text_chars)
        return _ExtractedContent(
            text=parsed.text,
            chunks=chunk_text(parsed.text, doc_prefix=doc_prefix),
            warnings=list(parsed.warnings),
        )

    def _ingest_csv(self, data: bytes, doc_prefix: str) -> _ExtractedContent:
        """Parse bounded CSV bytes into preview text, table metadata, and chunks."""
        parsed = parse_csv_bytes(
            data,
            max_rows=self._config.max_csv_rows,
            max_cols=self._config.max_csv_cols,
            max_chars=self._config.max_text_chars,
        )
        table = ExtractedTable(
            page_number=1,
            headers=parsed.headers,
            rows=parsed.rows[:50],
            requires_numeric_verification=False,
        )
        return _ExtractedContent(
            text=parsed.text,
            tables=[table],
            chunks=chunk_text(parsed.text, doc_prefix=doc_prefix),
            warnings=list(parsed.warnings),
            row_count=parsed.row_count,
            column_count=parsed.column_count,
            headers=parsed.headers,
        )

    def _ingest_json(self, data: bytes, doc_prefix: str) -> _ExtractedContent:
        """Parse bounded JSON bytes into formatted preview text and chunks."""
        parsed = parse_json_bytes(
            data,
            max_depth=self._config.max_json_depth,
            max_chars=self._config.max_text_chars,
        )
        return _ExtractedContent(
            text=parsed.text,
            chunks=chunk_text(parsed.text, doc_prefix=doc_prefix),
            warnings=list(parsed.warnings),
        )

    async def _ingest_pdf(self, data: bytes, doc_prefix: str) -> _ExtractedContent:
        """Extract PDF page text, tables, OCR warnings, and per-page chunks."""
        pages = await self._ocr.extract_pdf(
            data,
            max_pages=self._config.max_pdf_pages,
            dpi=self._config.max_pdf_dpi,
        )
        content = _ExtractedContent(page_count=len(pages) if pages else None)
        page_texts: list[str] = []
        for page in pages:
            if page.ocr_used:
                content.ocr_used = True
            content.warnings.extend(page.warnings)
            content.tables.extend(page.tables)
            if page.text.strip():
                page_texts.append(f"[Page {page.page_number}]\n{page.text.strip()}")
                content.chunks.extend(
                    chunk_text(page.text, page_number=page.page_number, doc_prefix=doc_prefix)
                )
        content.text = "\n\n".join(page_texts)[: self._config.max_text_chars]
        return content

    async def _ingest_image(self, data: bytes, doc_prefix: str) -> _ExtractedContent:
        """Classify medical image modality when available and run OCR."""
        content = _ExtractedContent()
        if self._vision is not None:
            try:
                content.modality = await self._vision.classify_modality(data)
            except ProviderNotReadyError:
                logger.info("optional_vision_unavailable")
                content.warnings.append(
                    "Image modality classification unavailable "
                    "(optional [local-torch] extra not installed)."
                )
        ocr_page = await self._ocr.ocr_image(data, page_number=1)
        content.text = ocr_page.text[: self._config.max_text_chars]
        content.ocr_used = ocr_page.ocr_used
        content.tables.extend(ocr_page.tables)
        content.warnings.extend(ocr_page.warnings)
        if content.text:
            content.chunks = chunk_text(content.text, page_number=1, doc_prefix=doc_prefix)
        return content

    async def _ingest_office(
        self,
        data: bytes,
        extension: str,
        doc_prefix: str,
    ) -> _ExtractedContent:
        """Convert validated Office documents in a private directory via optional docling."""
        raw_md = await asyncio.to_thread(_convert_office_with_docling_sync, data, extension)
        text = raw_md[: self._config.max_text_chars]
        return _ExtractedContent(
            text=text,
            chunks=chunk_text(text, doc_prefix=doc_prefix),
        )

    async def _ingest_by_extension(
        self,
        extension: str,
        data: bytes,
        doc_prefix: str,
    ) -> _ExtractedContent:
        """Dispatch validated upload bytes to the extension-specific ingestion helper."""
        sync_handlers: dict[str, Callable[[bytes, str], _ExtractedContent]] = {
            ".txt": self._ingest_txt,
            ".csv": self._ingest_csv,
            ".json": self._ingest_json,
        }
        sync_handler = sync_handlers.get(extension)
        if sync_handler is not None:
            return sync_handler(data, doc_prefix)
        if extension == ".pdf":
            return await self._ingest_pdf(data, doc_prefix)
        if extension in {".png", ".jpg", ".jpeg"}:
            return await self._ingest_image(data, doc_prefix)
        return await self._ingest_office(data, extension, doc_prefix)

    async def _extract_terms_safely(
        self,
        extracted_text: str,
        warnings: list[str],
    ) -> list[MedicalEntity]:
        """Extract medical entities when BioNER is configured, logging graceful degradation."""
        if self._terms is None or not extracted_text.strip():
            return []
        try:
            return await self._terms.extract_entities(extracted_text[:8000])
        except ProviderNotReadyError:
            logger.info("optional_bioner_unavailable")
            warnings.append(
                "Medical term extraction unavailable (optional [local-torch] extra not installed)."
            )
            return []

    def _build_upload_metadata(
        self,
        validated: ValidatedUpload,
        content: _ExtractedContent,
        unique_warnings: list[str],
    ) -> DocumentMetadata:
        """Assemble DocumentMetadata from validated upload headers and parsed content."""
        return DocumentMetadata(
            file_name=validated.safe_filename,
            mime_type=validated.mime_type,
            size_bytes=validated.size_bytes,
            page_count=content.page_count,
            dimensions=validated.image_dimensions,
            row_count=content.row_count,
            column_count=content.column_count,
            headers=content.headers,
            ocr_used=content.ocr_used,
            warnings=unique_warnings,
        )

    async def process_upload(
        self,
        *,
        filename: str,
        data: bytes,
        declared_content_type: str | None = None,
        request_id: str | None = None,
    ) -> DocumentAnalysisResponse:
        """Validate, parse, OCR, classify, and analyze an uploaded document or image."""
        rid = request_id or uuid.uuid4().hex
        validated = validate_upload(
            filename,
            data,
            config=self._config,
            declared_content_type=declared_content_type,
            allow_office=is_office_extra_installed(),
        )
        content = await self._ingest_by_extension(validated.extension, validated.data, rid[:8])
        if self._showcase_mode and detect_obvious_phi_markers(content.text):
            raise UploadValidationError(
                "Real patient identifiers (PHI) are prohibited in showcase mode; "
                "use synthetic data only."
            )
        medical_terms = await self._extract_terms_safely(content.text, content.warnings)

        # Preserve deduplicated warnings in order
        unique_warnings = list(dict.fromkeys(w for w in content.warnings if w))
        safety = build_safety_banner(
            content.text[:2000],
            ocr_used=content.ocr_used,
            is_remote_mode=self._is_remote_mode,
        )
        metadata = self._build_upload_metadata(validated, content, unique_warnings)
        return DocumentAnalysisResponse(
            request_id=rid,
            metadata=metadata,
            extracted_text=content.text,
            tables=content.tables,
            chunks=content.chunks,
            modality=content.modality,
            medical_terms=medical_terms,
            safety=safety,
        )
