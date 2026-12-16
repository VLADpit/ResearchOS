"""Tests for the persistent document processing worker.

All behavioral tests run against the shared PostgreSQL test database
(skipped when ``TEST_DATABASE_URL`` is unset): claiming, lease renewal,
recovery, retries and shutdown are PostgreSQL-specific concurrency
behaviors and are never emulated with SQLite. Concurrency is orchestrated
with threading events (gated/blocked extractors) and direct invocation of
the worker's internal passes, so results are deterministic and not
timing-dependent. Synthetic PDF bytes only; no external services.
"""

import asyncio
import hashlib
import io
import sys
import threading
from collections.abc import AsyncGenerator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, BinaryIO
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from researchos.documents.extraction import InvalidPdfError, PdfReadError
from researchos.documents.extraction.dto import (
    ExtractedDocumentDTO,
    ExtractedPageDTO,
    ExtractionWarningDTO,
)
from researchos.documents.models import Document, DocumentStatus, ExtractionResult
from researchos.documents.processing import (
    DocumentProcessingService,
    ProcessingErrorCode,
)
from researchos.documents.processing import worker as worker_module
from researchos.documents.processing.worker import (
    RETRYABLE_ERROR_CODES,
    DocumentProcessingWorker,
)
from researchos.documents.repository import DocumentRepository, ExtractionResultRepository
from researchos.documents.service import DocumentService
from researchos.documents.storage import LocalStorageAdapter
from researchos.papers.models import Paper

PDF_CONTENT = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"
CHECKSUM = hashlib.sha256(PDF_CONTENT).hexdigest()


def _sample_dto() -> ExtractedDocumentDTO:
    return ExtractedDocumentDTO(
        parser_name="stub-parser",
        parser_version="9.9.9",
        page_count=1,
        extracted_metadata={},
        pages=[ExtractedPageDTO(page_number=1, text="alpha")],
        warnings=[ExtractionWarningDTO(code="page_empty", message="Page is empty", page_number=1)],
    )


class StubExtractor:
    """Minimal PdfExtractor returning a fixed DTO or raising a fixed error."""

    def __init__(
        self, dto: ExtractedDocumentDTO | None = None, exc: Exception | None = None
    ) -> None:
        self._dto = dto
        self._exc = exc
        self.calls = 0

    def extract(self, content: BinaryIO) -> ExtractedDocumentDTO:
        self.calls += 1
        if self._exc is not None:
            raise self._exc
        if self._dto is None:
            raise AssertionError("stub extractor misconfigured")
        return self._dto


class GatedExtractor:
    """Signals ``started`` when extraction begins, blocks until ``proceed``.

    Deterministic orchestration for concurrency tests: no timing delays.
    """

    def __init__(self) -> None:
        self.started = threading.Event()
        self.proceed = threading.Event()
        self.calls = 0

    def extract(self, content: BinaryIO) -> ExtractedDocumentDTO:
        self.calls += 1
        self.started.set()
        if not self.proceed.wait(timeout=10):
            raise AssertionError("gated extractor was never released")
        return _sample_dto()


class FakeStorage:
    """Storage double serving fixed in-memory content."""

    def __init__(self, content: bytes = PDF_CONTENT) -> None:
        self._content = content

    def save(self, checksum: str, content: BinaryIO, *, extension: str = "pdf") -> str:
        raise NotImplementedError("worker never writes to storage")

    def open_read(self, checksum: str, *, extension: str = "pdf") -> BinaryIO:
        return io.BytesIO(self._content)

    def exists(self, checksum: str, *, extension: str = "pdf") -> bool:
        return True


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


async def _create_pending_document(
    pg_session: AsyncSession, storage: LocalStorageAdapter, external_id: str = "W1"
) -> Document:
    """Seed a paper and an uploaded (pending) document with the synthetic PDF."""
    paper = Paper(source="openalex", external_id=external_id, title=f"Paper {external_id}")
    pg_session.add(paper)
    await pg_session.commit()
    return await DocumentService(pg_session, storage).upload(
        paper_id=paper.id,
        original_filename="paper.pdf",
        mime_type="application/pdf",
        content=io.BytesIO(PDF_CONTENT),
    )


