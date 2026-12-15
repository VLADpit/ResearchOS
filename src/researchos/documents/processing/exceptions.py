"""Controlled exceptions of the document processing service.

Like the ingestion service, these exceptions are independent of FastAPI:
mapping them to HTTP status codes is the API layer's responsibility. The
:class:`ProcessingErrorCode` values are stable, machine-readable strings
persisted in ``documents.error_code`` and must never be renamed once
released.
"""

from enum import StrEnum


class ProcessingErrorCode(StrEnum):
    """Stable failure codes persisted on ``Document.error_code``."""

    #: The content-addressed storage object does not exist.
    STORAGE_OBJECT_MISSING = "storage_object_missing"
    #: The stored object failed checksum verification.
    STORAGE_CHECKSUM_MISMATCH = "storage_checksum_mismatch"
    #: A generic storage backend failure.
    STORAGE_ERROR = "storage_error"
    #: The content is not a readable PDF document at all.
    PDF_INVALID = "pdf_invalid"
    #: The PDF is encrypted; decryption is never attempted.
    PDF_ENCRYPTED = "pdf_encrypted"
    #: The PDF structure could not be parsed.
    PDF_READ_FAILED = "pdf_read_failed"
    #: A generic extraction engine failure.
    PDF_EXTRACTION_FAILED = "pdf_extraction_failed"
    #: An unexpected non-engine error during storage read or extraction.
    EXTRACTION_UNEXPECTED = "extraction_unexpected"
    #: A processing attempt was abandoned: its lease expired after the retry
    #: budget was exhausted, or the worker was interrupted during shutdown.
    PROCESSING_INTERRUPTED = "processing_interrupted"
    #: The automatic structuring stage failed over an already-extracted
    #: document. The successful extraction artifact stays persisted; only the
    #: structuring outcome is lost. The heuristic segmentation is
    #: deterministic, so this code is deliberately not retryable.
    STRUCTURING_FAILED = "structuring_failed"


class DocumentProcessingError(Exception):
    """Base class for all document processing service errors."""


class DocumentNotFoundError(DocumentProcessingError):
    """Raised when the requested document id does not exist."""


class InvalidDocumentStatusError(DocumentProcessingError):
    """Raised when the document's current status cannot be processed.

    Only ``processing`` (the worker-claimed state) and ``completed``
    (explicit reprocessing) are accepted; claiming ``pending`` documents is
    the future worker's responsibility.
    """


class DocumentStateConflictError(DocumentProcessingError):
    """Raised when processing ownership cannot be held exclusively.

    Raised either at claim time (another attempt already owns the document,
    detected by the conditional ``processing_token IS NULL`` UPDATE) or at
    final persistence time (the attempt's token was stolen or replaced
    during extraction). In the latter case the whole transaction, including
    the ExtractionResult insert, is rolled back.
    """


class ExtractionFailedError(DocumentProcessingError):
    """Raised when a processing run failed and the failure was handled.

    The failed status and safe error fields were recorded on the Document
    (unless the database itself was unavailable, in which case this error
    still propagates with the recording failure attached as context).

    Attributes:
        error_code: Stable :class:`ProcessingErrorCode` value persisted on
            ``Document.error_code``.
    """

    def __init__(self, error_code: str, message: str) -> None:
        self.error_code = error_code
        super().__init__(message)
