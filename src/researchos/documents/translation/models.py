"""SQLAlchemy ORM models for the EN→RU translation persistence layer.

Implements the persistence foundations of the Translation Engine milestone
(``docs/translation_design.md`` §8): :class:`TranslationRun` owns the mutable
worker lifecycle of one translation run over one concrete
:class:`~researchos.documents.models.StructuredExtraction` artifact, while
:class:`TranslatedSegment` holds the immutable, append-only per-segment
outputs. No repository, service, provider, worker or API route exists yet.
"""

from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ...core.database import Base


class TranslationRunStatus(StrEnum):
    """Lifecycle states of a translation run (design contract §11.3).

    Values are plain strings persisted in ``translation_runs.status``. The
    enum drives the database CHECK constraint so invalid states cannot be
    stored, mirroring the documents worker lifecycle (including the
    failed→pending rescheduling path).
    """

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class SegmentKind(StrEnum):
    """What a translated segment represents (design contract §4.3).

    Coherent with ``paragraph_index`` via the
    ``ck_translated_segments_kind_index`` CHECK constraint: a heading is the
    unique segment ``(kind='heading', paragraph_index=-1)`` of its section,
    while paragraphs occupy ``0..n-1``.
    """

    HEADING = "heading"
    PARAGRAPH = "paragraph"


# Literal lists rendered into the status/kind CHECK constraints.
_STATUS_IN_LIST = ", ".join(f"'{member.value}'" for member in TranslationRunStatus)
_KIND_IN_LIST = ", ".join(f"'{member.value}'" for member in SegmentKind)

# Predicate of the active-run dedupe partial unique index (§8.2): only
# non-terminal runs participate in enqueue deduplication.
_ACTIVE_STATUS_PREDICATE = "status IN ('pending', 'processing')"


class TranslationRun(Base):
    """One translation run over one concrete StructuredExtraction artifact.

    The run row is **mutable** (status/attempts/progress/token) exactly like
    :class:`~researchos.documents.models.Document`; only the segments
    (:class:`TranslatedSegment`) are immutable append-only artifacts.

    Idempotency (§8.2): at most one non-terminal (``pending``/``processing``)
    run may exist per full dedupe key
    ``(source_extraction_id, provider_name, provider_version, model_name,
    input_sha256, glossary_sha256, provider_params_sha256)``, enforced by the
    ``uq_translation_runs_active_dedupe`` partial unique index. Terminal runs
    are only continued by inserting a new run (§8.2.2).
    """

    __tablename__ = "translation_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_extraction_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("structured_extractions.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    # Persisted generation identity (§8.2.1): resolved back to the exact same
    # implementation version at claim time; no silent fallback.
    provider_name: Mapped[str] = mapped_column(String(64), nullable=False)
    provider_version: Mapped[str] = mapped_column(String(64), nullable=False)
    # Effective model resolved once at enqueue time.
    model_name: Mapped[str] = mapped_column(String(128), nullable=False)
    # Fixed language pair of this milestone; stored for explicit provenance.
    source_language: Mapped[str] = mapped_column(
        String(8), nullable=False, default="en", server_default="en"
    )
    target_language: Mapped[str] = mapped_column(
        String(8), nullable=False, default="ru", server_default="ru"
    )
    # Canonical hash of the run input (§8.2); CHECK enforces 64 lowercase
    # hex characters at the database level.
    input_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    # Hash of the normalized glossary snapshot. NOT NULL even for an empty
    # glossary (an empty glossary hashes to the hash of ``[]``): PostgreSQL
    # treats NULLs as distinct in unique indexes, so a NULL value would
    # silently escape the active-run dedupe index (§8.2).
    glossary_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    # Frozen normalized glossary snapshot for reproducibility (§6.1).
    glossary: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    # Complete output-affecting parameter snapshot incl. prompt-template
    # version (§8.2.1); runtime-only credentials/endpoints are never stored.
    provider_params: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )
    # Canonical hash of the provider_params snapshot; part of the dedupe key.
    provider_params_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=TranslationRunStatus.PENDING,
        server_default=TranslationRunStatus.PENDING.value,
    )
    # Incremented once per successful worker claim; bounds actual work.
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # Total source segments (headings + paragraphs), set at enqueue.
    segment_count: Mapped[int] = mapped_column(Integer, nullable=False)
    # Progress counter; relative increments are token-guarded (§11.4).
    translated_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    # Stable error codes only (§11.2); kept as diagnostics on requeued runs,
    # overwritten by the next failure, cleared on completion.
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Worker ownership token: NULL means unowned; every run-state mutation is
    # a conditional UPDATE guarded by id + expected status + token (§11.4).
    processing_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Lease deadline of the current owner; an expired lease marks the attempt
    # as abandoned so crash recovery can requeue (or fail) the run.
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
        CheckConstraint(
            "input_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_translation_runs_input_sha256_format",
        ),
        CheckConstraint(
            "glossary_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_translation_runs_glossary_sha256_format",
        ),
        CheckConstraint(
            "provider_params_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_translation_runs_provider_params_sha256_format",
        ),
        CheckConstraint(
            f"status IN ({_STATUS_IN_LIST})", name="ck_translation_runs_status_supported"
        ),
        CheckConstraint("attempts >= 0", name="ck_translation_runs_attempts_nonnegative"),
        CheckConstraint("segment_count >= 0", name="ck_translation_runs_segment_count_nonnegative"),
        CheckConstraint(
            "translated_count >= 0", name="ck_translation_runs_translated_count_nonnegative"
        ),
        # Race-safe enqueue dedupe (§8.2): one active run per full dedupe key.
        # Index columns equal the application-level key exactly.
        Index(
            "uq_translation_runs_active_dedupe",
            "source_extraction_id",
            "provider_name",
            "provider_version",
            "model_name",
            "input_sha256",
            "glossary_sha256",
            "provider_params_sha256",
            unique=True,
            postgresql_where=text(_ACTIVE_STATUS_PREDICATE),
        ),
    )


