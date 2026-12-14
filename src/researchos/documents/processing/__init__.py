"""Document processing coordination: extraction persistence workflow.

This package contains the service that coordinates Document -> storage ->
extractor -> ExtractionResult -> status transitions for a single run, and
the persistent PostgreSQL-backed worker (:mod:`researchos.documents.processing.
worker`) that claims ``pending`` documents and invokes the service
automatically. The worker is started by the application lifespan only when
``WORKER_ENABLED`` is set; importing this package does not start anything.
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
