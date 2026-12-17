"""PostgreSQL persistence for Visual Assets (Task 07.4-V1).

Implements the persistence primitives of ``docs/visual_assets_design.md``
§4 for :class:`~researchos.documents.visuals.models.VisualExtractionRun`
(the mutable lifecycle row) and
:class:`~researchos.documents.visuals.models.VisualAsset` (the immutable
append-only asset artifacts).

Scope boundaries:

- Enqueue deduplication (§4.1) reuses the partial unique index
  ``uq_visual_runs_active_dedupe`` as the only dedupe mechanism, with the
  same race-safe ``INSERT ... ON CONFLICT DO NOTHING`` + fallback re-read
  pattern as :class:`~researchos.documents.translation.repository.
  TranslationRepository.create_or_reuse_active`. A dedupe conflict is a
  normal typed result, never an unhandled ``IntegrityError``, and the
  caller's transaction stays usable.
- The lifecycle primitives included here (claim/renew/complete/fail) carry
  the same token-guarded conditional-UPDATE semantics as the other workers;
  the remaining worker primitives (claimable list, lease-expiry recovery,
  release-on-shutdown and failed-run rescheduling — Task 07.4-V6) mirror
  ``TranslationRepository`` exactly: every transition is a single conditional
  UPDATE carrying the documented guard, and orchestration (when and why a
  transition runs) belongs to ``VisualExtractionWorker``, never to this class.
- Asset persistence is strictly insert/read: there is no update or delete
  operation anywhere in this module because assets are immutable after
  creation by contract (§4.2), and the class intentionally exposes no
  method that could bypass that rule.
- Like every other repository here, this class never commits or rolls back:
  transaction boundaries belong to the caller (the future service/worker).

No extractor, storage, HTTP or PDF logic exists in this module.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import case, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from .models import VisualAsset, VisualExtractionRun, VisualExtractionRunStatus

_MAX_PER_PAGE = 100

# Bounded retry budget for the historical re-run case: after a dedupe
# conflict, the winning active run may already be terminal by the time the
# fallback re-read executes (the partial index no longer covers it), so the
# insert is retried as a new run a bounded number of times before failing.
_MAX_ACTIVE_INSERT_ATTEMPTS = 3

# Predicate of the ``uq_visual_runs_active_dedupe`` partial unique index,
# rendered from the status enum so it always matches ``models.py`` exactly.
# PostgreSQL requires the ON CONFLICT arbiter predicate to imply the index
# predicate, so this exact text is reused as the conflict target.
_ACTIVE_STATUS_LIST = ", ".join(
    f"'{status.value}'"
    for status in (VisualExtractionRunStatus.PENDING, VisualExtractionRunStatus.PROCESSING)
)
_ACTIVE_STATUS_PREDICATE = f"status IN ({_ACTIVE_STATUS_LIST})"

# The full dedupe key: index columns of ``uq_visual_runs_active_dedupe``
# and the application-level key of §4.1 are the same set, in the same order.
_DEDUPE_KEY_COLUMNS = [
    "document_id",
    "source_extraction_id",
    "extractor_name",
    "extractor_version",
    "input_sha256",
    "engine_params_sha256",
]

# Statuses covered by the dedupe index; a run in any other status is terminal
# and never matches an active-run lookup (§4.1).
_ACTIVE_STATUSES = (VisualExtractionRunStatus.PENDING, VisualExtractionRunStatus.PROCESSING)


@dataclass(frozen=True, slots=True)
class VisualExtractionRunInput:
    """All persisted fields needed to enqueue one :class:`VisualExtractionRun`.

    Carries the complete generation identity snapshot of §4.1: the owning
    document, the source extraction artifact, the extractor name/version, the
    canonical input/engine-params hashes and the frozen engine-params
    snapshot. Runtime-only material is never part of this contract.
    """

    document_id: int
    source_extraction_id: int
    extractor_name: str
    extractor_version: str
    input_sha256: str
    engine_params_sha256: str
    page_count: int
    # Frozen output-affecting parameter snapshot (§4.1); may be empty.
    engine_params: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class VisualAssetInput:
    """One immutable asset row to persist for a run (§4.2).

    Domain validation of the enum fields, caption coherence and bbox shape
    belongs to the future ``visuals`` service/extractor contract, not to the
    repository; the database CHECK constraints remain the final protection.
    ``bbox`` must stay ``None`` whenever placement is unknown — faking
    coordinates is forbidden by the design contract (§8).
    """

    page_number: int
    ordinal: int
    method: str
    asset_type: str
    type_source: str
    mime_type: str
    file_size_bytes: int
    content_sha256: str
    storage_key: str
    type_confidence: float | None = None
    bbox: Sequence[float] | None = None
    page_rotation: int | None = None
    pixel_width: int | None = None
    pixel_height: int | None = None
    source_xref: int | None = None
    caption_text: str | None = None
    caption_number: int | None = None
    caption_kind: str | None = None
    caption_confidence: float | None = None
    caption_position: str | None = None
    caption_provenance: Mapping[str, Any] | None = None
    group_key: str | None = None
    ambiguity_flags: Sequence[str] = ()
    warnings: Sequence[Mapping[str, Any]] = ()


class VisualExtractionRunRepository:
    """Database persistence operations for visual extraction runs.

    All methods operate on the injected session without committing or rolling
    back; the caller (the future service/worker) owns transaction boundaries.
    Results are ORM entities and typed values — raw SQLAlchemy ``Result``
    objects never escape this class.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ------------------------------------------------------------------
    # Enqueue and reads
    # ------------------------------------------------------------------

    async def create(self, run: VisualExtractionRunInput) -> VisualExtractionRun:
        """Insert a new run row with ``pending`` status.

        Plain insert without a conflict clause: a duplicate active dedupe key
        surfaces as ``IntegrityError`` from the partial unique index and an
        invalid foreign key likewise — both abort the caller's transaction,
        which the caller must handle (rollback or propagate). Use
        :meth:`create_or_reuse_active` for race-safe enqueue dedupe.
        Does not commit.
        """
        insert_stmt = (
            pg_insert(VisualExtractionRun).values(self._run_row(run)).returning(VisualExtractionRun)
        )
        result = await self._session.execute(insert_stmt)
        return result.scalar_one()

    async def create_or_reuse_active(
        self, run: VisualExtractionRunInput
    ) -> tuple[VisualExtractionRun, bool]:
        """Race-safe enqueue: insert an active run or reuse the existing one.

        A single ``INSERT ... ON CONFLICT (dedupe key) WHERE status IN
        ('pending','processing') DO NOTHING ... RETURNING`` against
        ``uq_visual_runs_active_dedupe`` implements first-write-wins dedupe
        (§4.1): ``inserted`` is ``True`` exactly when this call created the
        run. A dedupe conflict never raises ``IntegrityError`` and never
        aborts the caller's transaction — the fallback SELECT re-reads the
        existing active run under READ COMMITTED (PostgreSQL serializes the
        conflicting speculative insert, so by the time this statement returns
        the winner has committed or aborted).

        If the re-read finds nothing, the winner became terminal between the
        collision and this read (the partial index no longer covers it): the
        insert is retried as a new run within bounded attempts. Exhausting
        the budget indicates an unexpected race and raises ``RuntimeError``;
        the caller rolls back.

        Unrelated integrity failures (invalid foreign key, CHECK violation)
        are not targeted by the conflict clause and propagate as
        ``IntegrityError``. Does not commit.
        """
        row = self._run_row(run)
        for _ in range(_MAX_ACTIVE_INSERT_ATTEMPTS):
            insert_stmt = (
                pg_insert(VisualExtractionRun)
                .values(row)
                .on_conflict_do_nothing(
                    index_elements=_DEDUPE_KEY_COLUMNS,
                    index_where=text(_ACTIVE_STATUS_PREDICATE),
                )
                .returning(VisualExtractionRun)
            )
            result = await self._session.execute(insert_stmt)
            inserted = result.scalar_one_or_none()
            if inserted is not None:
                return inserted, True

            existing = await self.get_active_by_dedupe_key(run)
            if existing is not None:
                return existing, False
            # No active run and no insert: the colliding run went terminal in
            # between. Retry the insert as a historical re-run; the loop is
            # bounded so a pathological race fails loudly.

        raise RuntimeError(
            "visual run insert kept losing the active-dedupe race "
            f"(document_id={run.document_id}, extractor={run.extractor_name})"
        )

    async def get_by_id(self, run_id: int) -> VisualExtractionRun | None:
        """Return the run with the given primary key, or ``None``. Does not commit."""
        return await self._session.get(VisualExtractionRun, run_id)

    async def get_active_by_dedupe_key(
        self, run: VisualExtractionRunInput
    ) -> VisualExtractionRun | None:
        """Return the active run matching the full dedupe key, or ``None``.

        "Active" means exactly the dedupe index predicate
        ``status IN ('pending', 'processing')`` (§4.1). Terminal runs are
        never returned: they are only continued by inserting a new run.
        Does not commit.
        """
        result = await self._session.execute(
            select(VisualExtractionRun).where(
                VisualExtractionRun.document_id == run.document_id,
                VisualExtractionRun.source_extraction_id == run.source_extraction_id,
                VisualExtractionRun.extractor_name == run.extractor_name,
                VisualExtractionRun.extractor_version == run.extractor_version,
                VisualExtractionRun.input_sha256 == run.input_sha256,
                VisualExtractionRun.engine_params_sha256 == run.engine_params_sha256,
                VisualExtractionRun.status.in_(_ACTIVE_STATUSES),
            )
        )
        return result.scalar_one_or_none()

    async def list_for_document(self, document_id: int) -> list[VisualExtractionRun]:
        """Return all runs of one document, oldest first.

        Ordering is ``id`` ascending: a stable chronological order including
        historical re-runs of terminal runs (§4.1). Does not commit.
        """
        result = await self._session.execute(
            select(VisualExtractionRun)
            .where(VisualExtractionRun.document_id == document_id)
            .order_by(VisualExtractionRun.id)
        )
        return list(result.scalars())

    @staticmethod
    def _run_row(run: VisualExtractionRunInput) -> dict[str, object]:
        """Render the enqueue input into an INSERT row with pending status.

        The engine-params snapshot is copied into a plain dict so only plain
        data reaches the JSONB serializer. ``status`` is set explicitly to
        ``pending`` so the row provably participates in the dedupe index.
        """
        return {
            "document_id": run.document_id,
            "source_extraction_id": run.source_extraction_id,
            "extractor_name": run.extractor_name,
            "extractor_version": run.extractor_version,
            "input_sha256": run.input_sha256,
            "engine_params_sha256": run.engine_params_sha256,
            "engine_params": dict(run.engine_params),
            "status": VisualExtractionRunStatus.PENDING.value,
            "page_count": run.page_count,
        }

    # ------------------------------------------------------------------
    # Lifecycle transitions (worker semantics; V6 orchestrates them)
    # ------------------------------------------------------------------
    #
    # Every mutation is a single conditional UPDATE carrying the documented
    # guard (``id`` + expected status + ``processing_token``); zero matched
    # rows always means "someone else owns or moved this row" and the loser
    # receives ``None`` without writing. None of these methods commit.

    async def claim_run(
        self,
        run_id: int,
        token: str,
        lease_expires_at: datetime,
    ) -> VisualExtractionRun | None:
        """Atomically claim a ``pending`` run for a worker attempt.

        ``UPDATE ... SET status='processing', processing_token=:token,
        attempts=attempts+1, lease_expires_at=:lease WHERE id=:id AND
        status='pending' AND processing_token IS NULL RETURNING ...``: the
        claim succeeds for exactly one concurrent caller and ``attempts`` is
        incremented exactly once per successful claim. Error fields are never
        touched by a claim. Does not commit.
        """
        result = await self._session.execute(
            update(VisualExtractionRun)
            .where(
                VisualExtractionRun.id == run_id,
                VisualExtractionRun.status == VisualExtractionRunStatus.PENDING.value,
                VisualExtractionRun.processing_token.is_(None),
            )
            .values(
                status=VisualExtractionRunStatus.PROCESSING.value,
                processing_token=token,
                lease_expires_at=lease_expires_at,
                attempts=VisualExtractionRun.attempts + 1,
            )
            .returning(VisualExtractionRun)
        )
        return result.scalar_one_or_none()

    async def renew_lease(
        self,
        run_id: int,
        token: str,
        lease_expires_at: datetime,
    ) -> VisualExtractionRun | None:
        """Extend the lease of the still-owning attempt (heartbeat).

        Guarded by ``id`` + ``status='processing'`` + ``processing_token``:
        a worker that lost ownership renews zero rows and receives ``None``.
        Does not commit.
        """
        result = await self._session.execute(
            update(VisualExtractionRun)
            .where(
                VisualExtractionRun.id == run_id,
                VisualExtractionRun.status == VisualExtractionRunStatus.PROCESSING.value,
                VisualExtractionRun.processing_token == token,
            )
            .values(lease_expires_at=lease_expires_at)
            .returning(VisualExtractionRun)
        )
        return result.scalar_one_or_none()

    async def complete_run(
        self,
        run_id: int,
        token: str,
        *,
        asset_count: int,
        warnings: Sequence[Mapping[str, Any]] | None = None,
    ) -> VisualExtractionRun | None:
        """Persist the ``completed`` outcome of the token-owning attempt.

        Guarded by ``id`` + ``status='processing'`` + *token*: a stale
        attempt matches zero rows and returns ``None``. On success the token
        and lease are cleared, stale error fields are removed, ``asset_count``
        records the persisted asset total and ``completed_at`` is set by the
        database clock — the unambiguous completion marker of §4.1
        (``ck_visual_extraction_runs_completed_at`` enforces the invariant).

        *warnings* (Task 07.4-V2) optionally writes the run-level warning
        entries (stable codes, e.g. per-image failures or
        ``asset_limit_reached``) in the same guarded UPDATE; ``None`` leaves
        the column untouched. Does not commit.
        """
        values: dict[str, object] = {
            "status": VisualExtractionRunStatus.COMPLETED.value,
            "processing_token": None,
            "lease_expires_at": None,
            "error_code": None,
            "error_message": None,
            "asset_count": asset_count,
            "completed_at": func.now(),
        }
        if warnings is not None:
            values["warnings"] = [dict(warning) for warning in warnings]
        result = await self._session.execute(
            update(VisualExtractionRun)
            .where(
                VisualExtractionRun.id == run_id,
                VisualExtractionRun.status == VisualExtractionRunStatus.PROCESSING.value,
                VisualExtractionRun.processing_token == token,
            )
            .values(**values)
            .returning(VisualExtractionRun)
        )
        return result.scalar_one_or_none()

    async def fail_run(
        self,
        run_id: int,
        token: str,
        error_code: str,
        error_message: str,
    ) -> VisualExtractionRun | None:
        """Record the ``failed`` outcome of the token-owning attempt.

        Guarded by *token* like :meth:`complete_run`: an attempt whose
        ownership was replaced leaves the run untouched and returns ``None``.
        On success the status becomes ``failed``, the token and lease are
        cleared and the stable error fields are written. Does not commit.
        """
        result = await self._session.execute(
            update(VisualExtractionRun)
            .where(
                VisualExtractionRun.id == run_id,
                VisualExtractionRun.status == VisualExtractionRunStatus.PROCESSING.value,
                VisualExtractionRun.processing_token == token,
            )
            .values(
                status=VisualExtractionRunStatus.FAILED.value,
                processing_token=None,
                lease_expires_at=None,
                error_code=error_code,
                error_message=error_message,
            )
            .returning(VisualExtractionRun)
        )
        return result.scalar_one_or_none()

    async def list_claimable_run_ids(self, limit: int = 1) -> list[int]:
        """Return ids of ``pending`` runs, oldest first (claim candidates).

        Only ``pending`` rows are ever candidates: a ``failed`` run is
        terminal for polling, and an expired ``processing`` run becomes
        claimable exclusively through :meth:`recover_expired_leases`. Does
        not commit.
        """
        result = await self._session.execute(
            select(VisualExtractionRun.id)
            .where(VisualExtractionRun.status == VisualExtractionRunStatus.PENDING.value)
            .order_by(VisualExtractionRun.created_at, VisualExtractionRun.id)
            .limit(limit)
        )
        return list(result.scalars())

    async def recover_expired_leases(
        self,
        now: datetime,
        *,
        max_attempts: int,
        terminal_error_code: str,
        terminal_error_message: str,
    ) -> list[VisualExtractionRun]:
        """Atomically recover processing attempts whose lease has expired.

        One conditional UPDATE clears the stale token and lease for every
        ``processing`` row with ``lease_expires_at < now``: rows below the
        retry budget return to ``pending`` (asset persistence is atomic per
        attempt, so no partial assets exist and the next claim simply starts
        the run over), rows at or above it move to ``failed``. Both branches
        record *terminal_error_code* as the interruption reason. Because the
        token is cleared, the abandoned worker can no longer persist
        anything. Does not commit.
        """
        below_budget = VisualExtractionRun.attempts < max_attempts
        result = await self._session.execute(
            update(VisualExtractionRun)
            .where(
                VisualExtractionRun.status == VisualExtractionRunStatus.PROCESSING.value,
                VisualExtractionRun.processing_token.is_not(None),
                VisualExtractionRun.lease_expires_at.is_not(None),
                VisualExtractionRun.lease_expires_at < now,
            )
            .values(
                status=case(
                    (below_budget, VisualExtractionRunStatus.PENDING.value),
                    else_=VisualExtractionRunStatus.FAILED.value,
                ),
                processing_token=None,
                lease_expires_at=None,
                error_code=terminal_error_code,
                error_message=terminal_error_message,
            )
            .returning(VisualExtractionRun)
        )
        return list(result.scalars())

    async def release_claim(
        self,
        run_id: int,
        token: str,
        *,
        max_attempts: int,
        terminal_error_code: str,
        terminal_error_message: str,
    ) -> VisualExtractionRun | None:
        """Best-effort token-guarded release of a claim after shutdown.

        Only the owning attempt releases. A below-budget attempt returns to
        ``pending`` so a drained run resumes instead of burning progress; an
        attempt that already exhausted the budget moves to ``failed``. Both
        branches record the interruption code. Returns ``None`` when the
        token no longer matches. Does not commit.
        """
        below_budget = VisualExtractionRun.attempts < max_attempts
        result = await self._session.execute(
            update(VisualExtractionRun)
            .where(
                VisualExtractionRun.id == run_id,
                VisualExtractionRun.status == VisualExtractionRunStatus.PROCESSING.value,
                VisualExtractionRun.processing_token == token,
            )
            .values(
                status=case(
                    (below_budget, VisualExtractionRunStatus.PENDING.value),
                    else_=VisualExtractionRunStatus.FAILED.value,
                ),
                processing_token=None,
                lease_expires_at=None,
                error_code=terminal_error_code,
                error_message=terminal_error_message,
            )
            .returning(VisualExtractionRun)
        )
        return result.scalar_one_or_none()

    async def reschedule_failed_run(
        self,
        run_id: int,
        *,
        error_code: str,
        max_attempts: int,
    ) -> VisualExtractionRun | None:
        """Requeue a freshly failed run for one more automatic attempt.

        Guarded by ``status='failed'`` + ``error_code`` + ``attempts <
        max_attempts`` + ``processing_token IS NULL``: only a failure that
        the token-owning attempt just recorded with a retryable code can be
        requeued, and a run that already exhausted the budget stays
        ``failed``. The error fields are **kept** (they document why the run
        was requeued and remain visible while it retries). Does not commit.
        """
        result = await self._session.execute(
            update(VisualExtractionRun)
            .where(
                VisualExtractionRun.id == run_id,
                VisualExtractionRun.status == VisualExtractionRunStatus.FAILED.value,
                VisualExtractionRun.error_code == error_code,
                VisualExtractionRun.attempts < max_attempts,
                VisualExtractionRun.processing_token.is_(None),
            )
            .values(status=VisualExtractionRunStatus.PENDING.value)
            .returning(VisualExtractionRun)
        )
        return result.scalar_one_or_none()