class TranslatedSegment(Base):
    """One immutable translated segment of a translation run (§8.3).

    Written during a run and never updated afterwards: there is no
    ``updated_at`` and no update/delete semantics at this stage. Each row
    stores the source snapshot and provenance spans verbatim (§4.4), the
    full 64-hex positional identity key (§4.2) and the provider claims and
    warnings scoped to this segment.
    """

    __tablename__ = "translated_segments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("translation_runs.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    # Full SHA-256 positional key over {source_extraction_id, section_id,
    # kind, paragraph_index} (§4.2); CHECK enforces 64 lowercase hex chars.
    paragraph_id: Mapped[str] = mapped_column(String(64), nullable=False)
    # 0-based index of the section in the artifact.
    section_position: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    # -1 iff kind='heading', else 0..n-1 (enforced by ck_..._kind_index).
    paragraph_index: Mapped[int] = mapped_column(Integer, nullable=False)
    # Byte-identical snapshot of the source paragraph/heading text (§5.3).
    source_text: Mapped[str] = mapped_column(Text, nullable=False)
    # Verbatim SourceSpan list of the paragraph, carried not recomputed.
    source_spans: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    section_id: Mapped[str] = mapped_column(String(64), nullable=False)
    translated_text: Mapped[str] = mapped_column(Text, nullable=False)
    # Provider preservation claims (§3.5); re-verified independently (§10).
    preservation_flags: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )
    warnings: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "paragraph_id ~ '^[0-9a-f]{64}$'",
            name="ck_translated_segments_paragraph_id_format",
        ),
        CheckConstraint(f"kind IN ({_KIND_IN_LIST})", name="ck_translated_segments_kind_supported"),
        CheckConstraint("paragraph_index >= -1", name="ck_translated_segments_paragraph_index_min"),
        CheckConstraint(
            "section_position >= 0",
            name="ck_translated_segments_section_position_nonnegative",
        ),
        # Kind/index coherence (§4.3): kind is a deterministic function of
        # paragraph_index, so position alone identifies the segment kind.
        CheckConstraint(
            "(kind = 'heading' AND paragraph_index = -1) "
            "OR (kind = 'paragraph' AND paragraph_index >= 0)",
            name="ck_translated_segments_kind_index",
        ),
        # Real position uniqueness; kind is redundant here because of the
        # CHECK above (§4.3).
        UniqueConstraint(
            "run_id",
            "section_position",
            "paragraph_index",
            name="uq_translated_segments_position",
        ),
        # One row per identity key within a run (§10.1).
        UniqueConstraint(
            "run_id",
            "paragraph_id",
            name="uq_translated_segments_paragraph_id",
        ),
    )


class TranslationProviderSettings(Base):
    """Persisted runtime settings for one translation provider (Task T4.1).

    One row per ``provider_name`` holding the operator-configured runtime
    material of a provider: base URL, default model, request timeout and the
    API key. This is the approved contract change of design §8.2.1: secrets
    MAY be persisted now, but **only encrypted** — ``api_key_encrypted``
    carries a Fernet token produced by
    :class:`~researchos.documents.translation.crypto.SecretCipher`; a
    plaintext key never reaches this table, a log or a hash. The encryption
    master key is never stored in PostgreSQL (environment variable or
    Windows DPAPI-protected file, see ``translation.crypto``).

    Compatibility by construction: the table is purely additive with **no
    foreign keys** in either direction. ``provider_name`` carries the same
    stable provider identity values as ``translation_runs.provider_name``
    (``openai_compatible``, ``local_llama``) by application convention only;
    existing runs and their frozen generation identity are untouched, and a
    settings change never rewrites or invalidates any run row (§8.2.1 keeps
    per-run snapshots immutable).
    """

    __tablename__ = "translation_provider_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # Stable provider identity, same vocabulary as translation_runs; unique so
    # exactly one settings row exists per provider.
    provider_name: Mapped[str] = mapped_column(String(64), nullable=False)
    # Runtime-only endpoint material: never part of any run snapshot or hash.
    base_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # Default model applied when a request does not name one explicitly.
    default_model_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Per-request timeout in seconds; the DB CHECK keeps it strictly positive.
    timeout_seconds: Mapped[float] = mapped_column(
        Float, nullable=False, default=60.0, server_default="60"
    )
    # Fernet-encrypted API key token (ASCII); NULL means "no key configured".
    # Plaintext is never stored here (§8.2.1 as amended by Task T4.1).
    api_key_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Persisted active-provider selection (Task T4.2-B): enqueue and the
    # worker read the active choice from this column instead of deriving it
    # from ``LOCAL_TRANSLATION_ENABLED``. At most one row may be active at
    # any time, enforced by the partial unique index
    # ``uq_translation_provider_settings_single_active``.
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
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
            "timeout_seconds > 0",
            name="ck_translation_provider_settings_timeout_positive",
        ),
        UniqueConstraint(
            "provider_name",
            name="uq_translation_provider_settings_provider_name",
        ),
        # Single-active guard (Task T4.2-B): the partial unique index covers
        # exactly the active rows, so at most one provider can be active —
        # the database, not application logic, rejects a second activation.
        Index(
            "uq_translation_provider_settings_single_active",
            "is_active",
            unique=True,
            postgresql_where=text("is_active"),
        ),
    )
