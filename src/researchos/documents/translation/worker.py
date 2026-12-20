"""Persistent PostgreSQL-backed translation worker (Task 06.6).

The worker is the automatic trigger for the translation engine: it polls
``translation_runs`` for ``pending`` rows, claims them atomically, processes
exactly one run at a time strictly sequentially (design contract §11.1, a
structural clone of :class:`researchos.documents.processing.worker.
DocumentProcessingWorker` over the translation tables) and recovers attempts
abandoned by crashes. PostgreSQL is the single source of truth — no
in-memory queue, no broker.

Main loop: each pass runs crash recovery of expired leases, then a dispatch
pass that claims at most one ``pending`` run (oldest first) when no attempt
is active, then sleeps for ``poll_interval_seconds`` (or wakes early on
shutdown). A claimed attempt translates its run's segments sequentially in
the total order of §4.3 via ``TranslationService.translate_segment`` —
resuming from the first missing segment (already-persisted segments are
skipped without a provider call), stopping at the first failing segment —
while a concurrent heartbeat loop renews the lease guarded by
``id + status='processing' + token``. A failed heartbeat or a rejected
ownership probe means ownership is lost: the attempt is abandoned without
writing anything, and every persistence path carries the token guard
(§11.4), so a stale worker commits nothing.

After the sequential loop the completeness gate (§10.1) decides the
outcome: an exact match between the expected and persisted segment sets (and
a consistent ``translated_count``) marks the run ``completed``; a gap becomes
``translation_incomplete``, an extra or inconsistent row
``validation_permanent`` — a run is never completed while any expected
segment is unaccounted for.

Retry policy: ``attempts`` increments exactly once per successful claim. A
failed attempt records its stable error code and is requeued
(``failed`` -> ``pending``) only when the code is in
:data:`RETRYABLE_TRANSLATION_ERROR_CODES` and ``attempts < max_attempts``;
non-retryable codes and exhausted budgets stay ``failed`` (terminal for
polling — an explicit restart inserts a new run, §8.2.2). Persisted segments
are immutable and survive every failure path; resume never re-translates
them.

Graceful shutdown: ``stop()`` stops polling, waits up to
``drain_timeout_seconds`` for the active attempt to finish, then cancels it
and releases its claim token-guarded — below the attempts budget the run
returns to ``pending`` (with ``translation_interrupted`` recorded), at or
above it the run stays terminally ``failed``. Lease-expiry recovery provides
the same guarantees after a crash.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from researchos.documents.translation.active_provider import decrypt_api_key
from researchos.documents.translation.crypto import LazySecretCipher, SecretCipher
from researchos.documents.translation.exceptions import (
    TranslationError,
    TranslationOwnershipLostError,
    TranslationProviderError,
    TranslationRunErrorCode,
    TranslationServiceError,
    run_error_code,
)
from researchos.documents.translation.models import TranslatedSegment
from researchos.documents.translation.providers import (
    ProviderRuntimeConfig,
    resolve_provider,
)
from researchos.documents.translation.providers.base import TranslationProvider
from researchos.documents.translation.repository import TranslationRepository
from researchos.documents.translation.service import TranslationService
from researchos.documents.translation.settings_repository import (
    TranslationProviderSettingsRepository,
)
from researchos.documents.translation.validation import ExpectedSegment

logger = logging.getLogger(__name__)

#: Factory resolving a claimed run's frozen generation identity (§7.1) into
#: a provider instance, together with the run provider's runtime material
#: read from the persisted settings at claim time (Task T4.2-B; ``None``
#: when no settings row exists). Raises ``ProviderConfigurationError`` when
#: the exact implementation is not present in the current build or the
#: stored runtime configuration is incomplete.
ProviderFactory = Callable[
    [str, str, str, Mapping[str, Any], ProviderRuntimeConfig | None], TranslationProvider
]

# Failure codes that may be rescheduled automatically while the attempts
# budget remains (§11.1/§11.2). ``translation_interrupted`` is deliberately
# absent: recovery/release paths decide requeue-vs-terminal from the budget
# directly.
RETRYABLE_TRANSLATION_ERROR_CODES: frozenset[str] = frozenset(
    {
        TranslationRunErrorCode.PROVIDER_TRANSIENT.value,
        TranslationRunErrorCode.PROVIDER_RESPONSE_MALFORMED.value,
        TranslationRunErrorCode.TRANSLATION_INCOMPLETE.value,
    }
)

# Stable, content-free messages persisted in ``error_message``.
_LEASE_EXPIRED_MESSAGE = "Translation attempt was abandoned (lease expired)."
_SHUTDOWN_MESSAGE = "Translation attempt was interrupted by shutdown."
_GATE_MESSAGES: Mapping[TranslationRunErrorCode, str] = {
    TranslationRunErrorCode.TRANSLATION_INCOMPLETE: (
        "Completeness gate rejected completion: expected segments are missing "
        "or the progress counter is inconsistent."
    ),
    TranslationRunErrorCode.VALIDATION_PERMANENT: (
        "Completeness gate rejected completion: persisted segments are "
        "unexpected or inconsistent with the source artifact."
    ),
}


def _completeness_verdict(
    expected: Sequence[ExpectedSegment],
    persisted: Sequence[TranslatedSegment],
    translated_count: int,
) -> TranslationRunErrorCode | None:
    """Pure completeness gate over one run's persisted state (§10.1).

    Returns ``None`` when the gate passes, otherwise the stable error code
    that must block ``completed``:

    - duplicate positional identity keys → ``validation_permanent``
      (structurally impossible under the unique constraints; re-verified);
    - a persisted segment absent from the expected set → ``validation_permanent``;
    - an expected segment without a persisted row (a gap in the prefix) →
      ``translation_incomplete``;
    - persisted coordinates disagreeing with the expected identity of the
      same ``paragraph_id`` → ``validation_permanent``;
    - ``translated_count`` not equal to the expected segment count →
      ``translation_incomplete``.

    An empty expected set with no persisted rows passes: a document without
    translatable segments completes with zero segments (§4.3).
    """
    expected_ids = {segment.paragraph_id for segment in expected}
    persisted_ids = [row.paragraph_id for row in persisted]
    if len(set(persisted_ids)) != len(persisted_ids):
        return TranslationRunErrorCode.VALIDATION_PERMANENT
    persisted_set = set(persisted_ids)
    if persisted_set - expected_ids:
        return TranslationRunErrorCode.VALIDATION_PERMANENT
    if expected_ids - persisted_set:
        return TranslationRunErrorCode.TRANSLATION_INCOMPLETE
    expected_by_id = {segment.paragraph_id: segment for segment in expected}
    for row in persisted:
        segment = expected_by_id[row.paragraph_id]
        if (
            row.section_position,
            row.kind,
            row.paragraph_index,
        ) != (segment.section_position, segment.kind, segment.paragraph_index):
            return TranslationRunErrorCode.VALIDATION_PERMANENT
    if translated_count != len(expected):
        return TranslationRunErrorCode.TRANSLATION_INCOMPLETE
    return None


class TranslationWorker:
    """Polls ``pending`` translation runs and processes one at a time.

    Dependencies are injected: a zero-argument session factory (a new
    :class:`AsyncSession` per worker operation) and a provider factory
    resolving a run's frozen generation identity (§7.1). The worker owns
    transaction boundaries for its own short writes (claim/renew/recovery/
    complete/fail/reschedule/release) and delegates per-segment processing
    to :class:`TranslationService`, which never keeps a transaction open
    across a provider HTTP call (§9).

    ``heartbeat_interval_seconds`` must be smaller than
    ``lease_duration_seconds`` so the lease is renewed well before expiry
    (§11.4.2); the constructor rejects invalid combinations.
    """

    def __init__(
        self,
        *,
        session_factory: Callable[[], AsyncSession],
        provider_factory: ProviderFactory = resolve_provider,
        poll_interval_seconds: float = 5.0,
        lease_duration_seconds: float = 60.0,
        heartbeat_interval_seconds: float = 20.0,
        max_attempts: int = 3,
        drain_timeout_seconds: float = 30.0,
        cipher: SecretCipher | None = None,
    ) -> None:
        if heartbeat_interval_seconds >= lease_duration_seconds:
            raise ValueError(
                "heartbeat_interval_seconds must be smaller than lease_duration_seconds"
            )
        self._session_factory = session_factory
        self._provider_factory = provider_factory
        # Runtime secret boundary (Task T4.2-B): decrypts the stored provider
        # API key lazily — the master key is only resolved when a run's
        # provider actually has a stored key.
        self._cipher: SecretCipher = cipher if cipher is not None else LazySecretCipher()
        self._poll_interval_seconds = poll_interval_seconds
        self._lease_duration_seconds = lease_duration_seconds
        self._heartbeat_interval_seconds = heartbeat_interval_seconds
        self._max_attempts = max_attempts
        self._drain_timeout_seconds = drain_timeout_seconds
        self._task: asyncio.Task[None] | None = None
        self._stopping = asyncio.Event()
        # Active attempt task keyed by task, valued by (run_id, token). The
        # worker processes runs sequentially, so at most one entry exists.
        self._active: dict[asyncio.Task[None], tuple[int, str]] = {}

    @property
    def running(self) -> bool:
        """Whether the worker's main loop task is currently alive."""
        return self._task is not None

    async def start(self) -> None:
        """Start the worker loop. Refuses to start twice per instance."""
        if self._task is not None:
            raise RuntimeError("translation worker is already started")
        self._stopping.clear()
        self._task = asyncio.create_task(self._run_loop(), name="translation-worker")

    async def stop(self) -> None:
        """Stop polling, drain the active attempt and wait for the loop to end.

        Safe to call when the worker was never started. The active attempt
        gets up to ``drain_timeout_seconds`` to finish; the remainder is
        cancelled and its claim released token-guarded, so no lease outlives
        the shutdown and no run is left without a recovery mechanism.
        """
        task = self._task
        if task is None:
            return
        self._stopping.set()
        self._task = None
        await task

    async def _run_loop(self) -> None:
        logger.info(
            "translation worker started (poll=%.1fs, lease=%.1fs, heartbeat=%.1fs)",
            self._poll_interval_seconds,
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
                    logger.exception("translation worker pass failed")
                try:
                    await asyncio.wait_for(
                        self._stopping.wait(), timeout=self._poll_interval_seconds
                    )
                except TimeoutError:
                    pass
        finally:
            await self._drain()
            logger.info("translation worker stopped")

    async def _recovery_pass(self) -> None:
        """Recover processing attempts whose lease has expired (§11.1).

        Below the attempts budget the run returns to ``pending`` (the next
        claim resumes from its first missing segment); at or above it the
        run moves to ``failed`` with the terminal interruption code. The
        cleared token fences the abandoned worker out of every later write.
        """
        async with self._session_factory() as session:
            recovered = await TranslationRepository(session).recover_expired_leases(
                datetime.now(timezone.utc),
                max_attempts=self._max_attempts,
                terminal_error_code=TranslationRunErrorCode.TRANSLATION_INTERRUPTED.value,
                terminal_error_message=_LEASE_EXPIRED_MESSAGE,
            )
            await session.commit()
        for run in recovered:
            logger.warning(
                "recovered abandoned translation attempt: run=%s status=%s attempts=%s",
                run.id,
                run.status,
                run.attempts,
            )

    async def _dispatch_pass(self) -> None:
        """Claim one free ``pending`` run and start its attempt.

        Sequential by design: while an attempt is active the pass does
        nothing (§4.1 — one run at a time). The atomic conditional UPDATE in
        :meth:`TranslationRepository.claim_run` guarantees a single winner
        under concurrent workers.
        """
        self._prune_active()
        if self._active:
            return
        async with self._session_factory() as session:
            run_ids = await TranslationRepository(session).list_claimable_run_ids(limit=1)
        for run_id in run_ids:
            if self._stopping.is_set():
                break
            token = uuid4().hex
            async with self._session_factory() as session:
                claimed = await TranslationRepository(session).claim_run(
                    run_id,
                    token,
                    datetime.now(timezone.utc) + timedelta(seconds=self._lease_duration_seconds),
                )
                await session.commit()
            if claimed is None:
                # Another worker (or a concurrent claim) won this row.
                continue
            task = asyncio.create_task(
                self._run_attempt(run_id, token), name=f"translation-{run_id}"
            )
            self._active[task] = (run_id, token)
            logger.info("claimed translation run=%s for processing", run_id)

    def _prune_active(self) -> None:
        """Drop finished attempt tasks and surface unexpected task failures."""
        for task in [t for t in self._active if t.done()]:
            run_id = self._active.pop(task)[0]
            if not task.cancelled() and task.exception() is not None:
                logger.error(
                    "translation attempt task failed unexpectedly: run=%s",
                    run_id,
                    exc_info=task.exception(),
                )

    async def _drain(self) -> None:
        """Let the active attempt finish, then cancel and release it."""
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
            # release_claim is token-guarded, so a second call is a no-op.
            for task in pending:
                run_id, token = self._active[task]
                await self._release_claim(run_id, token)
        self._active.clear()

    async def _run_attempt(self, run_id: int, token: str) -> None:
        """Run one claimed attempt to completion. Never raises to the loop.

        Provider resolution (Task T4.2-B): the opening transaction reads the
        run's frozen generation identity **and** the run provider's persisted
        settings row, then commits — decryption and provider construction run
        after the transaction has ended, so no database transaction is open
        while any network operation starts.

        The attempt session is used exclusively by the service (its phases
        open and close their own short transactions, so no transaction stays
        open across a provider HTTP call); the heartbeat, ownership probes
        and every lifecycle write use separate short sessions and commit
        immediately. Whichever of the process/heartbeat tasks finishes first
        decides the outcome: a finished heartbeat loop means ownership was
        lost and the process task is cancelled; a finished process task ends
        the attempt with its typed outcome.
        """
        provider: TranslationProvider | None = None
        try:
            async with self._session_factory() as session:
                run = await TranslationRepository(session).get_by_id(run_id)
                if run is None:
                    logger.warning("translation run=%s vanished before its attempt", run_id)
                    return
                # Snapshot the persisted generation identity, then end the
                # read transaction so the service never joins a transaction
                # this worker opened implicitly.
                generation = (
                    run.provider_name,
                    run.provider_version,
                    run.model_name,
                    dict(run.provider_params),
                )
                # Runtime material of the run's provider, read in the same
                # short transaction (Task T4.2-B): base URL, encrypted API
                # key and timeout come from the persisted settings of
                # ``run.provider_name``. Only plain values (the ciphertext
                # stays ciphertext) leave the transaction; decryption and
                # provider construction run after the commit and before any
                # network I/O. ``None`` means "no stored settings row".
                settings_row = await TranslationProviderSettingsRepository(
                    session, self._cipher
                ).get_by_provider_name(run.provider_name)
                stored_runtime = (
                    None
                    if settings_row is None
                    else (
                        settings_row.base_url,
                        settings_row.api_key_encrypted,
                        settings_row.timeout_seconds,
                    )
                )
                await session.commit()
            provider_name, provider_version, model_name, provider_params = generation
            runtime: ProviderRuntimeConfig | None = None
            if stored_runtime is not None:
                base_url, api_key_encrypted, timeout_seconds = stored_runtime
                runtime = ProviderRuntimeConfig(
                    base_url=base_url,
                    # decrypt_api_key maps secret-store failures to
                    # ProviderConfigurationError (non-retryable) and never
                    # embeds key material in the message.
                    api_key=decrypt_api_key(api_key_encrypted, cipher=self._cipher),
                    timeout_seconds=timeout_seconds,
                )
            try:
                provider = self._provider_factory(
                    provider_name, provider_version, model_name, provider_params, runtime
                )
            except TranslationProviderError:
                # Exact-version resolution failed (§7.1): non-retryable.
                await self._record_failure(
                    run_id,
                    token,
                    TranslationRunErrorCode.PROVIDER_CONFIGURATION,
                    "provider could not be resolved for the run's generation identity",
                )
                await self._maybe_reschedule(
                    run_id, TranslationRunErrorCode.PROVIDER_CONFIGURATION.value
                )
                return

            async with self._session_factory() as service_session:
                service = TranslationService(service_session, provider)
                try:
                    expected = await service.load_expected_segments(run_id)
                except TranslationServiceError as exc:
                    code = run_error_code(exc)
                    if code is None:
                        raise
                    await self._record_failure(
                        run_id, token, code, f"source artifact cannot be processed ({code.value})"
                    )
                    await self._maybe_reschedule(run_id, code.value)
                    return

                stop_heartbeat = asyncio.Event()
                heartbeat_task = asyncio.create_task(
                    self._heartbeat_loop(run_id, token, stop_heartbeat)
                )
                process_task = asyncio.create_task(
                    self._translate_segments(service, run_id, token, expected)
                )
                try:
                    done, _ = await asyncio.wait(
                        {process_task, heartbeat_task},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if heartbeat_task in done:
                        # The heartbeat loop only finishes early when a
                        # renewal stopped matching: ownership is lost.
                        process_task.cancel()
                        await asyncio.gather(process_task, return_exceptions=True)
                        logger.warning(
                            "ownership of translation run=%s lost; attempt abandoned", run_id
                        )
                        return
                    # Re-raise the attempt outcome (typed errors, ownership
                    # loss) for the handlers below.
                    await process_task
                finally:
                    stop_heartbeat.set()
                    # On any exit path (including cancellation of this task)
                    # neither child task may outlive the attempt: a stuck
                    # provider call must not block the drain.
                    for child in (heartbeat_task, process_task):
                        if not child.done():
                            child.cancel()
                    await asyncio.gather(heartbeat_task, process_task, return_exceptions=True)

                # Phase C: the completeness gate decides the terminal state.
                await self._finalize_run(run_id, token, expected)
        except TranslationOwnershipLostError:
            logger.warning(
                "ownership of translation run=%s lost mid-segment; nothing persisted", run_id
            )
        except TranslationError as exc:
            # Stop at the first failing segment: the typed error propagates
            # out of the sequential loop and lands here (§8.4).
            code = run_error_code(exc)
            if code is None:
                logger.exception("unexpected translation error in run=%s attempt", run_id)
            else:
                await self._record_failure(
                    run_id, token, code, f"segment processing failed ({code.value})"
                )
                await self._maybe_reschedule(run_id, code.value)
        except asyncio.CancelledError:
            # Shutdown drain cancelled this attempt: release the claim so the
            # run resumes (or fails terminally) instead of lingering on a
            # lease, then propagate the cancellation.
            await self._release_claim(run_id, token)
            raise
        except Exception:
            # No stable code exists for unexpected failures (§11.2): the run
            # stays processing and lease-expiry recovery requeues or fails it.
            logger.exception("unexpected worker error in translation run=%s attempt", run_id)
        finally:
            if provider is not None:
                await provider.aclose()

    async def _translate_segments(
        self,
        service: TranslationService,
        run_id: int,
        token: str,
        expected: Sequence[ExpectedSegment],
    ) -> None:
        """Translate every missing segment strictly sequentially (§4.1).

        Resume is structural: the service short-circuits already-persisted
        segments without a provider call, so iterating the full expected
        order always continues from the first missing segment. Ownership is
        re-probed before every segment; a segment failure propagates and
        later segments are never attempted in this attempt.
        """
        for segment in expected:
            if not await self._owns_run(run_id, token):
                raise TranslationOwnershipLostError(
                    f"translation run {run_id} is no longer owned by this attempt"
                )
            await service.translate_segment(run_id, segment.paragraph_id, processing_token=token)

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
                        "heartbeat failed for translation run=%s; abandoning ownership", run_id
                    )
                    return

    async def _renew_lease(self, run_id: int, token: str) -> bool:
        """One token-guarded lease renewal in its own short transaction."""
        try:
            async with self._session_factory() as session:
                renewed = await TranslationRepository(session).renew_lease(
                    run_id,
                    token,
                    datetime.now(timezone.utc) + timedelta(seconds=self._lease_duration_seconds),
                )
                await session.commit()
            return renewed is not None
        except Exception:
            # A database error makes ownership uncertain; failing safe means
            # abandoning the attempt (recovery or the next claim requeues it).
            logger.warning("heartbeat error for translation run=%s", run_id, exc_info=True)
            return False

    async def _owns_run(self, run_id: int, token: str) -> bool:
        """Cheap token-guarded ownership probe before every segment."""
        try:
            async with self._session_factory() as session:
                return await TranslationRepository(session).owns_run(run_id, token)
        except Exception:
            logger.warning(
                "ownership probe failed for translation run=%s; abandoning attempt",
                run_id,
                exc_info=True,
            )
            return False

    async def _finalize_run(
        self, run_id: int, token: str, expected: Sequence[ExpectedSegment]
    ) -> None:
        """Phase C: run the completeness gate and record the outcome (§10.1).

        The gate trusts the persisted rows, not the counter: ``completed``
        requires every expected segment present, no extra segment, coherent
        coordinates and a consistent ``translated_count``. A failed gate
        records the stable code and is rescheduled only when that code is
        retryable and the attempts budget remains.
        """
        verdict: TranslationRunErrorCode | None = None
        async with self._session_factory() as session:
            repository = TranslationRepository(session)
            run = await repository.get_by_id(run_id)
            if run is None:
                logger.warning("translation run=%s vanished before finalization", run_id)
                return
            persisted = await repository.list_segments(run_id)
            verdict = _completeness_verdict(expected, persisted, run.translated_count)
            if verdict is None:
                completed = await repository.complete_run(run_id, token)
                await session.commit()
                if completed is not None:
                    logger.info("translation run=%s completed (%d segments)", run_id, len(expected))
                else:
                    logger.warning(
                        "completeness pass for translation run=%s lost ownership", run_id
                    )
                return
            failed = await repository.fail_run(
                run_id, token, verdict.value, _GATE_MESSAGES[verdict]
            )
            await session.commit()
            if failed is None:
                logger.warning("completeness gate for translation run=%s lost ownership", run_id)
                return
            logger.warning(
                "completeness gate rejected translation run=%s (error_code=%s)",
                run_id,
                verdict.value,
            )
        if verdict is not None and verdict.value in RETRYABLE_TRANSLATION_ERROR_CODES:
            await self._maybe_reschedule(run_id, verdict.value)

    async def _record_failure(
        self,
        run_id: int,
        token: str,
        error_code: TranslationRunErrorCode,
        error_message: str,
    ) -> None:
        """Token-guarded ``failed`` transition in its own short transaction."""
        try:
            async with self._session_factory() as session:
                failed = await TranslationRepository(session).fail_run(
                    run_id, token, error_code.value, error_message
                )
                await session.commit()
            if failed is None:
                logger.warning(
                    "failure record for translation run=%s lost ownership (code=%s)",
                    run_id,
                    error_code.value,
                )
        except Exception:
            # Lease-expiry recovery provides the safety net for a run left
            # processing by a failed failure record.
            logger.exception("failed to record failure for translation run=%s", run_id)

    async def _maybe_reschedule(self, run_id: int, error_code: str) -> None:
        """Requeue a retryable failure while the attempt budget remains."""
        if error_code not in RETRYABLE_TRANSLATION_ERROR_CODES:
            logger.info(
                "non-retryable failure for translation run=%s (error_code=%s); left failed",
                run_id,
                error_code,
            )
            return
        try:
            async with self._session_factory() as session:
                rescheduled = await TranslationRepository(session).reschedule_failed_run(
                    run_id,
                    error_code=error_code,
                    max_attempts=self._max_attempts,
                )
                await session.commit()
            if rescheduled is not None:
                logger.info(
                    "retryable failure for translation run=%s; requeued for retry (attempts=%s)",
                    run_id,
                    rescheduled.attempts,
                )
            else:
                logger.info("retry budget exhausted for translation run=%s; left failed", run_id)
        except Exception:
            logger.exception(
                "failed to reschedule translation run=%s after retryable error", run_id
            )

    async def _release_claim(self, run_id: int, token: str) -> None:
        """Best-effort token-guarded release of a claim after cancellation."""
        try:
            async with self._session_factory() as session:
                released = await TranslationRepository(session).release_claim(
                    run_id,
                    token,
                    max_attempts=self._max_attempts,
                    terminal_error_code=TranslationRunErrorCode.TRANSLATION_INTERRUPTED.value,
                    terminal_error_message=_SHUTDOWN_MESSAGE,
                )
                await session.commit()
            if released is not None:
                logger.info(
                    "released interrupted claim for translation run=%s (status=%s)",
                    run_id,
                    released.status,
                )
        except Exception:
            # The lease will expire and crash recovery will handle the row;
            # never let cleanup errors escape the shutdown path.
            logger.exception("failed to release claim for translation run=%s", run_id)
