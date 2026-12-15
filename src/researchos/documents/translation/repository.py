"""PostgreSQL persistence for the EN→RU translation engine (Task 06.4).

Implements the atomic persistence primitives of ``docs/translation_design.md``
§8 for :class:`~researchos.documents.translation.models.TranslationRun` (the
mutable worker lifecycle row) and
:class:`~researchos.documents.translation.models.TranslatedSegment` (the
immutable append-only segment artifacts).

Scope boundaries:

- Enqueue deduplication (§8.2) reuses the existing partial unique index
  ``uq_translation_runs_active_dedupe`` as the only dedupe mechanism. The
  race-safe pattern is a single ``INSERT ... ON CONFLICT DO NOTHING`` against
  that index plus a fallback re-read of the existing active run, mirroring
  :class:`~researchos.documents.structuring.repository.
  StructuredExtractionRepository.create`. A dedupe conflict is therefore a
  normal typed result, never an unhandled ``IntegrityError``, and the caller's
  transaction stays usable (no rollback needed inside this class).
- Segment persistence is atomic with the ``translated_count`` progress
  counter (§8.4, §11.4): the segment INSERT and the relative counter UPDATE
  run in the caller's transaction, the counter increments only for actually
  inserted rows and is SQL-guarded so it can never exceed ``segment_count``.
  When the worker supplies its ``ownership_token`` (§11.4.3), the same
  transaction additionally probes ownership (``id + status='processing' +
  token`` under ``FOR UPDATE``) before the INSERT, so a stale worker commits
  nothing.
- The worker lifecycle primitives (claim/renew/recover/complete/fail/
  release/reschedule, Task 06.6) live here next to the other run-row SQL:
  every transition is a single conditional UPDATE carrying the documented
  guard, mirroring ``DocumentRepository``. Orchestration (when and why a
  transition runs) belongs to ``TranslationWorker``, never to this class.
- Like every other repository here, this class never commits or rolls back:
  transaction boundaries belong to the caller (the future service/worker).

No update or delete operation exists for segments: they are immutable after
creation by contract (§8.3), and the class intentionally exposes no method
that could bypass that rule.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import case, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from .dto import SOURCE_LANGUAGE, TARGET_LANGUAGE
from .exceptions import TranslationOwnershipLostError
from .models import TranslatedSegment, TranslationRun, TranslationRunStatus

_MAX_PER_PAGE = 100

# Bounded retry budget for the historical re-run case of §8.2: after a dedupe
# conflict, the winning active run may already be terminal by the time the
# fallback re-read executes (the partial index no longer covers it), so the
# insert is retried as a new run a bounded number of times before failing.
_MAX_ACTIVE_INSERT_ATTEMPTS = 3

# Predicate of the ``uq_translation_runs_active_dedupe`` partial unique index,
# rendered from the status enum so it always matches ``models.py`` exactly.
# PostgreSQL requires the ON CONFLICT arbiter predicate to imply the index
# predicate, so this exact text is reused as the conflict target.
_ACTIVE_STATUS_LIST = ", ".join(
    f"'{status.value}'"
    for status in (TranslationRunStatus.PENDING, TranslationRunStatus.PROCESSING)
)
_ACTIVE_STATUS_PREDICATE = f"status IN ({_ACTIVE_STATUS_LIST})"

# The full dedupe key: index columns of ``uq_translation_runs_active_dedupe``
# and the application-level key of §8.2 are the same set, in the same order.
_DEDUPE_KEY_COLUMNS = [
    "source_extraction_id",
    "provider_name",
    "provider_version",
    "model_name",
    "input_sha256",
    "glossary_sha256",
    "provider_params_sha256",
]

# Statuses covered by the dedupe index; a run in any other status is terminal
# and never matches an active-run lookup (§8.2, §8.2.2).
_ACTIVE_STATUSES = (TranslationRunStatus.PENDING, TranslationRunStatus.PROCESSING)


@dataclass(frozen=True, slots=True)
class TranslationRunInput:
    """All persisted fields needed to enqueue one :class:`TranslationRun`.

    Carries the complete generation identity snapshot of §8.2/§8.2.1: the
    provider name/version, the effective model, the canonical input/glossary/
    provider-params hashes and the frozen glossary and provider-params
    snapshots. Runtime-only material (API keys, endpoints) is never part of
    this contract. The fixed milestone language pair defaults to ``en``/``ru``
    (:data:`~researchos.documents.translation.dto.SOURCE_LANGUAGE` /
    :data:`~researchos.documents.translation.dto.TARGET_LANGUAGE`).
    """

    source_extraction_id: int
    provider_name: str
    provider_version: str
    model_name: str
    input_sha256: str
    glossary_sha256: str
    provider_params_sha256: str
    segment_count: int
    source_language: str = SOURCE_LANGUAGE
    target_language: str = TARGET_LANGUAGE
    # Frozen normalized glossary snapshot (§6.1); may be empty.
    glossary: Sequence[Mapping[str, Any]] = ()
    # Complete output-affecting parameter snapshot (§8.2.1).
    provider_params: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class TranslatedSegmentInput:
    """One immutable segment row to persist for a run (§8.3).

    ``kind`` must be a valid :class:`~researchos.documents.translation.models.
    SegmentKind` value; the database CHECK constraints enforce the kind/
    paragraph_index coherence (``ck_translated_segments_kind_index``) and the
    positional uniqueness rules. Domain validation of these fields belongs to
    ``translation.validation``, not to the repository.
    """

    paragraph_id: str
    section_position: int
    kind: str
    paragraph_index: int
    source_text: str
    section_id: str
    translated_text: str
    # Verbatim SourceSpan list of the paragraph, copied not recomputed (§4.4).
    source_spans: Sequence[Mapping[str, Any]] = ()
    preservation_flags: Mapping[str, Any] = field(default_factory=dict)
    warnings: Sequence[Mapping[str, Any]] = ()


class TranslationRepository:
    """Database persistence operations for translation runs and segments.

    All methods operate on the injected session without committing or rolling
    back; the caller (the future ``TranslationService`` / ``TranslationWorker``)
    owns transaction boundaries. Results are ORM entities and typed tuples —
    raw SQLAlchemy ``Result`` objects never escape this class.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ------------------------------------------------------------------
    # TranslationRun
    # ------------------------------------------------------------------

    async def create(self, run: TranslationRunInput) -> TranslationRun:
        """Insert a new run row with ``pending`` status.

        Plain insert without a conflict clause: a duplicate active dedupe key
        surfaces as ``IntegrityError`` from the partial unique index and an
        invalid ``source_extraction_id`` likewise — both abort the caller's
        transaction, which the caller must handle (rollback or propagate).
        Use :meth:`create_or_reuse_active` for race-safe enqueue dedupe.
        Does not commit.
        """
        insert_stmt = pg_insert(TranslationRun).values(self._run_row(run)).returning(TranslationRun)
        result = await self._session.execute(insert_stmt)
        inserted = result.scalar_one()
        return inserted

    async def get_by_id(self, run_id: int) -> TranslationRun | None:
        """Return the run with the given primary key, or ``None``.

        Does not commit or raise HTTP-style exceptions.
        """
        return await self._session.get(TranslationRun, run_id)

    async def get_for_extraction(
        self, run_id: int, source_extraction_id: int
    ) -> TranslationRun | None:
        """Return the run only if it belongs to the given source artifact.

        Ownership check of §8.1: a run always belongs to exactly one concrete
        ``StructuredExtraction``. Returns ``None`` for a run id that exists
        under a different extraction and for a missing run id alike, so the
        caller cannot distinguish (and cannot leak) another artifact's runs.
        Does not commit.
        """
        result = await self._session.execute(
            select(TranslationRun).where(
                TranslationRun.id == run_id,
                TranslationRun.source_extraction_id == source_extraction_id,
            )
        )
        return result.scalar_one_or_none()

    async def get_active_by_dedupe_key(self, run: TranslationRunInput) -> TranslationRun | None:
        """Return the active run matching the full dedupe key, or ``None``.

        "Active" means exactly the dedupe index predicate
        ``status IN ('pending', 'processing')`` (§8.2). Terminal runs are
        never returned: they are only continued by inserting a new run
        (§8.2.2). Does not commit.
        """
        result = await self._session.execute(
            select(TranslationRun).where(
                TranslationRun.source_extraction_id == run.source_extraction_id,
                TranslationRun.provider_name == run.provider_name,
                TranslationRun.provider_version == run.provider_version,
                TranslationRun.model_name == run.model_name,
                TranslationRun.input_sha256 == run.input_sha256,
                TranslationRun.glossary_sha256 == run.glossary_sha256,
                TranslationRun.provider_params_sha256 == run.provider_params_sha256,
                TranslationRun.status.in_(_ACTIVE_STATUSES),
            )
        )
        return result.scalar_one_or_none()

    async def list_for_extraction(self, source_extraction_id: int) -> list[TranslationRun]:
        """Return all runs of one source artifact, oldest first.

        Ordering is ``id`` ascending: a stable chronological order including
        historical re-runs of terminal runs (§8.2.2). Does not commit.
        """
        result = await self._session.execute(
            select(TranslationRun)
            .where(TranslationRun.source_extraction_id == source_extraction_id)
            .order_by(TranslationRun.id)
        )
        return list(result.scalars())

    async def create_or_reuse_active(self, run: TranslationRunInput) -> tuple[TranslationRun, bool]:
        """Race-safe enqueue: insert an active run or reuse the existing one.

        A single ``INSERT ... ON CONFLICT (dedupe key) WHERE status IN
        ('pending','processing') DO NOTHING ... RETURNING`` against
        ``uq_translation_runs_active_dedupe`` implements first-write-wins
        dedupe (§8.2): ``inserted`` is ``True`` exactly when this call created
        the run. A dedupe conflict never raises ``IntegrityError`` and never
        aborts the caller's transaction — the statement simply skips, and the
        fallback SELECT re-reads the existing active run under READ COMMITTED
        (PostgreSQL serializes the conflicting speculative insert, so by the
        time this statement returns the winner has committed or aborted).

        If the re-read finds nothing, the winner became terminal between the
        collision and this read (the partial index no longer covers it), which
        is the historical re-run case of §8.2: the insert is retried as a new
        run within bounded attempts. Exhausting the budget indicates an
        unexpected race and raises ``RuntimeError``; the caller rolls back.

        Unrelated integrity failures (invalid foreign key, CHECK violation)
        are not targeted by the conflict clause and propagate as
        ``IntegrityError``. Does not commit.
        """
        row = self._run_row(run)
        for _ in range(_MAX_ACTIVE_INSERT_ATTEMPTS):
            insert_stmt = (
                pg_insert(TranslationRun)
                .values(row)
                .on_conflict_do_nothing(
                    index_elements=_DEDUPE_KEY_COLUMNS,
                    index_where=text(_ACTIVE_STATUS_PREDICATE),
                )
                .returning(TranslationRun)
            )
            result = await self._session.execute(insert_stmt)
            inserted = result.scalar_one_or_none()
            if inserted is not None:
                return inserted, True

            existing = await self.get_active_by_dedupe_key(run)
            if existing is not None:
                return existing, False
            # No active run and no insert: the colliding run went terminal in
            # between. Retry the insert as a historical re-run (§8.2.2); the
            # loop is bounded so a pathological race fails loudly instead of
            # spinning forever.

        raise RuntimeError(
            "translation run insert kept losing the active-dedupe race "
            f"(source_extraction_id={run.source_extraction_id}, "
            f"model={run.model_name})"
        )

    @staticmethod
    def _run_row(run: TranslationRunInput) -> dict[str, object]:
        """Render the enqueue input into an INSERT row with pending status.

        JSON containers are copied into plain dicts/lists so only plain data
        reaches the JSONB serializer. ``status`` is set explicitly to
        ``pending`` so the row provably participates in the dedupe index.
        """
        return {
            "source_extraction_id": run.source_extraction_id,
            "provider_name": run.provider_name,
            "provider_version": run.provider_version,
            "model_name": run.model_name,
            "source_language": run.source_language,
            "target_language": run.target_language,
            "input_sha256": run.input_sha256,
            "glossary_sha256": run.glossary_sha256,
            "glossary": [dict(entry) for entry in run.glossary],
            "provider_params": dict(run.provider_params),
            "provider_params_sha256": run.provider_params_sha256,
            "status": TranslationRunStatus.PENDING.value,
            "segment_count": run.segment_count,
        }

    # ------------------------------------------------------------------
    # TranslatedSegment (immutable, append-only)
    # ------------------------------------------------------------------

    async def insert_segment(
        self,
        run_id: int,
        segment: TranslatedSegmentInput,
        *,
        ownership_token: str | None = None,
    ) -> tuple[TranslatedSegment, bool]:
        """Insert one segment and increment the run counter atomically.

        When *ownership_token* is given (the worker path, §11.4.3), the
        transaction first executes a ``SELECT ... FOR UPDATE`` ownership
        probe guarded by ``id + status='processing' + token``: zero matched
        rows raises :class:`TranslationOwnershipLostError` before anything is
        written, and the row lock held until commit prevents a concurrent
        lease recovery from clearing the token mid-transaction — so an
        ``INSERT`` can never commit without ownership. Without a token the
        probe is skipped (the API/service-level path keeps its existing
        behavior).

        ``INSERT ... ON CONFLICT DO NOTHING ... RETURNING`` covers both
        unique constraints (``uq_translated_segments_paragraph_id`` and
        ``uq_translated_segments_position``): an existing row is never
        overwritten, and a conflicting insert is an explicit result
        ``(existing_segment, False)`` — never a silent rewrite of source or
        translated text, and never a counter increment (§8.3). On a genuine
        insert, the relative ``translated_count`` UPDATE runs in the same
        caller transaction and is SQL-guarded by
        ``translated_count + 1 <= segment_count``, so segment and counter can
        never diverge and the counter can never exceed ``segment_count``; a
        violated guard raises ``RuntimeError`` and the caller rolls the whole
        unit of work back. Does not commit.
        """
        if ownership_token is not None:
            await self._assert_run_ownership_for_update(run_id, ownership_token)
        insert_stmt = (
            pg_insert(TranslatedSegment)
            .values(self._segment_row(run_id, segment))
            .on_conflict_do_nothing()
            .returning(TranslatedSegment)
        )
        result = await self._session.execute(insert_stmt)
        inserted = result.scalar_one_or_none()
        if inserted is not None:
            await self._increment_translated_count(run_id, 1)
            return inserted, True

        # Conflict: resolve the surviving row explicitly so the duplicate is a
        # typed result, not an exception and not a silent overwrite.
        existing = await self.get_segment(run_id, segment.paragraph_id)
        if existing is None:
            # Same position, different identity key: the positional unique
            # constraint rejected the insert instead of the identity one.
            existing = await self._get_segment_by_position(
                run_id, segment.section_position, segment.paragraph_index
            )
        if existing is None:
            raise RuntimeError(
                f"translated segment missing after conflicting insert "
                f"(run_id={run_id}, paragraph_id={segment.paragraph_id})"
            )
        return existing, False

    async def insert_segments(
        self, run_id: int, segments: Sequence[TranslatedSegmentInput]
    ) -> tuple[list[TranslatedSegment], int]:
        """Batch-insert segments, incrementing the counter per inserted row.

        Duplicate ``paragraph_id`` keys within the batch are collapsed keeping
        the first occurrence (mirroring ``PaperRepository.save_many``); rows
        conflicting with existing rows or with earlier rows of the same
        statement are skipped by ``ON CONFLICT DO NOTHING``. The counter is
        incremented by the number of rows the statement actually inserted, so
        duplicates never inflate it. Returns the surviving rows in
        first-occurrence input order plus the inserted count. An empty batch
        is a no-op returning ``([], 0)``. Does not commit.
        """
        if not segments:
            return [], 0

        unique: dict[str, TranslatedSegmentInput] = {}
        for segment in segments:
            unique.setdefault(segment.paragraph_id, segment)

        insert_stmt = (
            pg_insert(TranslatedSegment)
            .values([self._segment_row(run_id, segment) for segment in unique.values()])
            .on_conflict_do_nothing()
            .returning(TranslatedSegment)
        )
        result = await self._session.execute(insert_stmt)
        inserted_rows = list(result.scalars())
        if inserted_rows:
            await self._increment_translated_count(run_id, len(inserted_rows))

        fetched = await self._session.execute(
            select(TranslatedSegment).where(
                TranslatedSegment.run_id == run_id,
                TranslatedSegment.paragraph_id.in_(list(unique)),
            )
        )
        by_paragraph_id: dict[str, TranslatedSegment] = {
            row.paragraph_id: row for row in fetched.scalars()
        }
        missing = [paragraph_id for paragraph_id in unique if paragraph_id not in by_paragraph_id]
        if missing:
            raise RuntimeError(
                f"{len(missing)} translated segment(s) missing after bulk insert "
                f"(run_id={run_id}, keys: {missing[:5]}{'...' if len(missing) > 5 else ''})"
            )
        return [by_paragraph_id[paragraph_id] for paragraph_id in unique], len(inserted_rows)

    async def get_segment(self, run_id: int, paragraph_id: str) -> TranslatedSegment | None:
        """Return the segment of one run by its identity key, or ``None``.

        Does not commit.
        """
        result = await self._session.execute(
            select(TranslatedSegment).where(
                TranslatedSegment.run_id == run_id,
                TranslatedSegment.paragraph_id == paragraph_id,
            )
        )
        return result.scalar_one_or_none()

    async def list_segments(self, run_id: int) -> list[TranslatedSegment]:
        """Return all segments of one run in the total order of §4.3.

        Ordering is ``section_position`` then ``paragraph_index`` ascending
        (the heading segment of each section sorts first via ``-1``). Does not
        commit.
        """
        result = await self._session.execute(
            select(TranslatedSegment)
            .where(TranslatedSegment.run_id == run_id)
            .order_by(TranslatedSegment.section_position, TranslatedSegment.paragraph_index)
        )
        return list(result.scalars())

    async def list_segments_page(
        self,
        run_id: int,
        page: int = 1,
        per_page: int = 20,
    ) -> tuple[list[TranslatedSegment], int]:
        """Return one page of a run's segments plus the total count.

        Same total order as :meth:`list_segments`. Pagination is 1-based and
        validated here (``page >= 1``, ``1 <= per_page <= 100``), mirroring
        ``StructuredExtractionRepository.list_by_document``. Does not commit.
        """
        if page < 1:
            raise ValueError(f"page must be >= 1, got {page}")
        if per_page < 1 or per_page > _MAX_PER_PAGE:
            raise ValueError(f"per_page must be in 1..{_MAX_PER_PAGE}, got {per_page}")

        joined = select(TranslatedSegment).where(TranslatedSegment.run_id == run_id)
        total: int = (
            await self._session.scalar(select(func.count()).select_from(joined.subquery())) or 0
        )
        result = await self._session.execute(
            joined.order_by(TranslatedSegment.section_position, TranslatedSegment.paragraph_index)
            .offset((page - 1) * per_page)
            .limit(per_page)
        )
        items = list(result.scalars())
        return items, total

    async def count_segments(self, run_id: int) -> int:
        """Return how many segments are persisted for one run. Does not commit."""
        count = await self._session.scalar(
            select(func.count())
            .select_from(TranslatedSegment)
            .where(TranslatedSegment.run_id == run_id)
        )
        return count or 0

    # ------------------------------------------------------------------
    # Worker lifecycle (Task 06.6, design contract §11.1/§11.3/§11.4)
    # ------------------------------------------------------------------
    #
    # Every mutation is a single conditional UPDATE carrying the documented
    # guard (``id`` + expected status + ``processing_token``); zero matched
    # rows always means "someone else owns or moved this row" and the loser
    # receives ``None`` without writing. None of these methods commit.

    async def list_claimable_run_ids(self, limit: int = 1) -> list[int]:
        """Return ids of ``pending`` runs, oldest first (claim candidates).

        Only ``pending`` rows are ever candidates (§11.1): a ``failed`` run
        is terminal for polling and an expired ``processing`` run becomes
        claimable exclusively through :meth:`recover_expired_leases`. Does
        not commit.
        """
        result = await self._session.execute(
            select(TranslationRun.id)
            .where(TranslationRun.status == TranslationRunStatus.PENDING.value)
            .order_by(TranslationRun.created_at, TranslationRun.id)
            .limit(limit)
        )
        return list(result.scalars())

    async def claim_run(
        self,
        run_id: int,
        token: str,
        lease_expires_at: datetime,
    ) -> TranslationRun | None:
        """Atomically claim a ``pending`` run for a worker attempt.

        ``UPDATE ... SET status='processing', processing_token=:token,
        attempts=attempts+1, lease_expires_at=:lease WHERE id=:id AND
        status='pending' AND processing_token IS NULL RETURNING ...``: the
        claim succeeds for exactly one concurrent caller (the loser's UPDATE
        re-evaluates the predicate under READ COMMITTED and matches zero
        rows), and ``attempts`` is incremented exactly once per successful
        claim. Error fields are never touched by a claim (§11.3). Does not
        commit.
        """
        result = await self._session.execute(
            update(TranslationRun)
            .where(
                TranslationRun.id == run_id,
                TranslationRun.status == TranslationRunStatus.PENDING.value,
                TranslationRun.processing_token.is_(None),
            )
            .values(
                status=TranslationRunStatus.PROCESSING.value,
                processing_token=token,
                lease_expires_at=lease_expires_at,
                attempts=TranslationRun.attempts + 1,
            )
            .returning(TranslationRun)
        )
        return result.scalar_one_or_none()

    async def renew_lease(
        self,
        run_id: int,
        token: str,
        lease_expires_at: datetime,
    ) -> TranslationRun | None:
        """Extend the lease of the still-owning attempt (heartbeat).

        Guarded by ``id`` + ``status='processing'`` + ``processing_token``:
        a worker that lost ownership (token replaced or recovered) renews
        zero rows and receives ``None``, its signal to stop treating itself
        as owner. Does not commit.
        """
        result = await self._session.execute(
            update(TranslationRun)
            .where(
                TranslationRun.id == run_id,
                TranslationRun.status == TranslationRunStatus.PROCESSING.value,
                TranslationRun.processing_token == token,
            )
            .values(lease_expires_at=lease_expires_at)
            .returning(TranslationRun)
        )
        return result.scalar_one_or_none()

    async def owns_run(self, run_id: int, token: str) -> bool:
        """Whether *token* currently owns the processing run *run_id*.

        A cheap read-only ownership probe (no lease extension) used by the
        worker before every segment. Does not commit.
        """
        matched = await self._session.scalar(
            select(TranslationRun.id).where(
                TranslationRun.id == run_id,
                TranslationRun.status == TranslationRunStatus.PROCESSING.value,
                TranslationRun.processing_token == token,
            )
        )
        return matched is not None

    async def recover_expired_leases(
        self,
        now: datetime,
        *,
        max_attempts: int,
        terminal_error_code: str,
        terminal_error_message: str,
    ) -> list[TranslationRun]:
        """Atomically recover processing attempts whose lease has expired.

        One conditional UPDATE clears the stale token and lease for every
        ``processing`` row with ``lease_expires_at < now``: rows below the
        retry budget return to ``pending`` (the next claim resumes from the
        first missing segment), rows at or above it move to ``failed``.
        Both branches record *terminal_error_code* as the reason of the
        interruption (§11.3: a ``processing`` -> ``pending`` requeue records
        the interruption; only a ``failed`` -> ``pending`` reschedule keeps
        the previous fields). Because the token is cleared, the abandoned
        worker can no longer persist anything. Does not commit.
        """
        below_budget = TranslationRun.attempts < max_attempts
        result = await self._session.execute(
            update(TranslationRun)
            .where(
                TranslationRun.status == TranslationRunStatus.PROCESSING.value,
                TranslationRun.processing_token.is_not(None),
                TranslationRun.lease_expires_at.is_not(None),
                TranslationRun.lease_expires_at < now,
            )
            .values(
                status=case(
                    (below_budget, TranslationRunStatus.PENDING.value),
                    else_=TranslationRunStatus.FAILED.value,
                ),
                processing_token=None,
                lease_expires_at=None,
                error_code=terminal_error_code,
                error_message=terminal_error_message,
            )
            .returning(TranslationRun)
        )
        return list(result.scalars())

    async def complete_run(self, run_id: int, token: str) -> TranslationRun | None:
        """Persist the ``completed`` outcome of the token-owning attempt.

        Guarded by ``id`` + ``status='processing'`` + *token*: a stale
        attempt matches zero rows and returns ``None``. On success the token
        and lease are cleared and stale error fields are removed (§11.3).
        Does not commit.
        """
        result = await self._session.execute(
            update(TranslationRun)
            .where(
                TranslationRun.id == run_id,
                TranslationRun.status == TranslationRunStatus.PROCESSING.value,
                TranslationRun.processing_token == token,
            )
            .values(
                status=TranslationRunStatus.COMPLETED.value,
                processing_token=None,
                lease_expires_at=None,
                error_code=None,
                error_message=None,
            )
            .returning(TranslationRun)
        )
        return result.scalar_one_or_none()

    async def fail_run(
        self,
        run_id: int,
        token: str,
        error_code: str,
        error_message: str,
    ) -> TranslationRun | None:
        """Record the ``failed`` outcome of the token-owning attempt.

        Guarded by *token* like :meth:`complete_run`: an attempt whose
        ownership was replaced leaves the run untouched and returns
        ``None``. On success the status becomes ``failed``, the token and
        lease are cleared and the stable error fields are written. Does not
        commit.
        """
        result = await self._session.execute(
            update(TranslationRun)
            .where(
                TranslationRun.id == run_id,
                TranslationRun.status == TranslationRunStatus.PROCESSING.value,
                TranslationRun.processing_token == token,
            )
            .values(
                status=TranslationRunStatus.FAILED.value,
                processing_token=None,
                lease_expires_at=None,
                error_code=error_code,
                error_message=error_message,
            )
            .returning(TranslationRun)
        )
        return result.scalar_one_or_none()

    async def release_claim(
        self,
        run_id: int,
        token: str,
        *,
        max_attempts: int,
        terminal_error_code: str,
        terminal_error_message: str,
    ) -> TranslationRun | None:
        """Best-effort token-guarded release of a claim after shutdown.

        Only the owning attempt releases (§11.4.6). A below-budget attempt
        returns to ``pending`` so a drained run resumes instead of burning
        progress; an attempt that already exhausted the budget moves to
        ``failed``. Both branches record the interruption code (§11.3).
        Returns ``None`` when the token no longer matches. Does not commit.
        """
        below_budget = TranslationRun.attempts < max_attempts
        result = await self._session.execute(
            update(TranslationRun)
            .where(
                TranslationRun.id == run_id,
                TranslationRun.status == TranslationRunStatus.PROCESSING.value,
                TranslationRun.processing_token == token,
            )
            .values(
                status=case(
                    (below_budget, TranslationRunStatus.PENDING.value),
                    else_=TranslationRunStatus.FAILED.value,
                ),
                processing_token=None,
                lease_expires_at=None,
                error_code=terminal_error_code,
                error_message=terminal_error_message,
            )
            .returning(TranslationRun)
        )
        return result.scalar_one_or_none()

    async def reschedule_failed_run(
        self,
        run_id: int,
        *,
        error_code: str,
        max_attempts: int,
    ) -> TranslationRun | None:
        """Requeue a freshly failed run for one more automatic attempt.

        Guarded by ``status='failed'`` + ``error_code`` + ``attempts <
        max_attempts`` + ``processing_token IS NULL``: only a failure that
        the token-owning attempt just recorded with a retryable code can be
        requeued, and a run that already exhausted the budget stays
        ``failed``. The error fields are **kept** (§11.3: they document why
        the run was requeued and remain visible while it retries). Does not
        commit.
        """
        result = await self._session.execute(
            update(TranslationRun)
            .where(
                TranslationRun.id == run_id,
                TranslationRun.status == TranslationRunStatus.FAILED.value,
                TranslationRun.error_code == error_code,
                TranslationRun.attempts < max_attempts,
                TranslationRun.processing_token.is_(None),
            )
            .values(status=TranslationRunStatus.PENDING.value)
            .returning(TranslationRun)
        )
        return result.scalar_one_or_none()

    async def _assert_run_ownership_for_update(self, run_id: int, token: str) -> None:
        """Row-lock the run and verify the worker still owns it (§11.4.3).

        ``SELECT ... FOR UPDATE`` takes the row lock until the surrounding
        transaction commits, so a concurrent lease recovery cannot clear the
        token between the probe and the segment INSERT of the same
        transaction. Zero matched rows means the ownership guard rejected
        this writer: raise before anything is inserted.
        """
        matched = await self._session.scalar(
            select(TranslationRun.id)
            .where(
                TranslationRun.id == run_id,
                TranslationRun.status == TranslationRunStatus.PROCESSING.value,
                TranslationRun.processing_token == token,
            )
            .with_for_update()
        )
        if matched is None:
            raise TranslationOwnershipLostError(
                f"translation run {run_id} is no longer owned by the supplied "
                "processing token; the segment insert was rejected"
            )

    async def _increment_translated_count(self, run_id: int, increment: int) -> None:
        """Relatively bump the progress counter, capped at ``segment_count``.

        The guard lives in the UPDATE predicate (``translated_count + n <=
        segment_count``), so the counter can never exceed ``segment_count``
        even under duplicated or racing writers. Matching zero rows means the
        run is already at its segment budget — an inconsistency the caller
        must see, so ``RuntimeError`` is raised and the caller rolls the whole
        unit of work (including any segment insert of this call) back. The
        worker's ownership guard (§11.4, ``id + status + processing_token``)
        is deliberately not part of this primitive; the worker applies it
        around the transaction that uses these methods.
        """
        result = await self._session.execute(
            update(TranslationRun)
            .where(
                TranslationRun.id == run_id,
                TranslationRun.translated_count + increment <= TranslationRun.segment_count,
            )
            .values(translated_count=TranslationRun.translated_count + increment)
            .returning(TranslationRun.id)
        )
        if result.scalar_one_or_none() is None:
            raise RuntimeError(
                f"translation run {run_id} rejected a progress increment of "
                f"{increment}: translated_count is already at segment_count"
            )

    async def _get_segment_by_position(
        self, run_id: int, section_position: int, paragraph_index: int
    ) -> TranslatedSegment | None:
        """Fetch the surviving row of a positional-uniqueness conflict."""
        result = await self._session.execute(
            select(TranslatedSegment).where(
                TranslatedSegment.run_id == run_id,
                TranslatedSegment.section_position == section_position,
                TranslatedSegment.paragraph_index == paragraph_index,
            )
        )
        return result.scalar_one_or_none()

    @staticmethod
    def _segment_row(run_id: int, segment: TranslatedSegmentInput) -> dict[str, object]:
        """Render one segment input into an INSERT row.

        JSON containers are copied into plain dicts/lists so only plain data
        reaches the JSONB serializer.
        """
        return {
            "run_id": run_id,
            "paragraph_id": segment.paragraph_id,
            "section_position": segment.section_position,
            "kind": segment.kind,
            "paragraph_index": segment.paragraph_index,
            "source_text": segment.source_text,
            "source_spans": [dict(span) for span in segment.source_spans],
            "section_id": segment.section_id,
            "translated_text": segment.translated_text,
            "preservation_flags": dict(segment.preservation_flags),
            "warnings": [dict(warning) for warning in segment.warnings],
        }
