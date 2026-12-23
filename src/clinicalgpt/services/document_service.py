# SPDX-License-Identifier: Apache-2.0
"""Safe document upload processing: magic-byte validation, parsers, pypdfium2/OCR, vision."""

from __future__ import annotations

import asyncio
import importlib.util
import uuid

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
from clinicalgpt.security.clinical_safety import build_safety_banner
from clinicalgpt.security.logging import get_logger
from clinicalgpt.security.uploads import (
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
    ) -> None:
        """Initialize the document ingestion service with config and optional providers."""
        self._config = upload_config
        self._ocr = ocr_provider
        self._vision = vision_provider
        self._terms = term_service
        self._is_remote_mode = is_remote_mode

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
        allow_office = is_office_extra_installed()
        validated = validate_upload(
            filename,
            data,
            config=self._config,
            declared_content_type=declared_content_type,
            allow_office=allow_office,
        )

        ext = validated.extension
        extracted_text = ""
        tables: list[ExtractedTable] = []
        chunks: list[ChunkInfo] = []
        modality: ModalityPrediction | None = None
        warnings: list[str] = []
        ocr_used = False
        page_count: int | None = None
        row_count: int | None = None
        column_count: int | None = None
        headers: list[str] = []

        if ext == ".txt":
            parsed_txt = parse_text_bytes(validated.data, max_chars=self._config.max_text_chars)
            extracted_text = parsed_txt.text
            warnings.extend(parsed_txt.warnings)
            chunks = chunk_text(extracted_text, doc_prefix=rid[:8])

        elif ext == ".csv":
            parsed_csv = parse_csv_bytes(
                validated.data,
                max_rows=self._config.max_csv_rows,
                max_cols=self._config.max_csv_cols,
                max_chars=self._config.max_text_chars,
            )
            extracted_text = parsed_csv.text
            row_count = parsed_csv.row_count
            column_count = parsed_csv.column_count
            headers = parsed_csv.headers
            warnings.extend(parsed_csv.warnings)
            tables.append(
                ExtractedTable(
                    page_number=1,
                    headers=headers,
                    rows=parsed_csv.rows[:50],
                    requires_numeric_verification=False,
                )
            )
            chunks = chunk_text(extracted_text, doc_prefix=rid[:8])

        elif ext == ".json":
            parsed_json = parse_json_bytes(
                validated.data,
                max_depth=self._config.max_json_depth,
                max_chars=self._config.max_text_chars,
            )
            extracted_text = parsed_json.text
            warnings.extend(parsed_json.warnings)
            chunks = chunk_text(extracted_text, doc_prefix=rid[:8])

        elif ext == ".pdf":
            pages = await self._ocr.extract_pdf(
                validated.data,
                max_pages=self._config.max_pdf_pages,
                dpi=self._config.max_pdf_dpi,
            )
            page_count = len(pages) if pages else None
            page_texts: list[str] = []
            for page in pages:
                if page.ocr_used:
                    ocr_used = True
                warnings.extend(page.warnings)
                tables.extend(page.tables)
                if page.text.strip():
                    page_texts.append(f"[Page {page.page_number}]\n{page.text.strip()}")
                    chunks.extend(
                        chunk_text(
                            page.text,
                            page_number=page.page_number,
                            doc_prefix=rid[:8],
                        )
                    )
            extracted_text = "\n\n".join(page_texts)[: self._config.max_text_chars]

        elif ext in {".png", ".jpg", ".jpeg"}:
            if self._vision is not None:
                try:
                    modality = await self._vision.classify_modality(validated.data)
                except ProviderNotReadyError:
                    logger.info("optional_vision_unavailable")
                    warnings.append(
                        "Image modality classification unavailable "
                        "(optional [local-torch] extra not installed)."
                    )
            ocr_page = await self._ocr.ocr_image(validated.data, page_number=1)
            extracted_text = ocr_page.text[: self._config.max_text_chars]
            ocr_used = ocr_page.ocr_used
            tables.extend(ocr_page.tables)
            warnings.extend(ocr_page.warnings)
            if extracted_text:
                chunks = chunk_text(extracted_text, page_number=1, doc_prefix=rid[:8])

        else:  # validate_upload only admits Office files when the extra is installed.
            raw_md = await asyncio.to_thread(_convert_office_with_docling_sync, validated.data, ext)
            extracted_text = raw_md[: self._config.max_text_chars]
            chunks = chunk_text(extracted_text, doc_prefix=rid[:8])

        medical_terms = []
        if self._terms is not None and extracted_text.strip():
            try:
                medical_terms = await self._terms.extract_entities(extracted_text[:8000])
            except ProviderNotReadyError:
                logger.info("optional_bioner_unavailable")
                warnings.append(
                    "Medical term extraction unavailable "
                    "(optional [local-torch] extra not installed)."
                )

        # Preserve deduplicated warnings in order
        unique_warnings = list(dict.fromkeys(w for w in warnings if w))
        safety = build_safety_banner(
            extracted_text[:2000],
            ocr_used=ocr_used,
            is_remote_mode=self._is_remote_mode,
        )
        metadata = DocumentMetadata(
            file_name=validated.safe_filename,
            mime_type=validated.mime_type,
            size_bytes=validated.size_bytes,
            page_count=page_count,
            dimensions=validated.image_dimensions,
            row_count=row_count,
            column_count=column_count,
            headers=headers,
            ocr_used=ocr_used,
            warnings=unique_warnings,
        )
        return DocumentAnalysisResponse(
            request_id=rid,
            metadata=metadata,
            extracted_text=extracted_text,
            tables=tables,
            chunks=chunks,
            modality=modality,
            medical_terms=medical_terms,
            safety=safety,
        )