def _make_worker(
    factory: async_sessionmaker[AsyncSession],
    extractor: object,
    **overrides: Any,
) -> DocumentProcessingWorker:
    """Worker with test-friendly defaults (long poll, short drain)."""
    defaults: dict[str, Any] = {
        "session_factory": factory,
        "storage": FakeStorage(),
        "extractor": extractor,
        "poll_interval_seconds": 5.0,
        "max_concurrency": 1,
        "lease_duration_seconds": 60.0,
        "max_attempts": 3,
        "drain_timeout_seconds": 0.2,
    }
    defaults.update(overrides)
    return DocumentProcessingWorker(**defaults)


async def _run_active_attempts(worker: DocumentProcessingWorker) -> None:
    """Await every attempt task currently tracked by the worker."""
    tasks = list(worker._active)
    if tasks:
        await asyncio.gather(*tasks)


def _future_lease(seconds: float = 60.0) -> datetime:
    return datetime.now(timezone.utc) + timedelta(seconds=seconds)


async def _expire_lease(pg_session: AsyncSession, document: Document) -> None:
    """Simulate a crashed worker: move the lease deadline into the past."""
    row = await pg_session.get(Document, document.id)
    assert row is not None
    row.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    await pg_session.commit()


class TestClaiming:
    async def test_two_workers_claim_same_document_exactly_one_wins(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        tmp_path: Path,
    ) -> None:
        document = await _create_pending_document(pg_session, LocalStorageAdapter(tmp_path / "d"))
        document_id = document.id

        async def claim(token: str) -> Document | None:
            async with session_factory() as session:
                claimed = await DocumentRepository(session).claim_pending(
                    document_id, token, _future_lease()
                )
                await session.commit()
                return claimed

        # Separate sessions/connections race on the same pending row; the
        # atomic conditional UPDATE guarantees a single winner.
        results = await asyncio.gather(claim(uuid4().hex), claim(uuid4().hex))
        winners = [result for result in results if result is not None]
        assert len(winners) == 1

        await pg_session.refresh(document)
        assert document.status == DocumentStatus.PROCESSING
        assert document.processing_token is not None
        assert document.attempts == 1

    async def test_claim_assigns_unique_token_and_lease(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        tmp_path: Path,
    ) -> None:
        document = await _create_pending_document(pg_session, LocalStorageAdapter(tmp_path / "d"))
        token_a, token_b = uuid4().hex, uuid4().hex
        assert token_a != token_b

        async with session_factory() as session:
            claimed = await DocumentRepository(session).claim_pending(
                document.id, token_a, _future_lease()
            )
            await session.commit()
        assert claimed is not None
        # A second claim cannot succeed while the document is processing.
        async with session_factory() as session:
            loser = await DocumentRepository(session).claim_pending(
                document.id, token_b, _future_lease()
            )
            assert loser is None

        await pg_session.refresh(document)
        assert document.processing_token == token_a
        assert document.lease_expires_at is not None
        assert document.lease_expires_at.tzinfo is not None
        assert document.attempts == 1

    async def test_attempts_increment_exactly_once_per_claim(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        tmp_path: Path,
    ) -> None:
        document = await _create_pending_document(pg_session, LocalStorageAdapter(tmp_path / "d"))
        worker = _make_worker(session_factory, StubExtractor())

        async with session_factory() as session:
            await DocumentRepository(session).claim_pending(
                document.id, uuid4().hex, _future_lease()
            )
            await session.commit()
        await pg_session.refresh(document)
        assert document.attempts == 1

        # Recovery does not consume a retry attempt: it only requeues.
        await _expire_lease(pg_session, document)
        await worker._recovery_pass()
        await pg_session.refresh(document)
        assert document.status == DocumentStatus.PENDING
        assert document.attempts == 1

        async with session_factory() as session:
            await DocumentRepository(session).claim_pending(
                document.id, uuid4().hex, _future_lease()
            )
            await session.commit()
        await pg_session.refresh(document)
        assert document.attempts == 2


