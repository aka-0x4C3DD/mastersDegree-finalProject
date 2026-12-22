"""Dispatch uploads to the appropriate file handler."""

import logging
from pathlib import Path

logger = logging.getLogger(__name__)


def process_file(file, model_manager):
    """Load only the selected format's dependencies and reuse the configured model."""
    extension = Path(file.filename).suffix.lower()
    try:
        if extension == '.txt':
            from .text_processor import process_text_file
            return process_text_file(file, model_manager)
        if extension == '.csv':
            from .csv_processor import process_csv_file
            return process_csv_file(file, model_manager)
        if extension == '.json':
            from .json_processor import process_json_file
            return process_json_file(file, model_manager)
        if extension in {'.jpg', '.jpeg', '.png'}:
            from .image_processor import process_image_file
            return process_image_file(file, model_manager)
        if extension == '.pdf':
            from .pdf_processor import process_pdf_file
            return process_pdf_file(file, model_manager)
        return {'error': 'Unsupported file type'}
    except Exception as exc:
        logger.error("File processing failed (%s)", type(exc).__name__)
        return {'error': 'File processing failed'}
