"""Document processing coordination: extraction persistence workflow.

This package contains the service that coordinates Document -> storage ->
extractor -> ExtractionResult -> status transitions for a single run. It is
invoked by a future processing worker; nothing triggers it automatically
after upload yet.
"""

from .exceptions import (
    DocumentNotFoundError,
    DocumentProcessingError,
    DocumentStateConflictError,
    ExtractionFailedError,
    InvalidDocumentStatusError,
    ProcessingErrorCode,
)
from .service import DocumentProcessingService

__all__ = [
    "DocumentNotFoundError",
    "DocumentProcessingError",
    "DocumentProcessingService",
    "DocumentStateConflictError",
    "ExtractionFailedError",
    "InvalidDocumentStatusError",
    "ProcessingErrorCode",
]
