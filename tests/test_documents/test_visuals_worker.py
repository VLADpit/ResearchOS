"""Tests for the persistent visual extraction worker (Task 07.4-V6).

All behavioral tests run against the shared PostgreSQL test database
(skipped when ``TEST_DATABASE_URL`` is unset): claiming, lease renewal,
recovery, fencing, retries and shutdown are PostgreSQL-specific concurrency
behaviors and are never emulated with SQLite. Both extractor kinds
(``pypdf-embedded`` and ``pdfplumber-regions``) are exercised with synthetic
PDF fixtures only; no external services.
"""

import asyncio
import hashlib
import threading
from collections.abc import AsyncGenerator
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, BinaryIO

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from researchos.documents.extraction import InvalidPdfError
from researchos.documents.models import Document, ExtractionResult
from researchos.documents.storage import LocalStorageAdapter, StorageError
from researchos.documents.visuals.models import (
    VisualAssetMethod,
    VisualExtractionRun,
    VisualExtractionRunStatus,
)
from researchos.documents.visuals.region_service import RegionExtractionService
from researchos.documents.visuals.repository import (
    VisualAssetRepository,
    VisualExtractionRunInput,
    VisualExtractionRunRepository,
)
from researchos.documents.visuals.service import VisualExtractionService
from researchos.documents.visuals.worker import (
    RETRYABLE_VISUAL_ERROR_CODES,
    VisualExtractionWorker,
)
from researchos.papers.models import Paper

from .visuals_fixtures import build_pdf, jpeg_xobject
from .visuals_region_fixtures import VectorPageSpec, build_vector_pdf, fill_rect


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


async def _create_anchor(
    pg_session: AsyncSession, pdf_bytes: bytes, storage: LocalStorageAdapter, external_id: str
) -> tuple[Document, ExtractionResult]:
    """Persist the PDF into storage and build the paper->document->extraction chain."""
    checksum = hashlib.sha256(pdf_bytes).hexdigest()
    storage.save(checksum, BytesIO(pdf_bytes))
    paper = Paper(source="openalex", external_id=external_id, title=f"Paper {external_id}")
    pg_session.add(paper)
    await pg_session.commit()
    document = Document(
        paper_id=paper.id,
        original_filename="paper.pdf",
        mime_type="application/pdf",
        file_size_bytes=len(pdf_bytes),
        sha256_checksum=checksum,
        storage_key=f"sha256/{checksum[:2]}/{checksum}.pdf",
    )
    pg_session.add(document)
    await pg_session.commit()
    result = ExtractionResult(
        document_id=document.id,
        parser_name="pypdf",
        parser_version="7.3.1",
        page_count=1,
        extracted_metadata={},
        pages=[{"page_number": 1, "text": "Hello"}],
        warnings=[],
    )
    pg_session.add(result)
    await pg_session.commit()
    return document, result


def _make_worker(
    factory: async_sessionmaker[AsyncSession],
    storage: LocalStorageAdapter,
    **overrides: Any,
) -> VisualExtractionWorker:
    """Worker with test-friendly defaults (long poll, short drain)."""
    defaults: dict[str, Any] = {
        "session_factory": factory,
        "storage": storage,
        "poll_interval_seconds": 5.0,
        "max_concurrency": 1,
        "lease_duration_seconds": 60.0,
        "heartbeat_interval_seconds": 20.0,
        "max_attempts": 3,
        "drain_timeout_seconds": 0.2,
    }
    defaults.update(overrides)
    return VisualExtractionWorker(**defaults)


async def _await_active_attempts(worker: VisualExtractionWorker) -> None:
    """Await every attempt task currently tracked by the worker."""
    tasks = list(worker._active)
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def _claim(
    factory: async_sessionmaker[AsyncSession], run_id: int, token: str
) -> VisualExtractionRun | None:
    async with factory() as session:
        claimed = await VisualExtractionRunRepository(session).claim_run(
            run_id, token, datetime.now(timezone.utc) + timedelta(minutes=5)
        )
        await session.commit()
    return claimed


def _raster_pdf() -> bytes:
    return build_pdf([jpeg_xobject("Im0", 16, 16)], [["Im0"]])


def _vector_pdf() -> bytes:
    return build_vector_pdf([VectorPageSpec(content=fill_rect(100, 500, 100, 100))])


