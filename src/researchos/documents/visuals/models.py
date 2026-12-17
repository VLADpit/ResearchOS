"""SQLAlchemy ORM models for the Visual Assets persistence layer.

Implements the persistence foundations of Task 07.4-V1
(``docs/visual_assets_design.md`` §4): :class:`VisualExtractionRun` owns the
mutable worker lifecycle of one visual extraction run over one concrete
:class:`~researchos.documents.models.ExtractionResult` artifact, while
:class:`VisualAsset` holds the immutable, append-only per-object outputs.
This module provides storage-adjacent persistence only: as of tasks
07.4-V2/V3 the extractors and synchronous services live beside it
(``extractor.py``, ``normalizer.py``, ``region_detector.py``,
``region_renderer.py``, ``service.py``, ``region_service.py``); a worker and
API routes still do not exist (task V6).

Important V1 semantics:

- The extractor in V1 (``embedded_raster``) has **no placement information**
  (pypdf does not expose where an image is drawn), so ``bbox`` stays ``NULL``
  — an explicit, honest state; coordinates are never fabricated.
- pypdf also gives no per-placement identity for XObjects reused across
  pages: the ``source_xref`` hint may therefore repeat across rows/runs, and
  asset rows represent *discovered objects*, not a guaranteed one-row-per-
  physical-placement record.
- V1 code only assigns the ``figure``, ``table`` and ``unknown`` asset types;
  the CHECK constraint keeps the full design vocabulary (§4.2) so V2/V3
  extractors do not require a schema migration (see ``VisualAssetType``).
"""

from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    REAL,
    BigInteger,
    CheckConstraint,
    DateTime,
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


class VisualExtractionRunStatus(StrEnum):
    """Lifecycle states of a visual extraction run (design contract §4.1).

    Values are plain strings persisted in ``visual_extraction_runs.status``.
    The enum drives the database CHECK constraint and mirrors the documents/
    translation worker lifecycles exactly; the visual worker itself is not
    implemented in this task.
    """

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class VisualAssetMethod(StrEnum):
    """How the asset bytes were produced (design contract §4.2).

    ``EMBEDDED_RASTER`` is produced by the V2 embedded-raster pipeline
    (``service.py``); ``RENDERED_REGION`` by the V3 region-rendering
    pipeline (``region_service.py``).
    """

    EMBEDDED_RASTER = "embedded_raster"
    RENDERED_REGION = "rendered_region"


class VisualAssetType(StrEnum):
    """Semantic type of a visual asset (design contract §4.2).

    The database CHECK constraint keeps the **full design vocabulary** so V2/
    V3 extractors never require a schema migration; the wider list is
    justified by §4.2 of the design document. V1 code only assigns the three
    values justified without a classification algorithm: ``FIGURE``, ``TABLE``
    and ``UNKNOWN``. The semantic values (``PLOT``, ``CHART``, ``DIAGRAM``,
    ``PHOTOGRAPH``, ``EQUATION_IMAGE``) must never be written by V1 code:
    no algorithm exists to justify them (task 07.4-V1 constraint).
    """

    FIGURE = "figure"
    PLOT = "plot"
    CHART = "chart"
    DIAGRAM = "diagram"
    PHOTOGRAPH = "photograph"
    TABLE = "table"
    EQUATION_IMAGE = "equation_image"
    UNKNOWN = "unknown"


class AssetTypeSource(StrEnum):
    """Why an asset type was assigned (design contract §4.2).

    ``DEFAULT`` means nothing was determined — the honest V1 state for every
    non-caption-derived row.
    """

    DEFAULT = "default"
    CAPTION_LABEL = "caption_label"
    HEURISTIC = "heuristic"
    MANUAL = "manual"


class CaptionKind(StrEnum):
    """Caption label kind an asset was associated with (§4.2)."""

    FIGURE = "figure"
    TABLE = "table"


class CaptionPosition(StrEnum):
    """Where the caption was found relative to the asset (§4.2)."""

    ABOVE = "above"
    BELOW = "below"
    UNKNOWN = "unknown"


# Literal lists rendered into the CHECK constraints.
_RUN_STATUS_IN_LIST = ", ".join(f"'{member.value}'" for member in VisualExtractionRunStatus)
_ASSET_METHOD_IN_LIST = ", ".join(f"'{member.value}'" for member in VisualAssetMethod)
_ASSET_TYPE_IN_LIST = ", ".join(f"'{member.value}'" for member in VisualAssetType)
_TYPE_SOURCE_IN_LIST = ", ".join(f"'{member.value}'" for member in AssetTypeSource)
_CAPTION_KIND_IN_LIST = ", ".join(f"'{member.value}'" for member in CaptionKind)
_CAPTION_POSITION_IN_LIST = ", ".join(f"'{member.value}'" for member in CaptionPosition)

# Predicate of the active-run dedupe partial unique index (§4.1): only
# non-terminal runs participate in enqueue deduplication. Terminal runs are
# never reused; they are continued only by inserting a new run.
_ACTIVE_STATUS_PREDICATE = "status IN ('pending', 'processing')"


