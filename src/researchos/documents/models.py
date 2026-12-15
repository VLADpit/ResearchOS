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


class DocumentProcessingStage(StrEnum):
    """Fine-grained pipeline stages reported by the processing worker.

    ``status`` describes ownership/lifecycle; ``processing_stage`` describes
    *what the pipeline is currently doing*, so clients can show an honest
    stage label instead of a single opaque ``processing`` state. Only
    confirmed stage transitions are persisted; the worker never writes
    intermediate percentages for operations without measurable progress.

    ``DOWNLOADING`` is part of the stage vocabulary for future automatic
    acquisition paths, but the current Open Access download runs
    synchronously inside the upload request (before the Document row
    exists), so the worker never emits it today.
    """

    QUEUED = "queued"
    DOWNLOADING = "downloading"
    EXTRACTING = "extracting"
    STRUCTURING = "structuring"
    COMPLETED = "completed"
    FAILED = "failed"


class DocumentOrigin(StrEnum):
    """How a document was attached to its paper.

    ``MANUAL_UPLOAD`` is the default for user-uploaded files; ``OPEN_ACCESS``
    marks documents fetched from an Open Access PDF location discovered in
    the stored provider metadata. Only safe, provenance-level information is
    persisted (never internal storage paths).
    """

    MANUAL_UPLOAD = "manual_upload"
    OPEN_ACCESS = "open_access"


# Literal lists rendered into the documents.status and
# documents.processing_stage CHECK constraints.
_STATUS_IN_LIST = ", ".join(f"'{member.value}'" for member in DocumentStatus)
_STAGE_IN_LIST = ", ".join(f"'{member.value}'" for member in DocumentProcessingStage)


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
    # Current pipeline stage of the latest processing attempt (Task 07.2).
    # ``NULL`` means no stage was ever recorded (documents created before
    # the stage columns existed). Written only on real stage transitions.
    processing_stage: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Start timestamp of the current ``processing_stage``; lets clients show
    # how long the current stage has been running without fabricated ETAs.
    stage_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Provenance of the attached file: manual upload vs Open Access fetch.
    origin: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=DocumentOrigin.MANUAL_UPLOAD.value,
        server_default=DocumentOrigin.MANUAL_UPLOAD.value,
    )
    # Public source URL of an Open Access PDF (query/fragment stripped by the
    # acquisition service so tokens can never be persisted). Never exposed
    # for manual uploads. Untrusted data: display only, never fetched again.
    source_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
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
        CheckConstraint(
            f"processing_stage IS NULL OR processing_stage IN ({_STAGE_IN_LIST})",
            name="ck_documents_processing_stage_supported",
        ),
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


class StructuredExtraction(Base):
    """Append-only structural segmentation artifact for one extraction result.

    A row records one successful structuring run over the exact page text
    stored in the referenced :class:`ExtractionResult`. The owning document is
    deliberately **not** stored here: it is always reachable through
    ``extraction_results.document_id``, so a StructuredExtraction can never
    reference a document that does not own its source extraction.

    Append-only by design: there is no ``updated_at``, no mutable "latest"
    flag and no delete/update semantics. Re-running the same algorithm over
    the same input is deduplicated by the
    ``uq_structured_extractions_dedupe`` unique constraint on
    ``(source_extraction_id, structurer_name, structurer_version,
    input_sha256)``, while different structurer versions or different inputs
    always add new rows, preserving history. The latest result for a document
    is computed by ordering on ``created_at DESC, id DESC``.
    """

    __tablename__ = "structured_extractions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_extraction_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("extraction_results.id", ondelete="RESTRICT"), nullable=False
    )
    structurer_name: Mapped[str] = mapped_column(String(64), nullable=False)
    structurer_version: Mapped[str] = mapped_column(String(64), nullable=False)
    # SHA-256 of the exact input data the structuring ran over; CHECK
    # constraint enforces 64 lowercase hex characters at the database level.
    input_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    structured_data: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )
    warnings: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )

    __table_args__ = (
        UniqueConstraint(
            "source_extraction_id",
            "structurer_name",
            "structurer_version",
            "input_sha256",
            name="uq_structured_extractions_dedupe",
        ),
        CheckConstraint(
            "input_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_structured_extractions_input_sha256_format",
        ),
    )
