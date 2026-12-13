"""Public API request/response schemas for the papers module.

These Pydantic models form the HTTP contract of the Paper Discovery API.
They are deliberately separate from internal DTOs (``papers.dto``) and ORM
models (``papers.models``): SQLAlchemy objects must never be exposed as
API responses and ``raw_metadata`` must never appear in public payloads.
"""

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

# Mirrors PaperService._MAX_PER_PAGE; the service re-validates as a second
# layer of protection.
_MAX_PER_PAGE = 100


class AuthorSchema(BaseModel):
    """Public author representation.

    The persistence layer stores author identifiers under ``external_id``;
    the public API exposes them as ``author_id``. ``validation_alias`` maps
    the stored key to the public field during deserialization without
    changing the database model or provider normalization.
    """

    name: str | None = None
    author_id: str | None = Field(default=None, validation_alias="external_id")


class PaperResponse(BaseModel):
    """Single paper as returned by the public API.

    ``raw_metadata`` is intentionally absent: it holds the original provider
    record and is never exposed publicly.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    source: str
    external_id: str
    title: str
    doi: str | None = None
    publication_year: int | None = None
    publication_date: date | None = None
    abstract: str | None = None
    authors: list[AuthorSchema] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class PaperSearchResponse(BaseModel):
    """Pagination envelope for search and local listing responses.

    ``total`` semantics differ by endpoint: provider-reported match count
    for searches, local database record count for listings.
    """

    items: list[PaperResponse]
    total: int
    page: int
    per_page: int


class PaperSearchRequest(BaseModel):
    """Validated body for ``POST /api/v1/papers/search``."""

    query: str = Field(min_length=1, description="Free-text search query.")
    page: int = Field(default=1, ge=1, description="1-based page number.")
    per_page: int = Field(
        default=20, ge=1, le=_MAX_PER_PAGE, description="Results per page (1..100)."
    )

    @field_validator("query")
    @classmethod
    def reject_whitespace_only(cls, value: str) -> str:
        """Reject whitespace-only queries, matching Service validation."""
        if not value.strip():
            raise ValueError("query must not be whitespace-only")
        return value