class TestLeaseRenewal:
    async def test_renewal_fails_after_ownership_lost(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        tmp_path: Path,
    ) -> None:
        document = await _create_pending_document(pg_session, LocalStorageAdapter(tmp_path / "d"))
        worker = _make_worker(session_factory, StubExtractor())
        token = uuid4().hex
        async with session_factory() as session:
            await DocumentRepository(session).claim_pending(document.id, token, _future_lease())
            await session.commit()

        # Renewal succeeds while the token still matches.
        assert await worker._renew_lease(document.id, token) is True

        # An external actor replaces the token: renewal must now fail.
        row = await pg_session.get(Document, document.id)
        assert row is not None
        row.processing_token = uuid4().hex
        await pg_session.commit()
        assert await worker._renew_lease(document.id, token) is False

    async def test_expired_lease_recovered_and_token_invalidated(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        tmp_path: Path,
    ) -> None:
        document = await _create_pending_document(pg_session, LocalStorageAdapter(tmp_path / "d"))
        worker = _make_worker(session_factory, StubExtractor())
        token = uuid4().hex
        async with session_factory() as session:
            await DocumentRepository(session).claim_pending(document.id, token, _future_lease())
            await session.commit()

        # Simulate a crashed worker: the lease deadline passes.
        await _expire_lease(pg_session, document)
        await worker._recovery_pass()

        await pg_session.refresh(document)
        assert document.status == DocumentStatus.PENDING
        assert document.processing_token is None
        assert document.lease_expires_at is None
        assert document.attempts == 1


class TestRecoveryBlocksStaleWorker:
    async def test_stale_worker_cannot_persist_after_recovery(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        tmp_path: Path,
    ) -> None:
        storage = LocalStorageAdapter(tmp_path / "d")
        document = await _create_pending_document(pg_session, storage)
        gated = GatedExtractor()
        worker = _make_worker(
            session_factory,
            gated,
            storage=storage,
            # Short lease: the renewal loop detects the recovered (cleared)
            # token within one renewal interval and abandons the attempt.
            lease_duration_seconds=0.3,
            drain_timeout_seconds=5.0,
        )

        await worker.start()
        assert await asyncio.to_thread(gated.started.wait, 10.0)

        # The worker "crashes": its lease expires while extraction is gated.
        await _expire_lease(pg_session, document)
        await worker._recovery_pass()
        await pg_session.refresh(document)
        assert document.status == DocumentStatus.PENDING
        assert document.processing_token is None

        gated.proceed.set()
        await worker.stop()

        # The stale attempt persisted nothing despite finishing extraction.
        count = await pg_session.scalar(select(func.count()).select_from(ExtractionResult))
        assert count == 0
        await pg_session.refresh(document)
        assert document.status == DocumentStatus.PENDING
        assert document.attempts == 1


class TestRetryPolicy:
    async def test_retryable_failure_retried_up_to_maximum(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        tmp_path: Path,
    ) -> None:
        document = await _create_pending_document(pg_session, LocalStorageAdapter(tmp_path / "d"))
        worker = _make_worker(
            session_factory, StubExtractor(exc=PdfReadError("broken")), max_attempts=3
        )

        # Attempts 1 and 2 fail with a retryable code and are requeued.
        for expected_attempts in (1, 2):
            await worker._dispatch_pass()
            assert len(worker._active) == 1
            await _run_active_attempts(worker)
            await pg_session.refresh(document)
            assert document.attempts == expected_attempts
            assert document.status == DocumentStatus.PENDING
            assert document.error_code == ProcessingErrorCode.PDF_READ_FAILED
            assert document.processing_token is None
            assert document.lease_expires_at is None

        # The third attempt exhausts the budget: the document stays failed.
        await worker._dispatch_pass()
        assert len(worker._active) == 1
        await _run_active_attempts(worker)
        await pg_session.refresh(document)
        assert document.attempts == 3
        assert document.status == DocumentStatus.FAILED
        assert document.error_code == ProcessingErrorCode.PDF_READ_FAILED

        # No further automatic attempts: the failed document is never claimed.
        await worker._dispatch_pass()
        assert worker._active == {}
        await pg_session.refresh(document)
        assert document.attempts == 3

    async def test_non_retryable_failure_is_not_retried(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        tmp_path: Path,
    ) -> None:
        document = await _create_pending_document(pg_session, LocalStorageAdapter(tmp_path / "d"))
        worker = _make_worker(
            session_factory, StubExtractor(exc=InvalidPdfError("bad")), max_attempts=3
        )

        await worker._dispatch_pass()
        await _run_active_attempts(worker)

        await pg_session.refresh(document)
        assert document.status == DocumentStatus.FAILED
        assert document.error_code == ProcessingErrorCode.PDF_INVALID
        assert document.attempts == 1

        # Deterministic failures are never requeued.
        await worker._dispatch_pass()
        assert worker._active == {}

    def test_retryable_codes_classification(self) -> None:
        assert ProcessingErrorCode.STORAGE_ERROR in RETRYABLE_ERROR_CODES
        assert ProcessingErrorCode.PDF_READ_FAILED in RETRYABLE_ERROR_CODES
        assert ProcessingErrorCode.PDF_EXTRACTION_FAILED in RETRYABLE_ERROR_CODES
        assert ProcessingErrorCode.EXTRACTION_UNEXPECTED in RETRYABLE_ERROR_CODES
        # Deterministic content/storage failures are never retried.
        assert ProcessingErrorCode.PDF_INVALID not in RETRYABLE_ERROR_CODES
        assert ProcessingErrorCode.PDF_ENCRYPTED not in RETRYABLE_ERROR_CODES
        assert ProcessingErrorCode.STORAGE_OBJECT_MISSING not in RETRYABLE_ERROR_CODES
        assert ProcessingErrorCode.STORAGE_CHECKSUM_MISMATCH not in RETRYABLE_ERROR_CODES


