"""Persistent PostgreSQL-backed visual extraction worker (Task 07.4-V6).

The worker is the automatic trigger for the Visual Assets services: it polls
``visual_extraction_runs`` for ``pending`` rows, claims them atomically,
runs one attempt per claimed run with bounded concurrency and recovers
attempts abandoned by crashes (design ``docs/visual_assets_design.md`` §17;
a structural clone of :class:`researchos.documents.processing.worker.
DocumentProcessingWorker` over the visual tables). PostgreSQL is the single
source of truth — no in-memory queue, no external broker.

Dispatcher: a claimed run carries its frozen extractor identity
(``extractor_name`` + ``extractor_version``) and engine-params snapshot. The
worker resolves them **exactly** — ``pypdf-embedded/<version>`` routes to
:class:`VisualExtractionService`, ``pdfplumber-regions/<version>`` to
:class:`RegionExtractionService`; an unresolvable identity (unknown engine or
an unparseable snapshot) fails the run with the stable non-retryable
``extractor_unavailable`` code, mirroring the translation worker's provider
resolution. The run is executed under the limits **recorded at enqueue time**
(``ExtractionLimits.from_engine_params`` /
``RegionExtractionLimits.from_engine_params``), never under newer settings,
so the persisted ``engine_params`` stays the truthful recipe.

Main loop: each pass runs crash recovery of expired leases, then a dispatch
pass that claims at most ``max_concurrency - active`` pending ids (oldest
first), then sleeps for ``poll_interval_seconds`` (or wakes early on
shutdown). A claimed attempt runs Phase B (detection/extraction/
normalization/rendering/storage — blocking, inside ``asyncio.to_thread``
with **no open transaction**) plus Phase C (token-guarded asset insert +
completion) through the service's ``process_claimed_run`` while a heartbeat
loop renews the lease guarded by ``id + status='processing' + token``. A
failed heartbeat or a zero-row renewal means ownership is lost: the attempt
is cancelled and, since every persistence path carries the token guard, a
stale worker commits nothing.

Retry policy: ``attempts`` increments exactly once per successful claim. A
fatal failure records its stable error code inside the service; the worker
requeues the run (``failed`` -> ``pending``) only when the code is in
:data:`RETRYABLE_VISUAL_ERROR_CODES` and ``attempts < max_attempts``;
non-retryable codes (invalid/encrypted PDF, missing/corrupted stored object,
unavailable extractor) and exhausted budgets stay ``failed``. Per-image/
per-region failures never fail a run: they are persisted as run/asset
warnings even on partial success.

Graceful shutdown: ``stop()`` stops polling, waits up to
``drain_timeout_seconds`` for active attempts to finish, then cancels them
and releases their claims token-guarded — below the attempts budget the run
returns to ``pending``, at or above it the run stays terminally ``failed``
with ``visual_interrupted``. Lease-expiry recovery provides the same
guarantees after a crash. Orphan files between a storage write and a failed
persist are never deleted automatically (content-addressed storage design,
§4.5/D9).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from researchos.documents.storage import StorageAdapter

from .exceptions import (
    RunErrorCode,
    VisualExtractionFailedError,
    VisualRunConflictError,
)
from .extractor import EXTRACTOR_NAME, EXTRACTOR_VERSION, EmbeddedRasterExtractor
from .limits import ExtractionLimits, RegionExtractionLimits
from .normalizer import ImageNormalizer
from .region_detector import REGION_EXTRACTOR_NAME, REGION_EXTRACTOR_VERSION, RegionDetector
from .region_renderer import RegionRenderer
from .region_service import RegionExtractionService
from .repository import VisualExtractionRunRepository
from .service import VisualExtractionService

logger = logging.getLogger(__name__)

# Failure codes that may be retried automatically while the attempts budget
# remains: these can be transient (a momentarily unavailable storage backend
# or a partially recoverable parse). The remaining codes (invalid/encrypted
# PDF, missing object, checksum mismatch, unavailable extractor) describe
# deterministic content or build state that retrying cannot fix.
RETRYABLE_VISUAL_ERROR_CODES: frozenset[str] = frozenset(
    {
        RunErrorCode.STORAGE_ERROR.value,
        RunErrorCode.PDF_READ_FAILED.value,
        RunErrorCode.VISUAL_EXTRACTION_UNEXPECTED.value,
    }
)

# Stable, content-free messages persisted in ``error_message``.
_LEASE_EXPIRED_MESSAGE = "Visual extraction attempt was abandoned (lease expired)."
_SHUTDOWN_MESSAGE = "Visual extraction attempt was interrupted by shutdown."
_ENGINE_UNAVAILABLE_MESSAGE = (
    "Visual extraction engine is not available for the run's extractor identity."
)


class _OwnershipLostError(Exception):
    """Internal signal: the lease renewal failed, so the attempt is stale."""


class _EngineUnavailableError(Exception):
    """Internal signal: the run's extractor identity cannot be resolved."""