class VisualExtractionRun(Base):
    """One visual extraction run over one concrete ExtractionResult artifact.

    The run row is **mutable** (status/attempts/progress/token/lease) exactly
    like :class:`~researchos.documents.translation.models.TranslationRun`;
    only the assets (:class:`VisualAsset`) are immutable append-only
    artifacts.

    Idempotency (§4.1): at most one non-terminal (``pending``/``processing``)
    run may exist per full dedupe key
    ``(document_id, source_extraction_id, extractor_name, extractor_version,
    input_sha256, engine_params_sha256)``, enforced by the
    ``uq_visual_runs_active_dedupe`` partial unique index. Terminal runs are
    only continued by inserting a new run.
    """

    __tablename__ = "visual_extraction_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    document_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("documents.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    # The text-layer artifact whose page texts feed caption association; binds
    # the run to a concrete extraction version (§4.1).
    source_extraction_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("extraction_results.id", ondelete="RESTRICT"), nullable=False
    )
    # Engine identity: e.g. "pypdf-embedded"; version = engine ruleset
    # version, resolved once at enqueue time, never hardcoded at runtime.
    extractor_name: Mapped[str] = mapped_column(String(64), nullable=False)
    extractor_version: Mapped[str] = mapped_column(String(64), nullable=False)
    # Frozen snapshot of output-affecting params (dpi, thresholds, minimum
    # image size); credentials/endpoints are never stored.
    engine_params: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )
    # Canonical hash of the engine_params snapshot (dedupe key member);
    # CHECK enforces 64 lowercase hex characters at the database level.
    engine_params_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    # Hash of the canonical caption-input page texts: the concrete text
    # version the captioning ran over (§4.1).
    input_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=VisualExtractionRunStatus.PENDING,
        server_default=VisualExtractionRunStatus.PENDING.value,
    )
    # Incremented once per successful worker claim; bounds actual work.
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # Stable error codes only; kept as diagnostics on requeued runs,
    # overwritten by the next failure, cleared on completion.
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Worker ownership token: NULL means unowned; every run-state mutation is
    # a conditional UPDATE guarded by id + expected status + token.
    processing_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Lease deadline of the current owner; an expired lease marks the attempt
    # as abandoned so crash recovery can requeue (or fail) the run.
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Total pages of the referenced extraction, set at enqueue.
    page_count: Mapped[int] = mapped_column(Integer, nullable=False)
    # Assets persisted so far; set by the worker on completion.
    asset_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # Unambiguous completion timestamp: set exactly on the ``completed``
    # transition (enforced by ``ck_visual_extraction_runs_completed_at``) so
    # the "latest completed run" view never relies on ``updated_at`` alone.
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Run-level stable warning codes (e.g. ``asset_limit_reached``); never
    # mixed with ``error_code``: a warning means the run still succeeded.
    warnings: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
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
            "engine_params_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_visual_extraction_runs_engine_params_sha256_format",
        ),
        CheckConstraint(
            "input_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_visual_extraction_runs_input_sha256_format",
        ),
        CheckConstraint(
            f"status IN ({_RUN_STATUS_IN_LIST})",
            name="ck_visual_extraction_runs_status_supported",
        ),
        CheckConstraint("attempts >= 0", name="ck_visual_extraction_runs_attempts_nonnegative"),
        CheckConstraint("page_count >= 0", name="ck_visual_extraction_runs_page_count_nonnegative"),
        CheckConstraint(
            "asset_count >= 0", name="ck_visual_extraction_runs_asset_count_nonnegative"
        ),
        # ``completed_at`` is set iff the run reached ``completed``: no
        # ambiguous half-completed or silently completed states.
        CheckConstraint(
            "(completed_at IS NULL) = (status <> 'completed')",
            name="ck_visual_extraction_runs_completed_at",
        ),
        # Race-safe enqueue dedupe (§4.1): one active run per full dedupe
        # key. Index columns equal the application-level key exactly.
        Index(
            "uq_visual_runs_active_dedupe",
            "document_id",
            "source_extraction_id",
            "extractor_name",
            "extractor_version",
            "input_sha256",
            "engine_params_sha256",
            unique=True,
            postgresql_where=text(_ACTIVE_STATUS_PREDICATE),
        ),
    )


