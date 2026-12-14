"""Public API request/response schemas for the documents module.

These Pydantic models form the HTTP contract of the document API. They are
deliberately separate from ORM models: ``storage_key``, ``processing_token``,
``lease_expires_at`` and ``error_message`` are intentionally absent —
physical storage details, internal ownership data and raw error text may
contain internal implementation details, while ``error_code`` exposes only
a stable, safe classification of failures.
"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from researchos.documents.models import DocumentStatus


class DocumentResponse(BaseModel):
    """Single document as returned by the public API.

    ``status`` semantics (client-facing):

    - ``uploaded``: accepted and stored, not yet queued for processing;
    - ``pending``: waiting for a worker to claim it for processing;
    - ``processing``: currently owned by a worker attempt;
    - ``completed``: the latest processing attempt completed successfully;
    - ``failed``: the latest attempt failed or exhausted its retries.

    A ``failed`` status describes only the *latest* attempt; the document may
    still have historical successful extraction results, which remain
    retrievable via the extraction endpoints regardless of this status.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    paper_id: int
    original_filename: str
    mime_type: str
    file_size_bytes: int
    sha256_checksum: str
    status: DocumentStatus
    attempts: int
    error_code: str | None = None
    created_at: datetime
    updated_at: datetime


class DocumentListResponse(BaseModel):
    """Pagination envelope for document listings."""

    items: list[DocumentResponse]
    total: int
    page: int
    per_page: int


class ExtractionPageResponse(BaseModel):
    """Text extracted from a single PDF page.

    Mirrors the persisted ``pages`` JSON structure exactly: empty pages are
    kept with an empty ``text`` string, never dropped.
    """

    model_config = ConfigDict(from_attributes=True)

    page_number: int
    text: str


class ExtractionWarningResponse(BaseModel):
    """A structured, non-fatal extraction warning.

    Mirrors the persisted ``warnings`` JSON structure exactly.
    """

    model_config = ConfigDict(from_attributes=True)

    code: str
    message: str
    page_number: int | None = None


class ExtractionResultResponse(BaseModel):
    """One successful extraction run with its full page-level content.

    Field names map 1:1 onto the ``ExtractionResult`` columns (and the
    extraction DTO): ``pages`` preserves the stored order and page numbers,
    ``extracted_metadata`` keeps JSON-safe string-or-null values, and
    ``warnings`` is never discarded. Internal storage details are absent by
    construction.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    document_id: int
    parser_name: str
    parser_version: str
    run_at: datetime
    page_count: int
    extracted_metadata: dict[str, str | None]
    pages: list[ExtractionPageResponse]
    warnings: list[ExtractionWarningResponse]


class ExtractionHistoryItemResponse(BaseModel):
    """Compact run metadata for one historical extraction.

    Page-level content is deliberately omitted to keep the history response
    small; ``id`` is the stable identifier for retrieving the full result via
    ``GET /api/v1/documents/{document_id}/extractions/{extraction_id}``.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    document_id: int
    parser_name: str
    parser_version: str
    run_at: datetime
    page_count: int


class ExtractionHistoryResponse(BaseModel):
    """All successful extraction runs of one document, newest first.

    No pagination: extraction runs are append-only and each document
    typically has only a handful of them (one per successful run or
    reprocessing), so the full compact list is returned.
    """

    items: list[ExtractionHistoryItemResponse]
    total: int


class LatestExtractionResponse(BaseModel):
    """Latest-extraction envelope with an explicit availability flag.

    ``available`` is ``false`` when no successful extraction exists for the
    document yet (for example while it is still ``pending``/``processing``,
    or when every attempt so far failed); ``extraction`` is then ``null``.
    """

    available: bool
    extraction: ExtractionResultResponse | None = None
