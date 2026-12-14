"""Public API request/response schemas for the documents module.

These Pydantic models form the HTTP contract of the document API. They are
deliberately separate from ORM models: ``storage_key`` and ``error_message``
are intentionally absent — physical storage details and raw error text may
contain internal implementation details, while ``error_code`` exposes only
a stable, safe classification of failures.
"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from researchos.documents.models import DocumentStatus


class DocumentResponse(BaseModel):
    """Single document as returned by the public API."""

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