class VisualAsset(Base):
    """One immutable visual asset discovered by a run (§4.2).

    Written during a run and never updated afterwards: there is no
    ``updated_at`` and no update/delete semantics at this stage. Each row
    stores one *discovered object*: page-local deterministic order
    (``page_number``/``ordinal``), the produced bytes identity
    (``content_sha256``/``storage_key``/size), the honest classification
    fields and optional caption provenance.

    There is deliberately **no uniqueness on ``content_sha256``**: identical
    bytes may legitimately appear as different objects/contexts, while
    physical dedupe happens in content-addressed storage. ``bbox`` is
    ``NULL`` whenever placement is unknown (V1 embedded rasters) — faking
    coordinates is forbidden.
    """

    __tablename__ = "visual_assets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("visual_extraction_runs.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    # 1-based page number, matching the whole backend convention (§8).
    page_number: Mapped[int] = mapped_column(Integer, nullable=False)
    # Deterministic reading order of assets within the page.
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    method: Mapped[str] = mapped_column(String(32), nullable=False)
    # Vocabulary per §4.2 (see VisualAssetType docstring); V1 only writes
    # figure/table/unknown.
    asset_type: Mapped[str] = mapped_column(String(32), nullable=False)
    # Why the type was assigned; ``default`` means nothing was determined.
    type_source: Mapped[str] = mapped_column(String(32), nullable=False)
    # Heuristic confidence in [0, 1]; NULL means no determination, never
    # presented as ground truth. REAL matches the design contract §4.2.
    type_confidence: Mapped[float | None] = mapped_column(REAL, nullable=True)
    # Bounding box [x0, y0, x1, y1] in PDF points with a top-left origin.
    # NULL when placement is unknown (V1/V2 embedded rasters never write it —
    # coordinates are never fabricated). Task 07.4-V3 rendered regions store
    # coordinates in the pdfplumber-native system: PDF points, top-left
    # origin, absolute within the page's MediaBox and already rotated into the
    # page's visible orientation; ``page_rotation`` records the source page
    # rotation and the CropBox is recoverable from the immutable PDF bytes
    # (design §16). No stored row ever carried a bbox before V3, so no data
    # changed meaning.
    bbox: Mapped[list[Any] | None] = mapped_column(JSONB, nullable=True)
    # Stored rotation of the source page (0/90/180/270) for reproducible
    # crops; NULL when the extractor did not record it.
    page_rotation: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Derived-image dimensions; NULL for non-decoded payloads.
    pixel_width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pixel_height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    mime_type: Mapped[str] = mapped_column(String(127), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Checksum of the derived file (storage identity). No uniqueness: the
    # same bytes may map to different objects/contexts.
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    # Adapter-derived key; never exposed via the API.
    storage_key: Mapped[str] = mapped_column(String(512), nullable=False)
    # PDF object xref of an embedded raster — a stable cross-run dedupe hint
    # only: pypdf gives no per-placement identity, so this may repeat across
    # rows/runs and never guarantees one row per physical placement.
    source_xref: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Caption association fields (§7); all NULL when nothing was attached.
    caption_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    caption_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    caption_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    caption_confidence: Mapped[float | None] = mapped_column(REAL, nullable=True)
    caption_position: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # Re-verification recipe of the caption link (§7.5).
    caption_provenance: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    # Hash grouping panels (a)/(b)/(c) of one composite figure into one
    # logical figure (§7.3); NULL when the asset is not grouped.
    group_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Stable ambiguity codes (e.g. ``no_caption``, ``duplicate_image``).
    ambiguity_flags: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    # Stable warning codes from the extractor contract.
    warnings: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    __table_args__ = (
        # Deterministic order per run: one row per (page, ordinal) slot.
        UniqueConstraint(
            "run_id",
            "page_number",
            "ordinal",
            name="uq_visual_assets_placement",
        ),
        CheckConstraint("page_number >= 1", name="ck_visual_assets_page_number_min"),
        CheckConstraint("ordinal >= 0", name="ck_visual_assets_ordinal_nonnegative"),
        CheckConstraint(
            f"method IN ({_ASSET_METHOD_IN_LIST})", name="ck_visual_assets_method_supported"
        ),
        CheckConstraint(
            f"asset_type IN ({_ASSET_TYPE_IN_LIST})", name="ck_visual_assets_asset_type_supported"
        ),
        CheckConstraint(
            f"type_source IN ({_TYPE_SOURCE_IN_LIST})",
            name="ck_visual_assets_type_source_supported",
        ),
        CheckConstraint(
            "type_confidence IS NULL OR (type_confidence >= 0 AND type_confidence <= 1)",
            name="ck_visual_assets_type_confidence_range",
        ),
        CheckConstraint(
            "content_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_visual_assets_content_sha256_format",
        ),
        CheckConstraint("file_size_bytes > 0", name="ck_visual_assets_file_size_positive"),
        CheckConstraint(
            "page_rotation IS NULL OR page_rotation IN (0, 90, 180, 270)",
            name="ck_visual_assets_page_rotation_supported",
        ),
        CheckConstraint(
            "caption_kind IS NULL OR caption_kind IN (" + _CAPTION_KIND_IN_LIST + ")",
            name="ck_visual_assets_caption_kind_supported",
        ),
        CheckConstraint(
            "caption_position IS NULL OR caption_position IN (" + _CAPTION_POSITION_IN_LIST + ")",
            name="ck_visual_assets_caption_position_supported",
        ),
        CheckConstraint(
            "caption_number IS NULL OR caption_number > 0",
            name="ck_visual_assets_caption_number_positive",
        ),
        CheckConstraint(
            "caption_confidence IS NULL OR (caption_confidence >= 0 AND caption_confidence <= 1)",
            name="ck_visual_assets_caption_confidence_range",
        ),
    )
