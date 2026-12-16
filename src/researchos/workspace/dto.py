"""Internal data transfer objects of the user workspace (Task 07.3-T1, T2).

DTOs cross the repository/service boundary; API schemas are defined
separately in ``workspace.schemas`` and never expose ORM models.
"""

from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True, slots=True)
class PaperLibraryStateDTO:
    """Normalized user state of one paper.

    ``paper_id`` identifies the paper; ``is_favorite`` and ``read_status`` are
    the user-controlled fields. Defaults (not favorite, ``unread``) describe
    the absence of a persisted row — reads return defaults without writing to
    the database.
    """

    paper_id: int
    is_favorite: bool = False
    read_status: str = field(default="unread")


@dataclass(frozen=True, slots=True)
class ReadingPositionDTO:
    """Saved reading position of one paper (Task 07.3-T2).

    The position is bound to one document and one concrete structuring
    artifact: ``section_id`` and ``paragraph_index`` locate a paragraph inside
    that artifact's structure. A position saved against an older structuring
    version stays in the database untouched, but it must never be restored
    into a newer version: the reader validates ``structured_extraction_id``
    (and the section/paragraph coordinates) before using a saved position.
    """

    paper_id: int
    document_id: int
    structured_extraction_id: int
    section_id: str
    paragraph_index: int
    updated_at: datetime
