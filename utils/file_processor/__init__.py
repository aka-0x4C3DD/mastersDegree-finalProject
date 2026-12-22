"""Public entry points for the file-processing package."""

from .medical_terms import detect_medical_terms
from .processor import process_file

__all__ = ["detect_medical_terms", "process_file"]