class TestSuccessfulAttempt:
    async def test_successful_processing_clears_lease_token_and_errors(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        tmp_path: Path,
    ) -> None:
        storage = LocalStorageAdapter(tmp_path / "d")
        document = await _create_pending_document(pg_session, storage)
        worker = _make_worker(session_factory, StubExtractor(dto=_sample_dto()), storage=storage)

        await worker._dispatch_pass()
        await _run_active_attempts(worker)

        await pg_session.refresh(document)
        assert document.status == DocumentStatus.COMPLETED
        assert document.processing_token is None
        assert document.lease_expires_at is None
        assert document.error_code is None
        assert document.error_message is None
        assert document.attempts == 1
        count = await pg_session.scalar(select(func.count()).select_from(ExtractionResult))
        assert count == 1

    async def test_worker_passes_exact_token_to_service(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        storage = LocalStorageAdapter(tmp_path / "d")
        document = await _create_pending_document(pg_session, storage)
        gated = GatedExtractor()
        captured: list[tuple[int, str | None]] = []
        real_service = DocumentProcessingService

        class SpyService(real_service):
            async def process_document(
                self, document_id: int, *, processing_token: str | None = None
            ) -> ExtractionResult:
                captured.append((document_id, processing_token))
                return await super().process_document(
                    document_id, processing_token=processing_token
                )

        monkeypatch.setattr(worker_module, "DocumentProcessingService", SpyService)
        worker = _make_worker(session_factory, gated, storage=storage, drain_timeout_seconds=5.0)

        await worker._dispatch_pass()
        assert await asyncio.to_thread(gated.started.wait, 10.0)

        # The service received exactly the token the worker persisted.
        assert len(captured) == 1
        received_document_id, received_token = captured[0]
        assert received_document_id == document.id
        assert received_token is not None
        await pg_session.refresh(document)
        assert document.processing_token == received_token

        gated.proceed.set()
        await _run_active_attempts(worker)
        await pg_session.refresh(document)
        assert document.status == DocumentStatus.COMPLETED


class TestShutdown:
    async def test_graceful_shutdown_waits_for_active_attempt(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        tmp_path: Path,
    ) -> None:
        storage = LocalStorageAdapter(tmp_path / "d")
        document = await _create_pending_document(pg_session, storage)
        gated = GatedExtractor()
        worker = _make_worker(session_factory, gated, storage=storage, drain_timeout_seconds=5.0)

        await worker.start()
        assert worker.running
        assert await asyncio.to_thread(gated.started.wait, 10.0)

        # Shutdown while an attempt is active: the attempt is allowed to
        # finish before the worker task ends.
        gated.proceed.set()
        await worker.stop()
        assert not worker.running

        await pg_session.refresh(document)
        assert document.status == DocumentStatus.COMPLETED
        count = await pg_session.scalar(select(func.count()).select_from(ExtractionResult))
        assert count == 1

    async def test_shutdown_cancels_stuck_attempt_and_releases_claim(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        tmp_path: Path,
    ) -> None:
        storage = LocalStorageAdapter(tmp_path / "d")
        document = await _create_pending_document(pg_session, storage)
        blocked = threading.Event()
        release = threading.Event()

        class BlockingExtractor:
            def extract(self, content: BinaryIO) -> ExtractedDocumentDTO:
                blocked.set()
                release.wait(timeout=10)
                return _sample_dto()

        worker = _make_worker(
            session_factory, BlockingExtractor(), storage=storage, drain_timeout_seconds=0.2
        )
        try:
            await worker.start()
            assert await asyncio.to_thread(blocked.wait, 10.0)
            # Drain timeout elapses: the stuck attempt is cancelled and its
            # claim released so no lease outlives the shutdown.
            await worker.stop()
        finally:
            release.set()

        assert not worker.running
        await pg_session.refresh(document)
        assert document.status == DocumentStatus.PENDING
        assert document.processing_token is None
        assert document.lease_expires_at is None
        count = await pg_session.scalar(select(func.count()).select_from(ExtractionResult))
        assert count == 0

    async def test_stop_without_start_is_noop(
        self, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        worker = _make_worker(session_factory, StubExtractor())
        await worker.stop()
        assert not worker.running

    async def test_double_start_raises(
        self, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        worker = _make_worker(session_factory, StubExtractor())
        await worker.start()
        try:
            with pytest.raises(RuntimeError, match="already started"):
                await worker.start()
        finally:
            await worker.stop()


class TestExtractionHistorySurvivesFailures:
    async def test_previous_success_survives_failed_reprocessing(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        tmp_path: Path,
    ) -> None:
        storage = LocalStorageAdapter(tmp_path / "d")
        document = await _create_pending_document(pg_session, storage)

        # First worker-driven run succeeds.
        success_worker = _make_worker(
            session_factory, StubExtractor(dto=_sample_dto()), storage=storage
        )
        await success_worker._dispatch_pass()
        await _run_active_attempts(success_worker)
        await pg_session.refresh(document)
        assert document.status == DocumentStatus.COMPLETED

        # Explicit reprocessing (pending again) then fails non-retryably.
        await DocumentRepository(pg_session).update_status(document.id, DocumentStatus.PENDING)
        await pg_session.commit()
        failing_worker = _make_worker(
            session_factory, StubExtractor(exc=InvalidPdfError("bad")), storage=storage
        )
        await failing_worker._dispatch_pass()
        await _run_active_attempts(failing_worker)

        # The earlier successful artifact remains accessible.
        results = await ExtractionResultRepository(pg_session).list_by_document(document.id)
        assert len(results) == 1
        assert results[0].parser_name == "stub-parser"
        await pg_session.refresh(document)
        assert document.status == DocumentStatus.FAILED
        assert document.error_code == ProcessingErrorCode.PDF_INVALID


class TestWorkerLifespan:
    """Application lifespan integration: worker start/stop ordering."""

    @staticmethod
    def _patch_common(monkeypatch: pytest.MonkeyPatch) -> list[str]:
        """Patch provider/DB hooks; return the recorded shutdown order list."""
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

    async def test_disabled_app_does_not_start_worker(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        from researchos.core.config import Settings
        from researchos.main import create_app

        main_module: Any = sys.modules["researchos.main"]
        self._patch_common(monkeypatch)
        monkeypatch.setattr(
            main_module, "get_settings", lambda: Settings(storage_root=tmp_path / "docs")
        )

        app = create_app()
        async with app.router.lifespan_context(app):
            assert not hasattr(app.state, "processing_worker")

    async def test_enabled_app_starts_worker_and_stops_it_before_disposal(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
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
                order.append("worker_start")
                self.started = True

            async def stop(self) -> None:
                order.append("worker_stop")
                self.stopped = True

        monkeypatch.setattr(main_module, "DocumentProcessingWorker", FakeWorker)
        monkeypatch.setattr(
            main_module,
            "get_settings",
            lambda: Settings(storage_root=tmp_path / "docs", worker_enabled=True),
        )

        app = create_app()
        async with app.router.lifespan_context(app):
            worker = app.state.processing_worker
            assert isinstance(worker, FakeWorker)
            assert worker.started

        assert worker.stopped
        # The worker must stop before the engine is disposed.
        assert order == ["worker_start", "worker_stop", "provider", "dispose_db"]
