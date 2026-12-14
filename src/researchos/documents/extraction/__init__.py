"""PDF extraction engine: parser-independent contract and pypdf implementation.

The engine is synchronous and infrastructure-free (no database, storage,
status changes, HTTP or FastAPI involvement). It is not wired into any
upload or processing workflow yet; orchestration comes in a later task.
"""

from .base import PdfExtractor
from .dto import (
    ExtractedDocumentDTO,
    ExtractedPageDTO,
    ExtractionWarningCode,
    ExtractionWarningDTO,
)
from .exceptions import (
    EncryptedPdfError,
    InvalidPdfError,
    PdfExtractionError,
    PdfReadError,
)
from .pypdf_extractor import PARSER_NAME, PypdfExtractor

__all__ = [
    "PARSER_NAME",
    "EncryptedPdfError",
    "ExtractionWarningCode",
    "ExtractionWarningDTO",
    "ExtractedDocumentDTO",
    "ExtractedPageDTO",
    "InvalidPdfError",
    "PdfExtractionError",
    "PdfExtractor",
    "PdfReadError",
    "PypdfExtractor",
]
