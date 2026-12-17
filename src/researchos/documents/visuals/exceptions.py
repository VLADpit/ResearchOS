"""Stable error codes and typed exceptions for Visual Assets extraction.

Only stable codes and generic messages cross module/API boundaries: upstream
library exception text (pypdf, Pillow) may contain internal details and is
never persisted or surfaced directly (AGENTS.md §5/§8 discipline).

Two failure classes are distinguished:

- **Fatal, run-level** (:class:`VisualExtractionFailedError`): the document
  source or the storage backend failed, so no assets can be produced at all.
  The run moves to ``failed`` with a stable ``error_code``. PDF-parsing errors
  reuse the existing ``documents.extraction`` exception types.
- **Per-item, controllable** (:class:`VisualAssetError`): one image could not
  be normalized. The item becomes a run-level warning; the rest of the run
  continues and can still complete successfully.
"""

from enum import StrEnum

from ..extraction import EncryptedPdfError, InvalidPdfError, PdfReadError  # noqa: F401


class AssetFailureCode(StrEnum):
    """Stable codes for per-item failures (image normalization, region rendering).

    Each code becomes a run-level warning entry; none of them fails the run.
    """

    SOURCE_TOO_LARGE = "source_too_large"
    UNSUPPORTED_FORMAT = "unsupported_format"
    CORRUPTED_IMAGE = "corrupted_image"
    IMAGE_DIMENSION_LIMIT = "image_dimension_limit"
    PIXEL_LIMIT_EXCEEDED = "pixel_limit_exceeded"
    DECOMPRESSION_BOMB = "decompression_bomb"
    NORMALIZED_TOO_LARGE = "normalized_too_large"
    # Task 07.4-V3: per-region rendering failures (partial, never fatal).
    REGION_BBOX_INVALID = "region_bbox_invalid"
    REGION_RENDER_FAILED = "region_render_failed"
    REGION_RENDER_LIMITS_EXCEEDED = "region_render_limits_exceeded"
    REGION_OUTPUT_TOO_LARGE = "region_output_too_large"


class RunErrorCode(StrEnum):
    """Stable error codes persisted in ``visual_extraction_runs.error_code``.

    Mirrors the ``documents.processing`` error vocabulary so future API error
    mapping stays uniform.
    """

    PDF_INVALID = "pdf_invalid"
    PDF_ENCRYPTED = "pdf_encrypted"
    PDF_READ_FAILED = "pdf_read_failed"
    # Task 07.4-V3: the PDF could not be opened by the rendering engine.
    PDF_RENDER_FAILED = "pdf_render_failed"
    STORAGE_OBJECT_MISSING = "storage_object_missing"
    STORAGE_CHECKSUM_MISMATCH = "storage_checksum_mismatch"
    STORAGE_ERROR = "storage_error"
    VISUAL_EXTRACTION_UNEXPECTED = "visual_extraction_unexpected"
    # Task 07.4-V6 (worker): the run's frozen extractor identity cannot be
    # resolved in the current build (exact name/version mismatch or an
    # unparseable engine-params snapshot) — non-retryable.
    EXTRACTOR_UNAVAILABLE = "extractor_unavailable"
    # Task 07.4-V6 (worker): an attempt was abandoned by lease expiry or
    # graceful shutdown and the attempts budget is exhausted — terminal.
    VISUAL_INTERRUPTED = "visual_interrupted"


class VisualExtractionError(Exception):
    """Base class for all visual extraction domain errors."""


class VisualDocumentNotFoundError(VisualExtractionError):
    """Raised when the target document does not exist."""


class VisualSourceExtractionMismatchError(VisualExtractionError):
    """Raised when the source extraction does not belong to the document."""


class VisualRunConflictError(VisualExtractionError):
    """Raised when the run cannot be claimed or ownership was lost mid-run."""


class VisualExtractionFailedError(VisualExtractionError):
    """Fatal run failure; ``error_code`` is a stable :class:`RunErrorCode`."""

    def __init__(self, error_code: RunErrorCode, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code


class VisualAssetError(VisualExtractionError):
    """Controllable per-image failure; ``failure_code`` is an
    :class:`AssetFailureCode`."""

    def __init__(self, failure_code: AssetFailureCode) -> None:
        super().__init__(failure_code.value)
        self.failure_code = failure_code
