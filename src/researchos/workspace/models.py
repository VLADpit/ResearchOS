"""ORM models of the user workspace (Task 07.3-T1, T2).

``PaperLibraryState`` is user-specific state attached to one local paper:
favorite flag and read status. ``ReadingPosition`` persists the reader's
current position (section + paragraph) inside one document, bound to the
exact structuring artifact it was saved against. Both deliberately live
outside the ``papers`` module so bibliographic provider metadata stays
immutable and provider independent.
"""

from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from ..core.database import Base


class ReadStatus(StrEnum):
    """Reading lifecycle states of one paper in the personal library.

    Values are persisted in ``paper_library_state.read_status``; the database
    CHECK constraint mirrors them so invalid states cannot be stored.
    """

    UNREAD = "unread"
    IN_PROGRESS = "in_progress"
    READ = "read"


_READ_STATUS_IN_LIST = ", ".join(f"'{member.value}'" for member in ReadStatus)


class PaperLibraryState(Base):
    """User state of one paper: favorite flag and read status.

    ``paper_id`` is both the primary key and a ``RESTRICT`` foreign key to
    ``papers.id``: a paper cannot be deleted while a library state row
    references it (the user state must be removed first). No ``users`` table
    or owner column exists — ResearchOS is a local single-user application
    (see ``researchos.workspace`` package docstring).
    """

    __tablename__ = "paper_library_state"

    paper_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("papers.id", ondelete="RESTRICT"), primary_key=True
    )
    is_favorite: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    read_status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=ReadStatus.UNREAD,
        server_default=ReadStatus.UNREAD.value,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    __table_args__ = (
        CheckConstraint(
            f"read_status IN ({_READ_STATUS_IN_LIST})",
            name="ck_paper_library_state_read_status_supported",
        ),
    )


class ReadingPosition(Base):
    """Saved reading position of one paper (Task 07.3-T2).

    One row per paper (``paper_id`` is the primary key): the reader keeps a
    single current position per article. The position is bound to the exact
    structuring artifact it was saved against, so reprocessing the document
    (which appends a new :class:`~researchos.documents.models.StructuredExtraction`)
    leaves the old position intact in the database while the reader refuses to
    restore it into the newer version. All three foreign keys use
    ``ON DELETE RESTRICT``: neither the paper, the document nor the structuring
    artifact can be deleted while the position references it.

    ``paragraph_index`` is a zero-based index inside the section's paragraph
    list and is guarded by a non-negative CHECK constraint. Reading mode is
    deliberately not stored: it does not affect position restoration, which
    always uses stable ``(section_id, paragraph_index)`` coordinates and never
    compares paragraph texts.
    """

    __tablename__ = "reading_position"

    paper_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("papers.id", ondelete="RESTRICT"), primary_key=True
    )
    document_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("documents.id", ondelete="RESTRICT"), nullable=False
    )
    structured_extraction_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("structured_extractions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    section_id: Mapped[str] = mapped_column(String(256), nullable=False)
    paragraph_index: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    __table_args__ = (
        CheckConstraint(
            "paragraph_index >= 0",
            name="ck_reading_position_paragraph_index_nonnegative",
        ),
    )