class TestClaiming:
    async def test_two_workers_claim_same_run_exactly_one_wins(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        tmp_path: Path,
    ) -> None:
        storage = LocalStorageAdapter(tmp_path / "store")
        document, extraction = await _create_anchor(pg_session, _raster_pdf(), storage, "W1")
        service = VisualExtractionService(pg_session, storage)
        enqueue = await service.enqueue_extraction(document.id, extraction.id)

        first = await _claim(session_factory, enqueue.run_id, "token-a")
        second = await _claim(session_factory, enqueue.run_id, "token-b")
        assert first is not None
        assert second is None

    async def test_attempts_increment_exactly_once_per_claim(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        tmp_path: Path,
    ) -> None:
        storage = LocalStorageAdapter(tmp_path / "store")
        document, extraction = await _create_anchor(pg_session, _raster_pdf(), storage, "W2")
        service = VisualExtractionService(pg_session, storage)
        enqueue = await service.enqueue_extraction(document.id, extraction.id)

        assert await _claim(session_factory, enqueue.run_id, "token-a") is not None
        # The second claim cannot succeed while the token is set: attempts
        # are only ever incremented by a successful claim.
        assert await _claim(session_factory, enqueue.run_id, "token-b") is None
        async with session_factory() as session:
            run = await VisualExtractionRunRepository(session).get_by_id(enqueue.run_id)
        assert run is not None
        assert run.attempts == 1


class TestSuccessfulRun:
    async def test_worker_completes_embedded_raster_run(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        tmp_path: Path,
    ) -> None:
        storage = LocalStorageAdapter(tmp_path / "store")
        document, extraction = await _create_anchor(pg_session, _raster_pdf(), storage, "W3")
        service = VisualExtractionService(pg_session, storage)
        enqueue = await service.enqueue_extraction(document.id, extraction.id)

        worker = _make_worker(session_factory, storage)
        await worker._dispatch_pass()
        await _await_active_attempts(worker)

        async with session_factory() as session:
            run = await VisualExtractionRunRepository(session).get_by_id(enqueue.run_id)
            assets, total = await VisualAssetRepository(session).list_for_run(enqueue.run_id)
        assert run is not None
        assert run.status == VisualExtractionRunStatus.COMPLETED.value
        assert run.attempts == 1
        assert run.asset_count == 1
        assert run.processing_token is None
        assert run.lease_expires_at is None
        assert run.completed_at is not None
        assert total == 1
        assert assets[0].method == VisualAssetMethod.EMBEDDED_RASTER.value
        assert assets[0].bbox is None

    async def test_worker_completes_region_run(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        tmp_path: Path,
    ) -> None:
        storage = LocalStorageAdapter(tmp_path / "store")
        document, extraction = await _create_anchor(pg_session, _vector_pdf(), storage, "W4")
        service = RegionExtractionService(pg_session, storage)
        enqueue = await service.enqueue_region_extraction(document.id, extraction.id)

        worker = _make_worker(session_factory, storage)
        await worker._dispatch_pass()
        await _await_active_attempts(worker)

        async with session_factory() as session:
            run = await VisualExtractionRunRepository(session).get_by_id(enqueue.run_id)
            assets, total = await VisualAssetRepository(session).list_for_run(enqueue.run_id)
        assert run is not None
        assert run.status == VisualExtractionRunStatus.COMPLETED.value
        assert run.extractor_name == "pdfplumber-regions"
        assert total >= 1
        for asset in assets:
            assert asset.method == VisualAssetMethod.RENDERED_REGION.value
            assert asset.bbox is not None


