"""Tests for the persistent translation worker (Task 06.6).

All behavioral tests run against the shared PostgreSQL test database
(``pg_session``/``session_factory`` fixtures, skipped when
``TEST_DATABASE_URL`` is unset): claiming, lease recovery, fencing,
rescheduling and shutdown are PostgreSQL-specific concurrency behaviors and
are never emulated with SQLite. A fake :class:`TranslationProvider`
supplies deterministic translations — no real LLM API is ever called.
"""

import asyncio
import logging
import sys
from collections.abc import AsyncGenerator
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from researchos.documents.translation.dto import (
    PreservationFlagsDTO,
    TranslationSegmentDTO,
    compute_paragraph_id,
)
from researchos.documents.translation.exceptions import (
    ProviderClientError,
    ProviderConfigurationError,
    ProviderRateLimitedError,
    ProviderResponseError,
    ProviderServerError,
    ProviderTimeoutError,
    ProviderTransientError,
    ProviderTransportError,
    TranslationOwnershipLostError,
    TranslationRunErrorCode,
)
from researchos.documents.translation.models import TranslatedSegment, TranslationRun
from researchos.documents.translation.repository import (
    TranslatedSegmentInput,
    TranslationRepository,
)
from researchos.documents.translation.service import TranslationService
from researchos.documents.translation.worker import (
    RETRYABLE_TRANSLATION_ERROR_CODES,
    TranslationWorker,
)

from .test_translation_service import (
    FakeTranslationProvider,
    _create_artifact,
    _create_document,
    structured_empty_document,
)


