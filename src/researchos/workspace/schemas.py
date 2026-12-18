"""Public API request/response schemas for the workspace module (Task 07.3-T1).

These Pydantic models form the HTTP contract of the library-state endpoints.
They are deliberately separate from ORM models (``workspace.models``) and
internal DTOs (``workspace.dto``).
"""

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ReadStatus(str, Enum):
    """Read-status values exposed by the public API.

    Mirrors ``workspace.models.ReadStatus``; values are stable strings.
    """

    UNREAD = "unread"
    IN_PROGRESS = "in_progress"
    READ = "read"


class PaperLibraryStateResponse(BaseModel):
    """Current library state of one paper (GET)."""

    model_config = ConfigDict(from_attributes=True)

    paper_id: int
    is_favorite: bool = Field(default=False, description="Whether the paper is marked as favorite.")
    read_status: ReadStatus = Field(
        default=ReadStatus.UNREAD,
        description="Reading status: unread, in_progress or read.",
    )


class PaperLibraryStateBatchResponse(BaseModel):
    """Library states of several papers returned by one request (Task 07.6.3).

    Entries cover exactly the requested paper IDs that exist in the local
    library; papers without a persisted state row are included with the
    defaults (not favorite, ``unread``). Unknown IDs are omitted.
    """

    items: list[PaperLibraryStateResponse]


class PaperLibraryStateUpdate(BaseModel):
    """Partial update of library state (PATCH). At least one field required."""

    model_config = ConfigDict(extra="forbid")

    is_favorite: bool | None = Field(
        default=None, description="Favorite flag; omitted means unchanged."
    )
    read_status: ReadStatus | None = Field(
        default=None, description="Reading status; omitted means unchanged."
    )

    @model_validator(mode="after")
    def at_least_one_field(self) -> "PaperLibraryStateUpdate":
        if self.is_favorite is None and self.read_status is None:
            raise ValueError("at least one of is_favorite or read_status must be provided")
        return self


class ReadingPositionResponse(BaseModel):
    """Saved reading position of one paper (GET/PUT responses).

    ``structured_extraction_id`` pins the position to one concrete structuring
    artifact; the reader validates it before restoring (a position saved
    against an older artifact stays stored but is never restored).
    """

    paper_id: int
    document_id: int
    structured_extraction_id: int
    section_id: str = Field(description="Stable section identifier of the artifact.")
    paragraph_index: int = Field(description="Zero-based paragraph index inside the section.")
    updated_at: datetime


class ReadingPositionUpdate(BaseModel):
    """Full replacement of the reading position (PUT body).

    Negative paragraph indexes are rejected by validation (HTTP 422); the
    database CHECK constraint remains the final guard. Unknown extra fields
    are rejected so the contract stays explicit.
    """

    model_config = ConfigDict(extra="forbid")

    document_id: int = Field(ge=1, description="Document the position belongs to.")
    structured_extraction_id: int = Field(
        ge=1, description="Structuring artifact the position was saved against."
    )
    section_id: str = Field(
        min_length=1, max_length=256, description="Section identifier of the artifact."
    )
    paragraph_index: int = Field(
        ge=0, description="Zero-based paragraph index; negative values are rejected."
    )