class TestFencingAndLease:
    async def test_heartbeat_renewal_is_token_guarded(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        tmp_path: Path,
    ) -> None:
        storage = LocalStorageAdapter(tmp_path / "store")
        document, extraction = await _create_anchor(pg_session, _raster_pdf(), storage, "W5")
        service = VisualExtractionService(pg_session, storage)
        enqueue = await service.enqueue_extraction(document.id, extraction.id)
        assert await _claim(session_factory, enqueue.run_id, "owner") is not None

        worker = _make_worker(session_factory, storage)
        assert await worker._renew_lease(enqueue.run_id, "owner") is True
        assert await worker._renew_lease(enqueue.run_id, "stale") is False

    async def test_stale_worker_cannot_persist_after_recovery(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        tmp_path: Path,
    ) -> None:
        storage = LocalStorageAdapter(tmp_path / "store")
        document, extraction = await _create_anchor(pg_session, _raster_pdf(), storage, "W6")
        service = VisualExtractionService(pg_session, storage)
        enqueue = await service.enqueue_extraction(document.id, extraction.id)
        assert await _claim(session_factory, enqueue.run_id, "stale-token") is not None

        # Simulate a crashed owner: move the lease into the past, then let
        # the recovery pass fence it out and requeue below the budget.
        row = await pg_session.get(VisualExtractionRun, enqueue.run_id)
        assert row is not None
        row.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        await pg_session.commit()

        worker = _make_worker(session_factory, storage)
        await worker._recovery_pass()
        async with session_factory() as session:
            run = await VisualExtractionRunRepository(session).get_by_id(enqueue.run_id)
        assert run is not None
        assert run.status == VisualExtractionRunStatus.PENDING.value
        assert run.processing_token is None
        assert run.error_code == "visual_interrupted"

        # The abandoned attempt still runs with its stale token: Phase C is
        # token-guarded, so nothing is persisted and the run stays requeued.
        await worker._run_attempt(enqueue.run_id, "stale-token")
        async with session_factory() as session:
            total = await VisualAssetRepository(session).count_for_run(enqueue.run_id)
            run = await VisualExtractionRunRepository(session).get_by_id(enqueue.run_id)
        assert total == 0
        assert run is not None
        assert run.status == VisualExtractionRunStatus.PENDING.value

    async def test_expired_lease_fails_terminally_at_budget(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        tmp_path: Path,
    ) -> None:
        storage = LocalStorageAdapter(tmp_path / "store")
        document, extraction = await _create_anchor(pg_session, _raster_pdf(), storage, "W7")
        service = VisualExtractionService(pg_session, storage)
        enqueue = await service.enqueue_extraction(document.id, extraction.id)
        assert await _claim(session_factory, enqueue.run_id, "stale-token") is not None

        row = await pg_session.get(VisualExtractionRun, enqueue.run_id)
        assert row is not None
        row.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        # attempts is already 1; a budget of 1 makes recovery terminal.
        await pg_session.commit()

        worker = _make_worker(session_factory, storage, max_attempts=1)
        await worker._recovery_pass()
        async with session_factory() as session:
            run = await VisualExtractionRunRepository(session).get_by_id(enqueue.run_id)
        assert run is not None
        assert run.status == VisualExtractionRunStatus.FAILED.value
        assert run.error_code == "visual_interrupted"
        assert run.processing_token is None


class TestEngineDispatch:
    async def test_unknown_extractor_identity_fails_run(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        tmp_path: Path,
    ) -> None:
        storage = LocalStorageAdapter(tmp_path / "store")
        document, extraction = await _create_anchor(pg_session, _raster_pdf(), storage, "W8")
        run_input = VisualExtractionRunInput(
            document_id=document.id,
            source_extraction_id=extraction.id,
            extractor_name="ghost-extractor",
            extractor_version="9.9.9",
            input_sha256="a" * 64,
            engine_params_sha256="b" * 64,
            page_count=1,
            engine_params={},
        )
        async with session_factory() as session:
            run = await VisualExtractionRunRepository(session).create(run_input)
            run_id = run.id
            await session.commit()
        assert await _claim(session_factory, run_id, "worker-token") is not None

        worker = _make_worker(session_factory, storage)
        await worker._run_attempt(run_id, "worker-token")
        async with session_factory() as session:
            run = await VisualExtractionRunRepository(session).get_by_id(run_id)
        assert run is not None
        assert run.status == VisualExtractionRunStatus.FAILED.value
        assert run.error_code == "extractor_unavailable"

    def test_retryable_codes_classification(self) -> None:
        assert RETRYABLE_VISUAL_ERROR_CODES == frozenset(
            {"storage_error", "pdf_read_failed", "visual_extraction_unexpected"}
        )


class _FailingStorage:
    """Storage double whose reads fail (transient backend failure)."""

    def save(self, checksum: str, content: BinaryIO, *, extension: str = "pdf") -> str:
        raise NotImplementedError("failing storage never writes")

    def open_read(self, checksum: str, *, extension: str = "pdf") -> BinaryIO:
        raise StorageError("backend unavailable")

    def exists(self, checksum: str, *, extension: str = "pdf") -> bool:
        return True