@pytest.fixture
async def session_factory(
    migrated_test_database: str,
) -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    """Yield a zero-argument async session factory on the migrated test DB."""
    engine = create_async_engine(migrated_test_database, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        yield factory
    finally:
        await engine.dispose()


def _future_lease(seconds: float = 60.0) -> datetime:
    return datetime.now(timezone.utc) + timedelta(seconds=seconds)


def _make_worker(
    factory: Any, provider: FakeTranslationProvider, **overrides: Any
) -> TranslationWorker:
    """Worker with test-friendly defaults (long poll, short drain)."""
    defaults: dict[str, Any] = {
        "session_factory": factory,
        "provider_factory": lambda *_args: provider,
        "poll_interval_seconds": 5.0,
        "lease_duration_seconds": 60.0,
        "heartbeat_interval_seconds": 5.0,
        "max_attempts": 3,
        "drain_timeout_seconds": 0.2,
    }
    defaults.update(overrides)
    return TranslationWorker(**defaults)


async def _enqueue_run(
    pg_session: AsyncSession,
    provider: FakeTranslationProvider | None = None,
    structured: Any = None,
    external_id: str = "W1",
) -> int:
    """Enqueue a pending run over the standard test artifact; return its id."""
    provider = provider if provider is not None else FakeTranslationProvider()
    document = await _create_document(pg_session, external_id)
    artifact = await _create_artifact(pg_session, document, structured)
    service = TranslationService(pg_session, provider)
    result = await service.enqueue_translation(document.id, artifact.id)
    return result.run_id


async def _expected_segments(pg_session: AsyncSession, run_id: int) -> Any:
    service = TranslationService(pg_session, FakeTranslationProvider())
    return await service.load_expected_segments(run_id)


async def _fetch_run(pg_session: AsyncSession, run_id: int) -> TranslationRun:
    run = await pg_session.get(TranslationRun, run_id)
    assert run is not None
    await pg_session.refresh(run)
    return run


async def _expire_lease(pg_session: AsyncSession, run_id: int) -> None:
    """Simulate a crashed worker: move the lease deadline into the past."""
    run = await _fetch_run(pg_session, run_id)
    run.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    await pg_session.commit()


async def _claim(
    factory: async_sessionmaker[AsyncSession], run_id: int, token: str
) -> TranslationRun | None:
    async with factory() as session:
        claimed = await TranslationRepository(session).claim_run(run_id, token, _future_lease())
        await session.commit()
        return claimed


async def _run_one_attempt(worker: TranslationWorker) -> None:
    """Dispatch one pass and await the attempt task it spawned."""
    await worker._dispatch_pass()
    tasks = list(worker._active)
    assert tasks, "dispatch pass claimed no run"
    await asyncio.gather(*tasks)


async def _add_segment_row(
    pg_session: AsyncSession,
    run_id: int,
    paragraph_id: str,
    section_position: int,
    kind: str,
    paragraph_index: int,
    section_id: str,
) -> None:
    """Persist a raw segment row WITHOUT bumping ``translated_count``.

    Used to hand-craft inconsistent states for the completeness gate; a
    legitimate writer always goes through the repository primitives.
    """
    pg_session.add(
        TranslatedSegment(
            run_id=run_id,
            paragraph_id=paragraph_id,
            section_position=section_position,
            kind=kind,
            paragraph_index=paragraph_index,
            source_text="src",
            section_id=section_id,
            translated_text="перевод",
        )
    )
    await pg_session.commit()


class GatedProvider(FakeTranslationProvider):
    """Signals when its first call starts, then blocks indefinitely."""

    def __init__(self) -> None:
        super().__init__()
        self.started = asyncio.Event()

    async def translate_segment(self, request: Any) -> TranslationSegmentDTO:
        self.started.set()
        await asyncio.sleep(3600)
        raise AssertionError("gated provider was never released")


class DelayedProvider(FakeTranslationProvider):
    """Adds a bounded delay before every call (drain-timeout tests)."""

    def __init__(self, delay: float) -> None:
        super().__init__()
        self._delay = delay

    async def translate_segment(self, request: Any) -> TranslationSegmentDTO:
        await asyncio.sleep(self._delay)
        return await super().translate_segment(request)


class _TrackedSession:
    def __init__(self, session: AsyncSession, tracker: "TrackingSessionFactory") -> None:
        self._session = session
        self._tracker = tracker

    async def __aenter__(self) -> AsyncSession:
        self._tracker.sessions.append(self._session)
        return self._session

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self._session.__aexit__(exc_type, exc, tb)


class TrackingSessionFactory:
    """Wraps a session factory and records every session it hands out."""

    def __init__(self, inner: async_sessionmaker[AsyncSession]) -> None:
        self._inner = inner
        self.sessions: list[AsyncSession] = []

    def __call__(self) -> _TrackedSession:
        return _TrackedSession(self._inner(), self)


class TransactionCheckingProvider(FakeTranslationProvider):
    """Asserts no recorded session holds an open transaction during a call."""

    def __init__(self, tracker: TrackingSessionFactory) -> None:
        super().__init__()
        self._tracker = tracker

    async def translate_segment(self, request: Any) -> TranslationSegmentDTO:
        for session in self._tracker.sessions:
            assert not session.in_transaction(), (
                "no database transaction may be open during a provider call"
            )
        return await super().translate_segment(request)


def _flags() -> PreservationFlagsDTO:
    return PreservationFlagsDTO(
        numbers_preserved=True,
        citations_preserved=True,
        formulas_preserved=True,
        unicode_preserved=True,
    )


def _segment_input_for(segment: Any) -> TranslatedSegmentInput:
    """Minimal segment input carrying the expected-set coordinates."""
    return TranslatedSegmentInput(
        paragraph_id=segment.paragraph_id,
        section_position=segment.section_position,
        kind=segment.kind,
        paragraph_index=segment.paragraph_index,
        source_text="src",
        section_id="sec",
        translated_text="перевод",
    )


class TestClaiming:
    async def test_claim_pending_run_sets_token_lease_and_attempts(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        run_id = await _enqueue_run(pg_session)
        async with session_factory() as session:
            candidate_ids = await TranslationRepository(session).list_claimable_run_ids()
        assert candidate_ids == [run_id]

        token = uuid4().hex
        claimed = await _claim(session_factory, run_id, token)
        assert claimed is not None
        assert claimed.status == "processing"
        assert claimed.processing_token == token
        assert claimed.attempts == 1
        assert claimed.lease_expires_at is not None

        run = await _fetch_run(pg_session, run_id)
        assert run.status == "processing"
        assert run.processing_token == token
        assert run.attempts == 1
        # A processing run is never a claim candidate anymore.
        async with session_factory() as session:
            assert await TranslationRepository(session).list_claimable_run_ids() == []

    async def test_two_workers_claim_same_run_exactly_one_wins(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        run_id = await _enqueue_run(pg_session)

        results = await asyncio.gather(
            _claim(session_factory, run_id, uuid4().hex),
            _claim(session_factory, run_id, uuid4().hex),
        )
        winners = [result for result in results if result is not None]
        assert len(winners) == 1

        run = await _fetch_run(pg_session, run_id)
        assert run.status == "processing"
        assert run.processing_token == winners[0].processing_token
        assert run.attempts == 1

    async def test_expired_processing_run_is_recovered_and_claimable(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        run_id = await _enqueue_run(pg_session)
        worker = _make_worker(session_factory, FakeTranslationProvider())
        token = uuid4().hex
        assert await _claim(session_factory, run_id, token) is not None

        # Simulate a crashed worker: the lease deadline passes.
        await _expire_lease(pg_session, run_id)
        await worker._recovery_pass()

        run = await _fetch_run(pg_session, run_id)
        assert run.status == "pending"
        assert run.processing_token is None
        assert run.lease_expires_at is None
        assert run.attempts == 1  # recovery never consumes an attempt
        assert run.error_code == TranslationRunErrorCode.TRANSLATION_INTERRUPTED.value

        # The recovered run is claimable again.
        claimed = await _claim(session_factory, run_id, uuid4().hex)
        assert claimed is not None
        assert claimed.attempts == 2

    async def test_unexpired_lease_is_not_recovered(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        run_id = await _enqueue_run(pg_session)
        worker = _make_worker(session_factory, FakeTranslationProvider())
        token = uuid4().hex
        assert await _claim(session_factory, run_id, token) is not None

        await worker._recovery_pass()

        run = await _fetch_run(pg_session, run_id)
        assert run.status == "processing"
        assert run.processing_token == token
        assert run.attempts == 1

    async def test_attempts_increment_once_per_claim_and_not_on_reschedule(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        run_id = await _enqueue_run(pg_session)
        token = uuid4().hex
        assert await _claim(session_factory, run_id, token) is not None

        # A failed attempt records its code; the reschedule requeues without
        # consuming another attempt.
        async with session_factory() as session:
            failed = await TranslationRepository(session).fail_run(
                run_id, token, TranslationRunErrorCode.PROVIDER_TRANSIENT.value, "boom"
            )
            assert failed is not None
            rescheduled = await TranslationRepository(session).reschedule_failed_run(
                run_id,
                error_code=TranslationRunErrorCode.PROVIDER_TRANSIENT.value,
                max_attempts=3,
            )
            await session.commit()
        assert rescheduled is not None
        assert rescheduled.status == "pending"
        assert rescheduled.attempts == 1

        assert await _claim(session_factory, run_id, uuid4().hex) is not None
        run = await _fetch_run(pg_session, run_id)
        assert run.attempts == 2


class TestHeartbeatAndFencing:
    async def test_heartbeat_renews_lease_for_owner(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        run_id = await _enqueue_run(pg_session)
        worker = _make_worker(session_factory, FakeTranslationProvider())
        token = uuid4().hex
        assert await _claim(session_factory, run_id, token) is not None

        assert await worker._renew_lease(run_id, token) is True
        assert await worker._owns_run(run_id, token) is True
        run = await _fetch_run(pg_session, run_id)
        assert run.lease_expires_at is not None
        assert run.lease_expires_at > datetime.now(timezone.utc)

    async def test_heartbeat_rejects_wrong_token(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        run_id = await _enqueue_run(pg_session)
        worker = _make_worker(session_factory, FakeTranslationProvider())
        token = uuid4().hex
        assert await _claim(session_factory, run_id, token) is not None

        # An external actor replaces the token: heartbeat and probes must fail.
        row = await pg_session.get(TranslationRun, run_id)
        assert row is not None
        row.processing_token = uuid4().hex
        await pg_session.commit()

        assert await worker._renew_lease(run_id, token) is False
        assert await worker._owns_run(run_id, token) is False

    async def test_stale_owner_is_fenced_after_recovery_and_reclaim(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        run_id = await _enqueue_run(pg_session)
        worker = _make_worker(session_factory, FakeTranslationProvider())
        stale_token = uuid4().hex
        assert await _claim(session_factory, run_id, stale_token) is not None

        await _expire_lease(pg_session, run_id)
        await worker._recovery_pass()
        fresh_token = uuid4().hex
        assert await _claim(session_factory, run_id, fresh_token) is not None

        # Every stale-owner lifecycle write matches zero rows.
        async with session_factory() as session:
            repository = TranslationRepository(session)
            assert await repository.renew_lease(run_id, stale_token, _future_lease()) is None
            assert await repository.complete_run(run_id, stale_token) is None
            assert await repository.fail_run(run_id, stale_token, "x", "y") is None
            assert await repository.owns_run(run_id, stale_token) is False
            await session.commit()

        # And a stale-owner segment insert is rejected by the ownership probe.
        expected = await _expected_segments(pg_session, run_id)
        async with session_factory() as session:
            with pytest.raises(TranslationOwnershipLostError):
                await TranslationRepository(session).insert_segment(
                    run_id,
                    _segment_input_for(expected[0]),
                    ownership_token=stale_token,
                )
            await session.commit()

        run = await _fetch_run(pg_session, run_id)
        assert run.status == "processing"
        assert run.processing_token == fresh_token


class TestSequentialProcessing:
    async def test_run_completes_segments_in_total_order(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        provider = FakeTranslationProvider()
        run_id = await _enqueue_run(pg_session, provider)
        expected = await _expected_segments(pg_session, run_id)
        worker = _make_worker(session_factory, provider)

        await _run_one_attempt(worker)

        run = await _fetch_run(pg_session, run_id)
        assert run.status == "completed"
        assert run.processing_token is None
        assert run.lease_expires_at is None
        assert run.error_code is None
        assert run.error_message is None
        assert run.attempts == 1
        # translated_count agrees with the persisted row count and budget.
        assert run.translated_count == run.segment_count == len(expected) == 5
        # Provider calls happened strictly sequentially in the total order.
        assert [call.paragraph_id for call in provider.calls] == [
            segment.paragraph_id for segment in expected
        ]
        persisted = await TranslationRepository(pg_session).list_segments(run_id)
        assert [row.paragraph_id for row in persisted] == [
            segment.paragraph_id for segment in expected
        ]

    async def test_stops_at_first_failing_segment(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        provider = FakeTranslationProvider()
        run_id = await _enqueue_run(pg_session, provider)
        expected = await _expected_segments(pg_session, run_id)
        provider.errors[expected[2].paragraph_id] = ProviderTransientError("upstream down")
        worker = _make_worker(session_factory, provider)

        await _run_one_attempt(worker)

        # The failing segment was attempted (and failed); the segments after
        # it were never attempted in this attempt.
        assert [call.paragraph_id for call in provider.calls] == [
            segment.paragraph_id for segment in expected[:3]
        ]
        run = await _fetch_run(pg_session, run_id)
        assert run.status == "pending"  # retryable code rescheduled it
        assert run.error_code == TranslationRunErrorCode.PROVIDER_TRANSIENT.value
        assert run.attempts == 1
        assert await TranslationRepository(pg_session).count_segments(run_id) == 2

    async def test_permanent_validation_error_is_terminal(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        provider = FakeTranslationProvider()
        run_id = await _enqueue_run(pg_session, provider)
        expected = await _expected_segments(pg_session, run_id)
        # A result echoing a foreign paragraph_id fails hard validation.
        provider.responses[expected[1].paragraph_id] = TranslationSegmentDTO(
            paragraph_id="b" * 64,
            translated_text="перевод",
            preservation=_flags(),
            warnings=(),
        )
        worker = _make_worker(session_factory, provider)

        await _run_one_attempt(worker)

        run = await _fetch_run(pg_session, run_id)
        assert run.status == "failed"
        assert run.error_code == TranslationRunErrorCode.VALIDATION_PERMANENT.value
        assert run.attempts == 1
        assert await TranslationRepository(pg_session).count_segments(run_id) == 1

        # A terminal failed run is never claimed again.
        await worker._dispatch_pass()
        assert worker._active == {}

    async def test_transient_failure_then_success_completes(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        provider = FakeTranslationProvider()
        run_id = await _enqueue_run(pg_session, provider)
        expected = await _expected_segments(pg_session, run_id)
        failing_pid = expected[1].paragraph_id
        provider.errors[failing_pid] = ProviderTransientError("upstream down")
        worker = _make_worker(session_factory, provider)

        await _run_one_attempt(worker)
        run = await _fetch_run(pg_session, run_id)
        assert run.status == "pending"
        assert run.error_code == TranslationRunErrorCode.PROVIDER_TRANSIENT.value

        provider.errors.pop(failing_pid)
        await _run_one_attempt(worker)

        run = await _fetch_run(pg_session, run_id)
        assert run.status == "completed"
        assert run.attempts == 2
        # The persisted first segment was never re-translated; the failed
        # segment was called twice (once per attempt) — it was never
        # persisted, so the resumed attempt retried exactly it.
        called_pids = [call.paragraph_id for call in provider.calls]
        assert called_pids.count(expected[0].paragraph_id) == 1
        assert called_pids.count(failing_pid) == 2
        assert called_pids.count(expected[3].paragraph_id) == 1
        assert called_pids.count(expected[4].paragraph_id) == 1

    async def test_resume_skips_persisted_segments_without_provider_calls(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        provider = FakeTranslationProvider()
        run_id = await _enqueue_run(pg_session, provider)
        expected = await _expected_segments(pg_session, run_id)

        # Pre-persist the first two segments as a previous attempt did.
        repository = TranslationRepository(pg_session)
        for segment in expected[:2]:
            await repository.insert_segment(run_id, _segment_input_for(segment))
        await pg_session.commit()

        worker = _make_worker(session_factory, provider)
        await _run_one_attempt(worker)

        run = await _fetch_run(pg_session, run_id)
        assert run.status == "completed"
        # No provider call for the persisted prefix; resume started at the
        # first missing segment.
        called_pids = [call.paragraph_id for call in provider.calls]
        assert called_pids == [segment.paragraph_id for segment in expected[2:]]
        # The persisted prefix is untouched.
        persisted = {row.paragraph_id: row for row in await repository.list_segments(run_id)}
        for segment in expected[:2]:
            assert persisted[segment.paragraph_id].translated_text == "перевод"

    async def test_max_attempts_exhausted_keeps_run_failed(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        provider = FakeTranslationProvider()
        run_id = await _enqueue_run(pg_session, provider)
        expected = await _expected_segments(pg_session, run_id)
        provider.errors[expected[0].paragraph_id] = ProviderTransientError("always down")
        worker = _make_worker(session_factory, provider, max_attempts=3)

        for expected_attempts in (1, 2):
            await _run_one_attempt(worker)
            run = await _fetch_run(pg_session, run_id)
            assert run.attempts == expected_attempts
            assert run.status == "pending"

        await _run_one_attempt(worker)
        run = await _fetch_run(pg_session, run_id)
        assert run.attempts == 3
        assert run.status == "failed"
        assert run.error_code == TranslationRunErrorCode.PROVIDER_TRANSIENT.value

        # No further automatic attempts: the failed run is never claimed.
        await worker._dispatch_pass()
        assert worker._active == {}
        run = await _fetch_run(pg_session, run_id)
        assert run.attempts == 3

    async def test_provider_configuration_failure_is_terminal(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        provider = FakeTranslationProvider()
        run_id = await _enqueue_run(pg_session, provider)

        def _unavailable_factory(*_args: Any) -> FakeTranslationProvider:
            raise ProviderConfigurationError("provider not registered in this build")

        worker = _make_worker(session_factory, provider, provider_factory=_unavailable_factory)

        await _run_one_attempt(worker)

        run = await _fetch_run(pg_session, run_id)
        assert run.status == "failed"
        assert run.error_code == TranslationRunErrorCode.PROVIDER_CONFIGURATION.value
        assert run.attempts == 1
        # Non-retryable: never rescheduled, never claimed again.
        await worker._dispatch_pass()
        assert worker._active == {}
        assert provider.calls == []

    async def test_permanent_provider_client_error_is_terminal(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        provider = FakeTranslationProvider()
        run_id = await _enqueue_run(pg_session, provider)
        expected = await _expected_segments(pg_session, run_id)
        # A non-429 HTTP 4xx is a permanent provider failure (Task 06.6.1).
        provider.errors[expected[1].paragraph_id] = ProviderClientError(
            "translation provider returned client error status 401", 401
        )
        worker = _make_worker(session_factory, provider)

        await _run_one_attempt(worker)

        run = await _fetch_run(pg_session, run_id)
        assert run.status == "failed"
        assert run.error_code == TranslationRunErrorCode.PROVIDER_CLIENT_PERMANENT.value
        assert run.attempts == 1
        # The run is never returned to pending and never claimed again.
        await worker._dispatch_pass()
        assert worker._active == {}
        run = await _fetch_run(pg_session, run_id)
        assert run.status == "failed"
        # Only the prefix before the failing segment was attempted.
        assert [call.paragraph_id for call in provider.calls] == [
            segment.paragraph_id for segment in expected[:2]
        ]
        assert await TranslationRepository(pg_session).count_segments(run_id) == 1

    @pytest.mark.parametrize(
        ("make_error", "expected_code"),
        [
            (lambda: ProviderRateLimitedError("rate limited"), "provider_transient"),
            (lambda: ProviderServerError("server error", 503), "provider_transient"),
            (lambda: ProviderTimeoutError("request timed out"), "provider_transient"),
            (lambda: ProviderTransportError("endpoint unreachable"), "provider_transient"),
            (lambda: ProviderResponseError("invalid json"), "provider_response_malformed"),
        ],
    )
    async def test_retryable_provider_errors_are_rescheduled(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        make_error: Any,
        expected_code: str,
    ) -> None:
        provider = FakeTranslationProvider()
        run_id = await _enqueue_run(pg_session, provider)
        expected = await _expected_segments(pg_session, run_id)
        provider.errors[expected[0].paragraph_id] = make_error()
        worker = _make_worker(session_factory, provider)

        await _run_one_attempt(worker)

        # Retryable failures requeue the run while the budget remains.
        run = await _fetch_run(pg_session, run_id)
        assert run.status == "pending"
        assert run.error_code == expected_code
        assert run.attempts == 1

    async def test_retryable_provider_error_stays_failed_at_budget(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        provider = FakeTranslationProvider()
        run_id = await _enqueue_run(pg_session, provider)
        expected = await _expected_segments(pg_session, run_id)
        provider.errors[expected[0].paragraph_id] = ProviderServerError(
            "translation provider returned server error status 500", 500
        )
        worker = _make_worker(session_factory, provider, max_attempts=2)

        await _run_one_attempt(worker)
        run = await _fetch_run(pg_session, run_id)
        assert run.status == "pending"
        assert run.attempts == 1

        await _run_one_attempt(worker)
        run = await _fetch_run(pg_session, run_id)
        assert run.status == "failed"
        assert run.error_code == TranslationRunErrorCode.PROVIDER_TRANSIENT.value
        assert run.attempts == 2
        # Budget exhausted: no further automatic attempts.
        await worker._dispatch_pass()
        assert worker._active == {}
        run = await _fetch_run(pg_session, run_id)
        assert run.status == "failed"


class TestConfiguration:
    def test_heartbeat_interval_must_be_smaller_than_lease(
        self, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        with pytest.raises(ValueError, match="heartbeat"):
            TranslationWorker(
                session_factory=session_factory,
                lease_duration_seconds=60.0,
                heartbeat_interval_seconds=60.0,
            )

    def test_retryable_codes_classification(self) -> None:
        assert TranslationRunErrorCode.PROVIDER_TRANSIENT in RETRYABLE_TRANSLATION_ERROR_CODES
        assert (
            TranslationRunErrorCode.PROVIDER_RESPONSE_MALFORMED in RETRYABLE_TRANSLATION_ERROR_CODES
        )
        assert TranslationRunErrorCode.TRANSLATION_INCOMPLETE in RETRYABLE_TRANSLATION_ERROR_CODES
        # Deterministic/configuration failures and the interruption code are
        # never rescheduled by the retryable set (§11.2).
        assert (
            TranslationRunErrorCode.PROVIDER_CONFIGURATION not in RETRYABLE_TRANSLATION_ERROR_CODES
        )
        # Permanent provider client errors (HTTP 4xx other than 429) are
        # terminal for polling (§11.2).
        assert (
            TranslationRunErrorCode.PROVIDER_CLIENT_PERMANENT
            not in RETRYABLE_TRANSLATION_ERROR_CODES
        )
        assert TranslationRunErrorCode.VALIDATION_PERMANENT not in RETRYABLE_TRANSLATION_ERROR_CODES
        assert (
            TranslationRunErrorCode.INVALID_SOURCE_ARTIFACT not in RETRYABLE_TRANSLATION_ERROR_CODES
        )
        assert (
            TranslationRunErrorCode.TRANSLATION_INTERRUPTED not in RETRYABLE_TRANSLATION_ERROR_CODES
        )


class TestCompletenessGate:
    async def test_gate_rejects_inconsistent_translated_count(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        provider = FakeTranslationProvider()
        run_id = await _enqueue_run(pg_session, provider)
        expected = await _expected_segments(pg_session, run_id)
        # All rows persisted behind the counter's back: translated_count stays
        # 0 while 5 segments exist — the gate must never declare completed.
        for segment in expected:
            await _add_segment_row(
                pg_session,
                run_id,
                segment.paragraph_id,
                segment.section_position,
                segment.kind,
                segment.paragraph_index,
                "sec",
            )

        worker = _make_worker(session_factory, provider)
        await _run_one_attempt(worker)

        run = await _fetch_run(pg_session, run_id)
        assert run.status != "completed"
        assert run.status == "pending"  # retryable code rescheduled it
        assert run.error_code == TranslationRunErrorCode.TRANSLATION_INCOMPLETE.value
        # Every segment was already persisted: the provider was never called.
        assert provider.calls == []

    async def test_gate_rejects_extra_segment_as_permanent(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        provider = FakeTranslationProvider()
        run_id = await _enqueue_run(pg_session, provider)
        expected = await _expected_segments(pg_session, run_id)
        for segment in expected:
            await _add_segment_row(
                pg_session,
                run_id,
                segment.paragraph_id,
                segment.section_position,
                segment.kind,
                segment.paragraph_index,
                "sec",
            )
        # An extra row outside the expected set is a permanent violation.
        await _add_segment_row(
            pg_session,
            run_id,
            compute_paragraph_id(0, "sec-extra", "paragraph", 0),
            99,
            "paragraph",
            0,
            "sec-extra",
        )

        worker = _make_worker(session_factory, provider)
        await _run_one_attempt(worker)

        run = await _fetch_run(pg_session, run_id)
        assert run.status != "completed"
        assert run.status == "failed"
        assert run.error_code == TranslationRunErrorCode.VALIDATION_PERMANENT.value
        # Non-retryable: the failed run stays terminal.
        await worker._dispatch_pass()
        assert worker._active == {}

    async def test_empty_document_completes_with_zero_segments(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        provider = FakeTranslationProvider()
        run_id = await _enqueue_run(pg_session, provider, structured=structured_empty_document())

        worker = _make_worker(session_factory, provider)
        await _run_one_attempt(worker)

        run = await _fetch_run(pg_session, run_id)
        assert run.status == "completed"
        assert run.segment_count == 0
        assert run.translated_count == 0
        assert provider.calls == []


class TestShutdown:
    async def test_graceful_shutdown_cancels_stuck_attempt_and_releases_claim(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        gated = GatedProvider()
        run_id = await _enqueue_run(pg_session, gated)
        worker = _make_worker(
            session_factory, gated, drain_timeout_seconds=0.2, heartbeat_interval_seconds=5.0
        )
        try:
            await worker.start()
            assert await asyncio.wait_for(gated.started.wait(), timeout=10)
            # Drain timeout elapses: the stuck attempt is cancelled and its
            # claim released so the run can resume after the shutdown.
            await worker.stop()
        finally:
            gated.started.set()

        assert not worker.running
        run = await _fetch_run(pg_session, run_id)
        assert run.status != "completed"
        assert run.status == "pending"
        assert run.processing_token is None
        assert run.lease_expires_at is None
        assert run.error_code == TranslationRunErrorCode.TRANSLATION_INTERRUPTED.value
        assert await TranslationRepository(pg_session).count_segments(run_id) == 0

    async def test_graceful_shutdown_waits_for_active_attempt(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        provider = DelayedProvider(0.1)
        run_id = await _enqueue_run(pg_session, provider)
        worker = _make_worker(
            session_factory, provider, drain_timeout_seconds=5.0, heartbeat_interval_seconds=5.0
        )

        await worker.start()
        # Wait until the attempt is actively processing before shutting down.
        for _ in range(1000):
            if provider.calls:
                break
            await asyncio.sleep(0.01)
        assert provider.calls, "the worker never started processing the run"
        # Shutdown while an attempt is active: it is allowed to finish.
        await worker.stop()

        assert not worker.running
        run = await _fetch_run(pg_session, run_id)
        assert run.status == "completed"
        assert len(provider.calls) == 5

    async def test_stop_without_start_is_noop(
        self, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        worker = _make_worker(session_factory, FakeTranslationProvider())
        await worker.stop()
        assert not worker.running

    async def test_double_start_raises(
        self, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        worker = _make_worker(session_factory, FakeTranslationProvider())
        await worker.start()
        try:
            with pytest.raises(RuntimeError, match="already started"):
                await worker.start()
        finally:
            await worker.stop()


class TestTransactionRule:
    async def test_no_open_transaction_during_provider_call(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        tracker = TrackingSessionFactory(session_factory)
        provider = TransactionCheckingProvider(tracker)
        run_id = await _enqueue_run(pg_session, provider)
        worker = _make_worker(tracker, provider)

        await _run_one_attempt(worker)

        run = await _fetch_run(pg_session, run_id)
        assert run.status == "completed"
        assert len(provider.calls) == 5
        # The assertion inside TransactionCheckingProvider already verified
        # every provider call ran with no open transaction anywhere.
        assert tracker.sessions


class TestLogging:
    async def test_failure_logs_do_not_leak_document_text_or_secrets(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        provider = FakeTranslationProvider()
        run_id = await _enqueue_run(pg_session, provider)
        expected = await _expected_segments(pg_session, run_id)
        # The upstream error string embeds a fake secret and document text;
        # neither may reach the worker's logs or the persisted error fields.
        provider.errors[expected[0].paragraph_id] = ProviderTransientError(
            "upstream rejected request: SECRET-TOKEN-XYZ (We measured 42 samples.)"
        )
        worker = _make_worker(session_factory, provider)

        with caplog.at_level(logging.INFO):
            await _run_one_attempt(worker)

        logged = caplog.text
        assert "SECRET-TOKEN-XYZ" not in logged
        assert "We measured 42 samples" not in logged
        run = await _fetch_run(pg_session, run_id)
        error_message = run.error_message or ""
        assert "SECRET-TOKEN-XYZ" not in error_message
        assert "We measured 42 samples" not in error_message


class TestTranslationWorkerLifespan:
    """Application lifespan integration: translation worker start/stop."""

    @staticmethod
    def _patch_common(monkeypatch: pytest.MonkeyPatch) -> list[str]:
        main_module: Any = sys.modules["researchos.main"]
        order: list[str] = []

        class FakeProvider:
            async def aclose(self) -> None:
                order.append("provider")

        async def fake_init_db() -> None:
            return None

        async def fake_dispose_db() -> None:
            order.append("dispose_db")

        monkeypatch.setattr(main_module, "OpenAlexProvider", FakeProvider)
        monkeypatch.setattr(main_module, "init_db", fake_init_db)
        monkeypatch.setattr(main_module, "dispose_db", fake_dispose_db)
        return order

    async def test_disabled_app_does_not_start_translation_worker(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        from researchos.core.config import Settings
        from researchos.main import create_app

        main_module: Any = sys.modules["researchos.main"]
        self._patch_common(monkeypatch)
        monkeypatch.setattr(
            main_module,
            "get_settings",
            lambda: Settings(storage_root=tmp_path / "docs"),
        )

        app = create_app()
        async with app.router.lifespan_context(app):
            assert not hasattr(app.state, "translation_worker")

    async def test_enabled_app_starts_worker_and_stops_it_before_disposal(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        from researchos.core.config import Settings
        from researchos.main import create_app

        main_module: Any = sys.modules["researchos.main"]
        order = self._patch_common(monkeypatch)

        class FakeWorker:
            def __init__(self, **kwargs: Any) -> None:
                self.kwargs = kwargs
                self.started = False
                self.stopped = False

            async def start(self) -> None:
                order.append("translation_worker_start")
                self.started = True

            async def stop(self) -> None:
                order.append("translation_worker_stop")
                self.stopped = True

        monkeypatch.setattr(main_module, "TranslationWorker", FakeWorker)
        monkeypatch.setattr(
            main_module,
            "get_settings",
            lambda: Settings(storage_root=tmp_path / "docs", translation_worker_enabled=True),
        )

        app = create_app()
        async with app.router.lifespan_context(app):
            worker = app.state.translation_worker
            assert isinstance(worker, FakeWorker)
            assert worker.started

        assert worker.stopped
        # The worker must stop before the engine is disposed.
        assert order == [
            "translation_worker_start",
            "translation_worker_stop",
            "provider",
            "dispose_db",
        ]


# __TESTS_ANCHOR__
