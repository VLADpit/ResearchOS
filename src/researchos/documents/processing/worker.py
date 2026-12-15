"""Persistent PostgreSQL-backed document processing worker.

The worker is the automatic trigger for :class:`DocumentProcessingService`:
it polls the ``documents`` table for ``pending`` rows, claims them
atomically, runs processing attempts with bounded concurrency and recovers
attempts abandoned by crashes. PostgreSQL is the single source of truth —
there is no in-memory queue and no external broker; the only in-memory state
is the set of actively running attempt tasks of this process.

Main loop: each pass runs crash recovery, then a dispatch pass, then sleeps
for ``poll_interval_seconds`` (or wakes early on shutdown). Dispatch selects
up to ``max_concurrency - active`` ``pending`` ids (oldest first) and claims
each with the atomic conditional UPDATE in
:meth:`DocumentRepository.claim_pending`; a losing concurrent worker gets
``None`` and skips the row. Each successful claim spawns one attempt task
that verifies externally claimed ownership through
``process_document(document_id, processing_token=token)`` (the service never
acquires a second token) while a concurrent lease-renewal loop extends
``lease_expires_at`` guarded by ``id + status + token``. A failed renewal
means the attempt is no longer the owner: processing is cancelled and
nothing is persisted.

Retry policy: ``attempts`` increments exactly once per successful claim
(never on recovery or direct service invocations). A failed attempt records
its stable error code via the service; the worker requeues the document
(``failed`` -> ``pending``) only when the code is in
:data:`RETRYABLE_ERROR_CODES` and ``attempts < max_attempts``. The delay
between automatic retries is bounded by the poll interval — a requeued
document is only re-claimed on the next pass, so there are no tight retry
loops. Non-retryable codes and attempts at the budget stay ``failed``;
nothing is retried indefinitely. Previous successful ``ExtractionResult``
rows are append-only and survive every failure path.

Transaction boundaries: every worker operation (claim, renewal, recovery,
reschedule, release) uses its own short session and commits immediately; no
transaction is held while files are opened, PDF bytes are read or the parser
runs (that blocking work happens inside the service via
``asyncio.to_thread``). Sessions are never shared across tasks.

Graceful shutdown: ``stop()`` stops polling, waits up to
``drain_timeout_seconds`` for active attempts to finish, then cancels the
remainder and releases their claims (token-guarded), so cancellation never
leaves a valid lease behind for the full lease duration.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.documents.extraction import PdfExtractor
from researchos.documents.models import Document, DocumentStatus
from researchos.documents.repository import DocumentRepository
from researchos.documents.storage import StorageAdapter
from researchos.documents.structuring import DocumentStructurer

from .exceptions import (
    DocumentStateConflictError,
    ExtractionFailedError,
    ProcessingErrorCode,
)
from .service import DocumentProcessingService

logger = logging.getLogger(__name__)

# Failure codes that may be retried automatically: these can be transient
# (a momentarily unavailable backend or a partially recoverable parse). The
# remaining codes (missing object, checksum mismatch, invalid/encrypted PDF)
# describe deterministic content or storage state that retrying cannot fix.
RETRYABLE_ERROR_CODES: frozenset[str] = frozenset(
    {
        ProcessingErrorCode.STORAGE_ERROR,
        ProcessingErrorCode.PDF_READ_FAILED,
        ProcessingErrorCode.PDF_EXTRACTION_FAILED,
        ProcessingErrorCode.EXTRACTION_UNEXPECTED,
    }
)


class _OwnershipLostError(Exception):
    """Internal signal: the lease renewal failed, so the attempt is stale."""


class DocumentProcessingWorker:
    """Polls ``pending`` documents and processes them with bounded concurrency.

    Dependencies are injected: a zero-argument session factory (a new
    :class:`AsyncSession` per worker operation), the storage adapter and the
    extraction engine. The worker owns transaction boundaries for its own
    short writes (claim/renew/recovery/reschedule/release) and delegates
    processing persistence to :class:`DocumentProcessingService`.
    """

    def __init__(
        self,
        *,
        session_factory: Callable[[], AsyncSession],
        storage: StorageAdapter,
        extractor: PdfExtractor,
        structurer: DocumentStructurer | None = None,
        poll_interval_seconds: float = 5.0,
        max_concurrency: int = 2,
        lease_duration_seconds: float = 60.0,
        max_attempts: int = 3,
        drain_timeout_seconds: float = 30.0,
    ) -> None:
        self._session_factory = session_factory
        self._storage = storage
        self._extractor = extractor
        self._structurer = structurer
        self._poll_interval_seconds = poll_interval_seconds
        self._max_concurrency = max_concurrency
        self._lease_duration_seconds = lease_duration_seconds
        self._max_attempts = max_attempts
        self._drain_timeout_seconds = drain_timeout_seconds
        # Renew well before the lease expires so a single slow pass cannot
        # turn into an unwanted recovery.
        self._renewal_interval_seconds = lease_duration_seconds / 3
        self._task: asyncio.Task[None] | None = None
        self._stopping = asyncio.Event()
        # Active attempt tasks keyed by task, valued by (document_id, token).
        self._active: dict[asyncio.Task[None], tuple[int, str]] = {}

    @property
    def running(self) -> bool:
        """Whether the worker's main loop task is currently alive."""
        return self._task is not None

    async def start(self) -> None:
        """Start the worker loop. Refuses to start twice per instance."""
        if self._task is not None:
            raise RuntimeError("document processing worker is already started")
        self._stopping.clear()
        self._task = asyncio.create_task(self._run_loop(), name="document-processing-worker")

    async def stop(self) -> None:
        """Stop polling, drain active attempts and wait for the loop to end.

        Safe to call when the worker was never started. Active attempts get
        up to ``drain_timeout_seconds`` to finish; the remainder is cancelled
        and its claim released so no lease outlives the shutdown.
        """
        task = self._task
        if task is None:
            return
        self._stopping.set()
        self._task = None
        await task

    async def _run_loop(self) -> None:
        logger.info(
            "document processing worker started (poll=%.1fs, concurrency=%d, lease=%.1fs)",
            self._poll_interval_seconds,
            self._max_concurrency,
            self._lease_duration_seconds,
        )
        try:
            while not self._stopping.is_set():
                try:
                    await self._recovery_pass()
                    await self._dispatch_pass()
                except Exception:
                    # A failed pass must never kill the loop; the next pass
                    # retries recovery/dispatch from the database state.
                    logger.exception("document processing worker pass failed")
                try:
                    await asyncio.wait_for(
                        self._stopping.wait(), timeout=self._poll_interval_seconds
                    )
                except TimeoutError:
                    pass
        finally:
            await self._drain()
            logger.info("document processing worker stopped")

    async def _recovery_pass(self) -> None:
        """Recover processing attempts whose lease has expired."""
        async with self._session_factory() as session:
            recovered = await DocumentRepository(session).recover_expired_leases(
                datetime.now(timezone.utc),
                max_attempts=self._max_attempts,
                terminal_error_code=str(ProcessingErrorCode.PROCESSING_INTERRUPTED),
                terminal_error_message="Processing attempt was abandoned (lease expired).",
            )
            await session.commit()
        for document in recovered:
            logger.warning(
                "recovered abandoned processing attempt: document=%s status=%s attempts=%s",
                document.id,
                document.status,
                document.attempts,
            )

    async def _dispatch_pass(self) -> None:
        """Claim free concurrency slots of ``pending`` documents and run them."""
        self._prune_active()
        free_slots = self._max_concurrency - len(self._active)
        if free_slots <= 0:
            return
        async with self._session_factory() as session:
            document_ids = list(
                await session.scalars(
                    select(Document.id)
                    .where(Document.status == DocumentStatus.PENDING.value)
                    .order_by(Document.created_at, Document.id)
                    .limit(free_slots)
                )
            )
        for document_id in document_ids:
            if self._stopping.is_set():
                break
            token = uuid4().hex
            async with self._session_factory() as session:
                claimed = await DocumentRepository(session).claim_pending(
                    document_id,
                    token,
                    datetime.now(timezone.utc) + timedelta(seconds=self._lease_duration_seconds),
                    stage_started_at=datetime.now(timezone.utc),
                )
                await session.commit()
            if claimed is None:
                # Another worker (or a concurrent claim) won this row.
                continue
            task = asyncio.create_task(
                self._run_attempt(document_id, token), name=f"document-attempt-{document_id}"
            )
            self._active[task] = (document_id, token)
            logger.info("claimed document=%s for processing", document_id)

    def _prune_active(self) -> None:
        """Drop finished attempt tasks and surface unexpected task failures."""
        for task in [t for t in self._active if t.done()]:
            document_id = self._active.pop(task)[0]
            if not task.cancelled() and task.exception() is not None:
                logger.error(
                    "document attempt task failed unexpectedly: document=%s",
                    document_id,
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
                document_id, token = self._active[task]
                await self._release_claim(document_id, token)
        self._active.clear()

    async def _run_attempt(self, document_id: int, token: str) -> None:
        """Run one claimed attempt to completion. Never raises to the loop.

        The processing service holds its own session for this attempt; the
        lease-renewal loop uses separate short sessions. Whichever of the
        two tasks finishes first decides the outcome: a finished processing
        task ends the attempt, while a finished renewal loop means ownership
        was lost — the processing task is then cancelled so a stale worker
        can never persist a result.
        """
        try:
            async with self._session_factory() as session:
                service = DocumentProcessingService(
                    session, self._storage, self._extractor, structurer=self._structurer
                )
                process_task = asyncio.create_task(
                    service.process_document(document_id, processing_token=token)
                )
                stop_renewal = asyncio.Event()
                renewal_task = asyncio.create_task(
                    self._renewal_loop(document_id, token, stop_renewal)
                )
                try:
                    done, _ = await asyncio.wait(
                        {process_task, renewal_task},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if renewal_task in done:
                        renewal_error = renewal_task.exception()
                        process_task.cancel()
                        await asyncio.gather(process_task, return_exceptions=True)
                        if renewal_error is not None:
                            logger.warning(
                                "lease renewal error for document=%s; abandoning ownership",
                                document_id,
                                exc_info=renewal_error,
                            )
                        raise _OwnershipLostError(document_id)
                    # Re-raise the processing outcome (success value or the
                    # service's typed errors) for the handler below.
                    await process_task
                finally:
                    stop_renewal.set()
                    # On any exit path (including cancellation of this task)
                    # the processing task must not outlive the attempt.
                    if not process_task.done():
                        process_task.cancel()
                    await asyncio.gather(renewal_task, process_task, return_exceptions=True)
        except _OwnershipLostError:
            logger.warning(
                "processing ownership lost for document=%s; attempt abandoned", document_id
            )
        except ExtractionFailedError as exc:
            await self._maybe_reschedule(document_id, exc.error_code)
        except DocumentStateConflictError:
            logger.warning("document=%s ownership conflict; attempt discarded", document_id)
        except asyncio.CancelledError:
            # Shutdown drain cancelled this attempt: release the claim so the
            # lease does not linger, then propagate the cancellation.
            await self._release_claim(document_id, token)
            raise
        except Exception:
            logger.exception("unexpected worker error while processing document=%s", document_id)

    async def _renewal_loop(self, document_id: int, token: str, stop: asyncio.Event) -> None:
        """Extend the attempt's lease until processing ends or ownership is lost.

        Returns normally when ``stop`` is set; returns early (signalling
        ownership loss) when a renewal matches zero rows.
        """
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=self._renewal_interval_seconds)
            except TimeoutError:
                if not await self._renew_lease(document_id, token):
                    logger.warning(
                        "lease renewal failed for document=%s; abandoning ownership",
                        document_id,
                    )
                    return

    async def _renew_lease(self, document_id: int, token: str) -> bool:
        """One guarded lease renewal in its own short transaction."""
        try:
            async with self._session_factory() as session:
                renewed = await DocumentRepository(session).renew_lease(
                    document_id,
                    token,
                    datetime.now(timezone.utc) + timedelta(seconds=self._lease_duration_seconds),
                )
                await session.commit()
            return renewed is not None
        except Exception:
            # A database error makes ownership uncertain; failing safe means
            # abandoning the attempt (recovery or the next claim requeues it).
            logger.warning("lease renewal error for document=%s", document_id, exc_info=True)
            return False

    async def _maybe_reschedule(self, document_id: int, error_code: str) -> None:
        """Requeue a retryable failure while the attempt budget remains."""
        if error_code not in RETRYABLE_ERROR_CODES:
            logger.info(
                "non-retryable failure for document=%s (error_code=%s); left failed",
                document_id,
                error_code,
            )
            return
        try:
            async with self._session_factory() as session:
                rescheduled = await DocumentRepository(session).reschedule_failed_document(
                    document_id,
                    error_code=error_code,
                    max_attempts=self._max_attempts,
                )
                await session.commit()
            if rescheduled is not None:
                logger.info(
                    "retryable failure for document=%s; requeued for retry (attempts=%s)",
                    document_id,
                    rescheduled.attempts,
                )
            else:
                logger.info(
                    "retry budget exhausted for document=%s; left failed",
                    document_id,
                )
        except Exception:
            logger.exception("failed to reschedule document=%s after retryable error", document_id)

    async def _release_claim(self, document_id: int, token: str) -> None:
        """Best-effort token-guarded release of a claim after cancellation."""
        try:
            async with self._session_factory() as session:
                released = await DocumentRepository(session).release_claim(
                    document_id,
                    token,
                    max_attempts=self._max_attempts,
                    terminal_error_code=str(ProcessingErrorCode.PROCESSING_INTERRUPTED),
                    terminal_error_message="Processing attempt was interrupted by shutdown.",
                )
                await session.commit()
            if released is not None:
                logger.info(
                    "released interrupted claim for document=%s (status=%s)",
                    document_id,
                    released.status,
                )
        except Exception:
            # The lease will expire and crash recovery will handle the row;
            # never let cleanup errors escape the shutdown path.
            logger.exception("failed to release claim for document=%s", document_id)