class TestRetryPolicy:
    async def test_retryable_storage_failure_is_requeued(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        tmp_path: Path,
    ) -> None:
        storage = LocalStorageAdapter(tmp_path / "store")
        document, extraction = await _create_anchor(pg_session, _raster_pdf(), storage, "W9")
        service = VisualExtractionService(pg_session, storage)
        enqueue = await service.enqueue_extraction(document.id, extraction.id)
        assert await _claim(session_factory, enqueue.run_id, "worker-token") is not None

        worker = _make_worker(session_factory, _FailingStorage())
        await worker._run_attempt(enqueue.run_id, "worker-token")
        async with session_factory() as session:
            run = await VisualExtractionRunRepository(session).get_by_id(enqueue.run_id)
        assert run is not None
        # storage_error is retryable: the failure fields are kept as the
        # requeue reason and the run returns to pending below the budget.
        assert run.status == VisualExtractionRunStatus.PENDING.value
        assert run.error_code == "storage_error"
        assert run.attempts == 1

    async def test_non_retryable_failure_stays_failed(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        tmp_path: Path,
    ) -> None:
        storage = LocalStorageAdapter(tmp_path / "store")
        document, extraction = await _create_anchor(pg_session, _raster_pdf(), storage, "W10")
        service = VisualExtractionService(pg_session, storage)
        enqueue = await service.enqueue_extraction(document.id, extraction.id)
        assert await _claim(session_factory, enqueue.run_id, "worker-token") is not None

        # The document points at a checksum with no stored object: the fatal
        # storage_object_missing code is not retryable.
        document.sha256_checksum = "e" * 64
        document.storage_key = f"sha256/ee/{'e' * 64}.pdf"
        await pg_session.commit()

        worker = _make_worker(session_factory, storage)
        await worker._run_attempt(enqueue.run_id, "worker-token")
        async with session_factory() as session:
            run = await VisualExtractionRunRepository(session).get_by_id(enqueue.run_id)
        assert run is not None
        assert run.status == VisualExtractionRunStatus.FAILED.value
        assert run.error_code == "storage_object_missing"


class _GatedExtractor:
    """Signals ``started`` when extraction begins, blocks until ``proceed``."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.proceed = threading.Event()

    def extract(self, content: BinaryIO) -> Any:
        self.started.set()
        if not self.proceed.wait(timeout=10):
            raise InvalidPdfError("gated extractor was never released")
        raise InvalidPdfError("gated extractor released")


class TestShutdown:
    async def test_stop_without_start_is_noop(
        self, session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
    ) -> None:
        worker = _make_worker(session_factory, LocalStorageAdapter(tmp_path / "store"))
        await worker.stop()
        assert worker.running is False

    async def test_double_start_raises(
        self, session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
    ) -> None:
        worker = _make_worker(session_factory, LocalStorageAdapter(tmp_path / "store"))
        await worker.start()
        try:
            with pytest.raises(RuntimeError):
                await worker.start()
        finally:
            await worker.stop()

    async def test_cancelled_attempt_releases_claim(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        tmp_path: Path,
    ) -> None:
        storage = LocalStorageAdapter(tmp_path / "store")
        document, extraction = await _create_anchor(pg_session, _raster_pdf(), storage, "W11")
        service = VisualExtractionService(pg_session, storage)
        enqueue = await service.enqueue_extraction(document.id, extraction.id)
        assert await _claim(session_factory, enqueue.run_id, "worker-token") is not None

        gated = _GatedExtractor()
        worker = _make_worker(session_factory, storage, extractor=gated)
        task = asyncio.create_task(worker._run_attempt(enqueue.run_id, "worker-token"))
        await asyncio.to_thread(gated.started.wait, 10)
        # Shutdown-style cancellation: the claim is released token-guarded so
        # the run resumes instead of lingering on a lease.
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        gated.proceed.set()

        async with session_factory() as session:
            run = await VisualExtractionRunRepository(session).get_by_id(enqueue.run_id)
        assert run is not None
        assert run.status == VisualExtractionRunStatus.PENDING.value
        assert run.processing_token is None
        assert run.error_code == "visual_interrupted"
