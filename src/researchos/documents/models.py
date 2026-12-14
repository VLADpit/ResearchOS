"""SQLAlchemy ORM models for the documents domain (Sprint 2 database foundation).

This module implements persistence foundations only: there is no storage
adapter, upload pipeline, extraction engine or API route yet. ``Document``
links an attached PDF to a :class:`~researchos.papers.models.Paper`, while
``ExtractionResult`` stores successful parser outputs with page-level
provenance for future retrieval and citation generation.
"""

from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ..core.database import Base


class DocumentStatus(StrEnum):
    """Processing lifecycle states for an attached document.

    Values are plain strings persisted in ``documents.status``. The enum
    exists to avoid magic strings in application code and to drive the
    database CHECK constraint so invalid states cannot be stored.
    """

    UPLOADED = "uploaded"
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


# Literal list rendered into the documents.status CHECK constraint.
_STATUS_IN_LIST = ", ".join(f"'{member.value}'" for member in DocumentStatus)


class Document(Base):
    """A document (PDF) attached to a paper.

    Deduplication is twofold: the ``(paper_id, sha256_checksum)`` unique
    constraint prevents the same file from being attached twice to one
    paper, while content-addressed storage keys allow identical files
    attached to different papers to share a single physical object.
    ``storage_key`` therefore carries no unique constraint and is always a
    relative key that never exposes an absolute filesystem path.
    """

    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    paper_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("papers.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(127), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256_checksum: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    storage_key: Mapped[str] = mapped_column(String(512), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=DocumentStatus.UPLOADED,
        server_default=DocumentStatus.UPLOADED.value,
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Ownership token of an in-flight processing run. ``NULL`` means nobody
    # owns the document; a run atomically claims ownership with a unique
    # token (status-only guards cannot exclude concurrent reprocessing of
    # ``completed`` documents) and must present that exact token when it
    # persists its outcome. Terminal transitions clear the token.
    processing_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Expiry timestamp of the current owner's processing lease. The worker
    # sets it when claiming and renews it while processing; an expired lease
    # marks the attempt as abandoned so recovery can invalidate the token and
    # requeue (or fail) the document. ``NULL`` means no lease is attached.
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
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
        UniqueConstraint("paper_id", "sha256_checksum", name="uq_documents_paper_sha256"),
        CheckConstraint("file_size_bytes > 0", name="ck_documents_file_size_positive"),
        CheckConstraint("attempts >= 0", name="ck_documents_attempts_nonnegative"),
        CheckConstraint(f"status IN ({_STATUS_IN_LIST})", name="ck_documents_status_supported"),
    )


class ExtractionResult(Base):
    """A single successful parser run artifact for a document.

    Only successful artifacts are stored; processing failures are recorded
    on :class:`Document` (``status``/``error_code``/``error_message``).
    Multiple results per ``(document_id, parser_name, parser_version)`` are
    intentionally allowed so reprocessing never destroys previous output
    history, and no ``is_current`` flag is needed (the latest successful
    run can always be selected by ``run_at``).
    """

    __tablename__ = "extraction_results"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    document_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("documents.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    parser_name: Mapped[str] = mapped_column(String(64), nullable=False)
    parser_version: Mapped[str] = mapped_column(String(64), nullable=False)
    run_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    page_count: Mapped[int] = mapped_column(Integer, nullable=False)
    extracted_metadata: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )
    pages: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    warnings: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