class VisualAssetRepository:
    """Append-only database persistence for visual assets (§4.2).

    Insert and read operations only: assets are immutable after creation, so
    this class intentionally exposes no update or delete method. The caller
    owns transaction boundaries; nothing here commits.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def insert_asset(self, run_id: int, asset: VisualAssetInput) -> VisualAsset:
        """Insert one immutable asset row for a run.

        Plain insert: a ``(run_id, page_number, ordinal)`` collision surfaces
        as ``IntegrityError`` — unlike segment persistence, an asset placement
        conflict is a caller bug (deterministic order must be assigned by the
        extractor), not an idempotent retry, so it must abort loudly. Does
        not commit.
        """
        insert_stmt = (
            pg_insert(VisualAsset).values(self._asset_row(run_id, asset)).returning(VisualAsset)
        )
        result = await self._session.execute(insert_stmt)
        return result.scalar_one()

    async def insert_assets(
        self, run_id: int, assets: Sequence[VisualAssetInput]
    ) -> list[VisualAsset]:
        """Batch-insert asset rows in input order.

        An empty batch is a no-op returning ``[]``. Placement collisions
        surface as ``IntegrityError`` (see :meth:`insert_asset`). Does not
        commit.
        """
        if not assets:
            return []
        insert_stmt = (
            pg_insert(VisualAsset)
            .values([self._asset_row(run_id, asset) for asset in assets])
            .returning(VisualAsset)
        )
        result = await self._session.execute(insert_stmt)
        return list(result.scalars())

    async def get_asset(self, asset_id: int) -> VisualAsset | None:
        """Return the asset with the given primary key, or ``None``. Does not commit."""
        return await self._session.get(VisualAsset, asset_id)

    async def list_for_run(
        self,
        run_id: int,
        page: int = 1,
        per_page: int = 20,
    ) -> tuple[list[VisualAsset], int]:
        """Return one page of a run's assets plus the total count.

        Ordering is ``page_number`` then ``ordinal`` ascending — the
        deterministic reading order of §4.2. Pagination is 1-based and
        validated here (``page >= 1``, ``1 <= per_page <= 100``), mirroring
        ``TranslationRepository.list_segments_page``. Does not commit.
        """
        if page < 1:
            raise ValueError(f"page must be >= 1, got {page}")
        if per_page < 1 or per_page > _MAX_PER_PAGE:
            raise ValueError(f"per_page must be in 1..{_MAX_PER_PAGE}, got {per_page}")

        joined = select(VisualAsset).where(VisualAsset.run_id == run_id)
        total: int = (
            await self._session.scalar(select(func.count()).select_from(joined.subquery())) or 0
        )
        result = await self._session.execute(
            joined.order_by(VisualAsset.page_number, VisualAsset.ordinal)
            .offset((page - 1) * per_page)
            .limit(per_page)
        )
        items = list(result.scalars())
        return items, total

    async def count_for_run(self, run_id: int) -> int:
        """Return how many assets are persisted for one run. Does not commit."""
        count = await self._session.scalar(
            select(func.count()).select_from(VisualAsset).where(VisualAsset.run_id == run_id)
        )
        return count or 0

    @staticmethod
    def _asset_row(run_id: int, asset: VisualAssetInput) -> dict[str, object]:
        """Render one asset input into an INSERT row.

        JSON containers are copied into plain dicts/lists so only plain data
        reaches the JSONB serializer; ``bbox`` stays ``None`` when placement
        is unknown (never fabricated).
        """
        return {
            "run_id": run_id,
            "page_number": asset.page_number,
            "ordinal": asset.ordinal,
            "method": asset.method,
            "asset_type": asset.asset_type,
            "type_source": asset.type_source,
            "type_confidence": asset.type_confidence,
            "bbox": list(asset.bbox) if asset.bbox is not None else None,
            "page_rotation": asset.page_rotation,
            "pixel_width": asset.pixel_width,
            "pixel_height": asset.pixel_height,
            "mime_type": asset.mime_type,
            "file_size_bytes": asset.file_size_bytes,
            "content_sha256": asset.content_sha256,
            "storage_key": asset.storage_key,
            "source_xref": asset.source_xref,
            "caption_text": asset.caption_text,
            "caption_number": asset.caption_number,
            "caption_kind": asset.caption_kind,
            "caption_confidence": asset.caption_confidence,
            "caption_position": asset.caption_position,
            "caption_provenance": (
                dict(asset.caption_provenance) if asset.caption_provenance is not None else None
            ),
            "group_key": asset.group_key,
            "ambiguity_flags": list(asset.ambiguity_flags),
            "warnings": [dict(warning) for warning in asset.warnings],
        }