# Binds one worker-owned session to the V2 or V3 service of a claimed run.
_ServiceBuilder = Callable[[AsyncSession], VisualExtractionService | RegionExtractionService]


class VisualExtractionWorker:
    """Polls ``pending`` visual runs and processes them with bounded concurrency.

    Dependencies are injected: a zero-argument session factory (a new
    :class:`AsyncSession` per worker operation) and the storage adapter. The
    optional extractor/normalizer/detector/renderer overrides exist for
    tests and DI; production runs build the default engines under the run's
    recorded limits.

    ``heartbeat_interval_seconds`` must be smaller than
    ``lease_duration_seconds`` so the lease is renewed well before expiry;
    the constructor rejects invalid combinations. ``max_concurrency`` bounds
    the number of simultaneous attempts; the default of 1 serializes runs,
    which keeps native PDFium/Pillow work single-threaded per process.
    """

    def __init__(
        self,
        *,
        session_factory: Callable[[], AsyncSession],
        storage: StorageAdapter,
        extractor: EmbeddedRasterExtractor | None = None,
        normalizer: ImageNormalizer | None = None,
        detector: RegionDetector | None = None,
        renderer: RegionRenderer | None = None,
        poll_interval_seconds: float = 5.0,
        max_concurrency: int = 1,
        lease_duration_seconds: float = 60.0,
        heartbeat_interval_seconds: float = 20.0,
        max_attempts: int = 3,
        drain_timeout_seconds: float = 30.0,
    ) -> None:
        if heartbeat_interval_seconds >= lease_duration_seconds:
            raise ValueError(
                "heartbeat_interval_seconds must be smaller than lease_duration_seconds"
            )
        self._session_factory = session_factory
        self._storage = storage
        self._extractor = extractor
        self._normalizer = normalizer
        self._detector = detector
        self._renderer = renderer
        self._poll_interval_seconds = poll_interval_seconds
        self._max_concurrency = max_concurrency
        self._lease_duration_seconds = lease_duration_seconds
        self._heartbeat_interval_seconds = heartbeat_interval_seconds
        self._max_attempts = max_attempts
        self._drain_timeout_seconds = drain_timeout_seconds
        self._task: asyncio.Task[None] | None = None
        self._stopping = asyncio.Event()
        # Active attempt tasks keyed by task, valued by (run_id, token).
        self._active: dict[asyncio.Task[None], tuple[int, str]] = {}

    @property
    def running(self) -> bool:
        """Whether the worker's main loop task is currently alive."""
        return self._task is not None

    async def start(self) -> None:
        """Start the worker loop. Refuses to start twice per instance."""
        if self._task is not None:
            raise RuntimeError("visual extraction worker is already started")
        self._stopping.clear()
        self._task = asyncio.create_task(self._run_loop(), name="visual-extraction-worker")

    async def stop(self) -> None:
        """Stop polling, drain active attempts and wait for the loop to end.

        Safe to call when the worker was never started. Active attempts get
        up to ``drain_timeout_seconds`` to finish; the remainder is cancelled
        and its claim released token-guarded, so no lease outlives the
        shutdown and no run is left without a recovery mechanism.
        """
        task = self._task
        if task is None:
            return
        self._stopping.set()
        self._task = None
        await task

    async def _run_loop(self) -> None:
        logger.info(
            "visual extraction worker started (poll=%.1fs, concurrency=%d, lease=%.1fs, heartbeat=%.1fs)",
            self._poll_interval_seconds,
            self._max_concurrency,
            self._lease_duration_seconds,
            self._heartbeat_interval_seconds,
        )
        try:
            while not self._stopping.is_set():
                try:
                    await self._recovery_pass()
                    await self._dispatch_pass()
                except Exception:
                    # A failed pass must never kill the loop; the next pass
                    # retries recovery/dispatch from the database state.
                    logger.exception("visual extraction worker pass failed")
                try:
                    await asyncio.wait_for(
                        self._stopping.wait(), timeout=self._poll_interval_seconds
                    )
                except TimeoutError:
                    pass
        finally:
            await self._drain()
            logger.info("visual extraction worker stopped")

    async def _recovery_pass(self) -> None:
        """Recover processing attempts whose lease has expired.

        Below the attempts budget the run returns to ``pending`` (the next
        claim starts it over — asset persistence is atomic per attempt, so
        no partial assets exist); at or above it the run moves to ``failed``
        with the terminal interruption code. The cleared token fences the
        abandoned worker out of every later write.
        """
        async with self._session_factory() as session:
            recovered = await VisualExtractionRunRepository(session).recover_expired_leases(
                datetime.now(timezone.utc),
                max_attempts=self._max_attempts,
                terminal_error_code=RunErrorCode.VISUAL_INTERRUPTED.value,
                terminal_error_message=_LEASE_EXPIRED_MESSAGE,
            )
            await session.commit()
        for run in recovered:
            logger.warning(
                "recovered abandoned visual attempt: run=%s status=%s attempts=%s",
                run.id,
                run.status,
                run.attempts,
            )

    async def _dispatch_pass(self) -> None:
        """Claim free concurrency slots of ``pending`` runs and run them.

        The atomic conditional UPDATE in
        :meth:`VisualExtractionRunRepository.claim_run` guarantees a single
        winner per row under concurrent workers.
        """
        self._prune_active()
        free_slots = self._max_concurrency - len(self._active)
        if free_slots <= 0:
            return
        async with self._session_factory() as session:
            run_ids = await VisualExtractionRunRepository(session).list_claimable_run_ids(
                limit=free_slots
            )
        for run_id in run_ids:
            if self._stopping.is_set():
                break
            token = uuid4().hex
            async with self._session_factory() as session:
                claimed = await VisualExtractionRunRepository(session).claim_run(
                    run_id,
                    token,
                    datetime.now(timezone.utc) + timedelta(seconds=self._lease_duration_seconds),
                )
                await session.commit()
            if claimed is None:
                # Another worker (or a concurrent claim) won this row.
                continue
            task = asyncio.create_task(
                self._run_attempt(run_id, token), name=f"visual-attempt-{run_id}"
            )
            self._active[task] = (run_id, token)
            logger.info("claimed visual run=%s for processing", run_id)

    def _prune_active(self) -> None:
        """Drop finished attempt tasks and surface unexpected task failures."""
        for task in [t for t in self._active if t.done()]:
            run_id = self._active.pop(task)[0]
            if not task.cancelled() and task.exception() is not None:
                logger.error(
                    "visual attempt task failed unexpectedly: run=%s",
                    run_id,
                    exc_info=task.exception(),
                )

    async def _drain(self) -> None:
        """Let active attempts finish, then cancel and release the remainder."""
        if not self._active:
            return
        tasks = set(self._active)
        _, pending = await asyncio.wait(tasks, timeout=self._drain_timeout_seconds)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
            # The attempt's own cancellation handler already released its
            # claim; this retry covers a release that failed on DB errors.
            # release_claim is token-guarded, so a second call is a safe no-op.
            for task in pending:
                run_id, token = self._active[task]
                await self._release_claim(run_id, token)
        self._active.clear()

    async def _run_attempt(self, run_id: int, token: str) -> None:
        """Run one claimed attempt to completion. Never raises to the loop.

        The attempt session is used exclusively by the resolved V2/V3
        service (its phases open and close their own short transactions, so
        no transaction stays open across the blocking PDF work); the
        heartbeat and every lifecycle write use separate short sessions and
        commit immediately. Whichever of the process/heartbeat tasks finishes
        first decides the outcome: a finished heartbeat loop means ownership
        was lost and the process task is cancelled; a finished process task
        ends the attempt with its typed outcome.
        """
        try:
            async with self._session_factory() as session:
                run = await VisualExtractionRunRepository(session).get_by_id(run_id)
                if run is None:
                    logger.warning("visual run=%s vanished before its attempt", run_id)
                    return
                # Snapshot the frozen generation identity, then end the read
                # transaction so the service never joins a transaction this
                # worker opened implicitly.
                identity = (run.extractor_name, run.extractor_version)
                engine_params: dict[str, Any] = dict(run.engine_params)
                await session.commit()

            try:
                build = self._resolve_engine(identity, engine_params)
            except _EngineUnavailableError:
                await self._record_failure(
                    run_id, token, RunErrorCode.EXTRACTOR_UNAVAILABLE, _ENGINE_UNAVAILABLE_MESSAGE
                )
                return

            async with self._session_factory() as service_session:
                service = build(service_session)
                process_task = asyncio.create_task(service.process_claimed_run(run_id, token))
                stop_heartbeat = asyncio.Event()
                heartbeat_task = asyncio.create_task(
                    self._heartbeat_loop(run_id, token, stop_heartbeat)
                )
                try:
                    done, _ = await asyncio.wait(
                        {process_task, heartbeat_task},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if heartbeat_task in done:
                        heartbeat_error = heartbeat_task.exception()
                        process_task.cancel()
                        await asyncio.gather(process_task, return_exceptions=True)
                        if heartbeat_error is not None:
                            logger.warning(
                                "heartbeat error for visual run=%s; abandoning ownership",
                                run_id,
                                exc_info=heartbeat_error,
                            )
                        raise _OwnershipLostError(run_id)
                    # Re-raise the attempt outcome (typed errors, ownership
                    # loss) for the handlers below.
                    await process_task
                finally:
                    stop_heartbeat.set()
                    # On any exit path (including cancellation of this task)
                    # neither child task may outlive the attempt: a stuck
                    # blocking phase must not block the drain.
                    for child in (heartbeat_task, process_task):
                        if not child.done():
                            child.cancel()
                    await asyncio.gather(heartbeat_task, process_task, return_exceptions=True)
        except _OwnershipLostError:
            logger.warning("ownership of visual run=%s lost; attempt abandoned", run_id)
        except VisualExtractionFailedError as exc:
            # The service already recorded the stable failed outcome; decide
            # only the retry question here.
            await self._maybe_reschedule(run_id, str(exc.error_code))
        except VisualRunConflictError:
            logger.warning(
                "ownership conflict for visual run=%s; attempt discarded without writing", run_id
            )
        except asyncio.CancelledError:
            # Shutdown drain cancelled this attempt: release the claim so the
            # run resumes (or fails terminally) instead of lingering on a
            # lease, then propagate the cancellation.
            await self._release_claim(run_id, token)
            raise
        except Exception:
            # No stable code exists for unexpected failures: the run stays
            # processing and lease-expiry recovery requeues or fails it.
            logger.exception("unexpected worker error in visual run=%s attempt", run_id)

    def _resolve_engine(
        self, identity: tuple[str, str], engine_params: dict[str, Any]
    ) -> _ServiceBuilder:
        """Map a run's frozen extractor identity to a session-bound service.

        Resolution is exact on both name and version; the returned builder
        wires the service under the run's recorded engine-params limits. An
        unresolvable identity raises :class:`_EngineUnavailableError`.
        """
        name, version = identity
        if name == EXTRACTOR_NAME and version == EXTRACTOR_VERSION:
            try:
                limits = ExtractionLimits.from_engine_params(engine_params)
            except (KeyError, TypeError, ValueError) as exc:
                raise _EngineUnavailableError("unparseable embedded-raster engine params") from exc
            extractor = self._extractor
            normalizer = self._normalizer
            return lambda session: VisualExtractionService(
                session,
                self._storage,
                extractor=extractor,
                normalizer=normalizer,
                limits=limits,
            )
        if name == REGION_EXTRACTOR_NAME and version == REGION_EXTRACTOR_VERSION:
            try:
                region_limits = RegionExtractionLimits.from_engine_params(engine_params)
            except (KeyError, TypeError, ValueError) as exc:
                raise _EngineUnavailableError("unparseable region engine params") from exc
            detector = (
                self._detector if self._detector is not None else RegionDetector(region_limits)
            )
            renderer = (
                self._renderer if self._renderer is not None else RegionRenderer(region_limits)
            )
            return lambda session: RegionExtractionService(
                session,
                self._storage,
                detector=detector,
                renderer=renderer,
                limits=region_limits,
            )
        raise _EngineUnavailableError(f"unknown extractor identity {name!r}/{version!r}")

    async def _heartbeat_loop(self, run_id: int, token: str, stop: asyncio.Event) -> None:
        """Renew the attempt's lease until the attempt ends or ownership is lost.

        Returns normally when ``stop`` is set; returns early (signalling
        ownership loss) when a renewal matches zero rows or fails on a DB
        error — a stale worker must stop treating itself as owner.
        """
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=self._heartbeat_interval_seconds)
            except TimeoutError:
                if not await self._renew_lease(run_id, token):
                    logger.warning(
                        "heartbeat failed for visual run=%s; abandoning ownership", run_id
                    )
                    return

    async def _renew_lease(self, run_id: int, token: str) -> bool:
        """One token-guarded lease renewal in its own short transaction."""
        try:
            async with self._session_factory() as session:
                renewed = await VisualExtractionRunRepository(session).renew_lease(
                    run_id,
                    token,
                    datetime.now(timezone.utc) + timedelta(seconds=self._lease_duration_seconds),
                )
                await session.commit()
            return renewed is not None
        except Exception:
            # A database error makes ownership uncertain; failing safe means
            # abandoning the attempt (recovery or the next claim requeues it).
            logger.warning("heartbeat error for visual run=%s", run_id, exc_info=True)
            return False

    async def _record_failure(
        self,
        run_id: int,
        token: str,
        error_code: RunErrorCode,
        error_message: str,
    ) -> None:
        """Token-guarded ``failed`` transition in its own short transaction."""
        try:
            async with self._session_factory() as session:
                failed = await VisualExtractionRunRepository(session).fail_run(
                    run_id, token, error_code.value, error_message
                )
                await session.commit()
            if failed is None:
                logger.warning(
                    "failure record for visual run=%s lost ownership (code=%s)",
                    run_id,
                    error_code.value,
                )
        except Exception:
            # Lease-expiry recovery provides the safety net for a run left
            # processing by a failed failure record.
            logger.exception("failed to record failure for visual run=%s", run_id)

    async def _maybe_reschedule(self, run_id: int, error_code: str) -> None:
        """Requeue a retryable failure while the attempt budget remains."""
        if error_code not in RETRYABLE_VISUAL_ERROR_CODES:
            logger.info(
                "non-retryable failure for visual run=%s (error_code=%s); left failed",
                run_id,
                error_code,
            )
            return
        try:
            async with self._session_factory() as session:
                rescheduled = await VisualExtractionRunRepository(session).reschedule_failed_run(
                    run_id,
                    error_code=error_code,
                    max_attempts=self._max_attempts,
                )
                await session.commit()
            if rescheduled is not None:
                logger.info(
                    "retryable failure for visual run=%s; requeued for retry (attempts=%s)",
                    run_id,
                    rescheduled.attempts,
                )
            else:
                logger.info("retry budget exhausted for visual run=%s; left failed", run_id)
        except Exception:
            logger.exception("failed to reschedule visual run=%s after retryable error", run_id)

    async def _release_claim(self, run_id: int, token: str) -> None:
        """Best-effort token-guarded release of a claim after cancellation."""
        try:
            async with self._session_factory() as session:
                released = await VisualExtractionRunRepository(session).release_claim(
                    run_id,
                    token,
                    max_attempts=self._max_attempts,
                    terminal_error_code=RunErrorCode.VISUAL_INTERRUPTED.value,
                    terminal_error_message=_SHUTDOWN_MESSAGE,
                )
                await session.commit()
            if released is not None:
                logger.info(
                    "released interrupted claim for visual run=%s (status=%s)",
                    run_id,
                    released.status,
                )
        except Exception:
            # The lease will expire and crash recovery will handle the row;
            # never let cleanup errors escape the shutdown path.
            logger.exception("failed to release claim for visual run=%s", run_id)


__all__ = [
    "RETRYABLE_VISUAL_ERROR_CODES",
    "VisualExtractionWorker",
]
