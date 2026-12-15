"""Tests for the observable processing pipeline stages (Task 07.2).

Covers the automatic extraction → structuring transition, stage persistence
and recovery semantics on the shared PostgreSQL test database:

- staged success: extraction result + structuring artifact are persisted and
  the document ends ``completed``/``completed``;
- the ``structuring`` stage is observable in the database *during* the run
  (read through a second connection while a gated structurer blocks);
- extraction failure leaves no artifacts and marks stage ``failed``;
- structuring failure records ``structuring_failed`` while the successful
  extraction artifact survives;
- repository stage semantics: claim enters ``extracting``, lease recovery
  requeues to ``queued``;
- legacy single-phase behavior (no structurer) is unchanged.
"""

import asyncio
import io
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import BinaryIO

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from researchos.documents.extraction import ExtractedDocumentDTO, ExtractedPageDTO, InvalidPdfError
from researchos.documents.models import (
    Document,
    DocumentProcessingStage,
    DocumentStatus,
    ExtractionResult,
    StructuredExtraction,
)
from researchos.documents.processing import (
    DocumentProcessingService,
    ExtractionFailedError,
    ProcessingErrorCode,
)
from researchos.documents.repository import DocumentRepository
from researchos.documents.service import DocumentService
from researchos.documents.storage import LocalStorageAdapter
from researchos.documents.structuring import (
    SourcePageDTO,
    StructuredDocumentDTO,
)
from researchos.papers.models import Paper

PDF_CONTENT = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"


def _sample_dto() -> ExtractedDocumentDTO:
    return ExtractedDocumentDTO(
        parser_name="stub-parser",
        parser_version="9.9.9",
        page_count=1,
        extracted_metadata={"title": "Synthetic"},
        pages=[ExtractedPageDTO(page_number=1, text="1 Introduction\nWe study things.")],
        warnings=[],
    )


class StubExtractor:
    """Minimal extractor stub returning a fixed DTO or raising."""

    def __init__(
        self, dto: ExtractedDocumentDTO | None = None, exc: Exception | None = None
    ) -> None:
        self._dto = dto
        self._exc = exc

    def extract(self, content: BinaryIO) -> ExtractedDocumentDTO:
        if self._exc is not None:
            raise self._exc
        if self._dto is None:
            raise AssertionError("stub extractor misconfigured")
        return self._dto


def _empty_artifact(page_count: int) -> StructuredDocumentDTO:
    return StructuredDocumentDTO(
        structurer_name="stub-segmenter",
        structurer_version="0.0.1",
        page_count=page_count,
        sections=(),
        warnings=(),
    )


class StubStructurer:
    """Structurer stub returning an empty artifact and recording its input."""

    def __init__(self, exc: Exception | None = None) -> None:
        self._exc = exc
        self.captured_pages: list[SourcePageDTO] = []

    def structure(self, pages: list[SourcePageDTO]) -> StructuredDocumentDTO:
        if self._exc is not None:
            raise self._exc
        self.captured_pages = list(pages)
        return _empty_artifact(len(pages))


class GatedStructurer:
    """Structurer that blocks until released, letting a test read the DB."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.proceed = threading.Event()

    def structure(self, pages: list[SourcePageDTO]) -> StructuredDocumentDTO:
        self.started.set()
        if not self.proceed.wait(timeout=10):
            raise AssertionError("gated structurer was never released")
        return _empty_artifact(len(pages))


async def _create_paper(session: AsyncSession, external_id: str = "W-STAGE") -> Paper:
    paper = Paper(source="openalex", external_id=external_id, title=f"Paper {external_id}")
    session.add(paper)
    await session.commit()
    return paper


async def _create_document(
    session: AsyncSession,
    storage: LocalStorageAdapter,
    paper_id: int,
) -> Document:
    """Upload a synthetic PDF and move it to ``processing`` (worker-style)."""
    document = await DocumentService(session, storage).upload(
        paper_id=paper_id,
        original_filename="paper.pdf",
        mime_type="application/pdf",
        content=io.BytesIO(PDF_CONTENT),
    )
    await DocumentRepository(session).update_status(document.id, DocumentStatus.PROCESSING)
    await session.commit()
    return document


class TestStagedProcessing:
    async def test_success_persists_artifact_and_completed_stage(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        paper = await _create_paper(pg_session)
        storage = LocalStorageAdapter(tmp_path / "documents")
        document = await _create_document(pg_session, storage, paper.id)
        structurer = StubStructurer()
        service = DocumentProcessingService(
            pg_session, storage, StubExtractor(dto=_sample_dto()), structurer=structurer
        )

        result = await service.process_document(document.id)

        # Structuring saw exactly the extracted pages.
        assert structurer.captured_pages == [
            SourcePageDTO(page_number=1, text="1 Introduction\nWe study things.")
        ]
        # One extraction and one structuring artifact exist.
        assert await pg_session.get(ExtractionResult, result.id) is not None
        artifacts = list((await pg_session.scalars(select(StructuredExtraction))).all())
        assert len(artifacts) == 1
        assert artifacts[0].source_extraction_id == result.id
        assert artifacts[0].structurer_name == "stub-segmenter"
        # Terminal document state.
        await pg_session.refresh(document)
        assert document.status == DocumentStatus.COMPLETED
        assert document.processing_stage == DocumentProcessingStage.COMPLETED
        assert document.processing_token is None

    async def test_structuring_stage_visible_during_run(
        self, pg_session: AsyncSession, tmp_path: Path, migrated_test_database: str
    ) -> None:
        paper = await _create_paper(pg_session)
        storage = LocalStorageAdapter(tmp_path / "documents")
        document = await _create_document(pg_session, storage, paper.id)
        gated = GatedStructurer()
        service = DocumentProcessingService(
            pg_session, storage, StubExtractor(dto=_sample_dto()), structurer=gated
        )

        engine = create_async_engine(migrated_test_database)
        try:
            task = asyncio.create_task(service.process_document(document.id))
            # Wait until the structuring stage runs in its worker thread.
            await asyncio.to_thread(gated.started.wait, 10)
            async with async_sessionmaker(engine, expire_on_commit=False)() as observer:
                seen = await observer.get(Document, document.id)
                assert seen is not None
                # The extraction was already committed together with the
                # stage transition to ``structuring``.
                assert seen.status == DocumentStatus.PROCESSING
                assert seen.processing_stage == DocumentProcessingStage.STRUCTURING
                assert seen.stage_started_at is not None
            gated.proceed.set()
            await task
        finally:
            await engine.dispose()

    async def test_extraction_failure_marks_stage_failed(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        paper = await _create_paper(pg_session)
        storage = LocalStorageAdapter(tmp_path / "documents")
        document = await _create_document(pg_session, storage, paper.id)
        service = DocumentProcessingService(
            pg_session,
            storage,
            StubExtractor(exc=InvalidPdfError("bad")),
            structurer=StubStructurer(),
        )

        with pytest.raises(ExtractionFailedError) as exc_info:
            await service.process_document(document.id)
        assert exc_info.value.error_code == ProcessingErrorCode.PDF_INVALID

        await pg_session.refresh(document)
        assert document.status == DocumentStatus.FAILED
        assert document.processing_stage == DocumentProcessingStage.FAILED

    async def test_structuring_failure_keeps_extraction_artifact(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        paper = await _create_paper(pg_session)
        storage = LocalStorageAdapter(tmp_path / "documents")
        document = await _create_document(pg_session, storage, paper.id)
        service = DocumentProcessingService(
            pg_session,
            storage,
            StubExtractor(dto=_sample_dto()),
            structurer=StubStructurer(exc=RuntimeError("segmenter exploded")),
        )

        with pytest.raises(ExtractionFailedError) as exc_info:
            await service.process_document(document.id)
        assert exc_info.value.error_code == ProcessingErrorCode.STRUCTURING_FAILED

        # The successful extraction artifact survives the structuring failure.
        count = await pg_session.scalar(select(func.count()).select_from(ExtractionResult))
        assert count == 1
        await pg_session.refresh(document)
        assert document.status == DocumentStatus.FAILED
        assert document.processing_stage == DocumentProcessingStage.FAILED
        assert document.error_code == ProcessingErrorCode.STRUCTURING_FAILED

    async def test_legacy_single_phase_flow_unchanged(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        """Without a structurer the classic extraction-only flow still works."""
        paper = await _create_paper(pg_session)
        storage = LocalStorageAdapter(tmp_path / "documents")
        document = await _create_document(pg_session, storage, paper.id)
        service = DocumentProcessingService(pg_session, storage, StubExtractor(dto=_sample_dto()))

        result = await service.process_document(document.id)
        assert result.id is not None
        await pg_session.refresh(document)
        assert document.status == DocumentStatus.COMPLETED
        assert document.processing_stage == DocumentProcessingStage.COMPLETED


class TestStageRepositorySemantics:
    async def test_claim_enters_extracting_with_timestamp(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        paper = await _create_paper(pg_session)
        storage = LocalStorageAdapter(tmp_path / "documents")
        document = await _create_document(pg_session, storage, paper.id)
        # Move back to pending, then claim like the worker does.
        await DocumentRepository(pg_session).update_status(document.id, DocumentStatus.PENDING)
        await pg_session.commit()

        now = datetime.now(timezone.utc)
        claimed = await DocumentRepository(pg_session).claim_pending(
            document.id,
            "tok-stage",
            now,
            stage_started_at=now,
        )
        await pg_session.commit()
        assert claimed is not None
        assert claimed.processing_stage == DocumentProcessingStage.EXTRACTING
        assert claimed.stage_started_at is not None
        assert claimed.attempts == 1

    async def test_lease_recovery_requeues_to_queued(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        paper = await _create_paper(pg_session)
        storage = LocalStorageAdapter(tmp_path / "documents")
        document = await _create_document(pg_session, storage, paper.id)
        now = datetime.now(timezone.utc)
        # claim_pending only claims ``pending`` rows; move the document back.
        await DocumentRepository(pg_session).update_status(document.id, DocumentStatus.PENDING)
        await pg_session.commit()
        await DocumentRepository(pg_session).claim_pending(
            document.id,
            "tok-stage",
            now - timedelta(seconds=30),
            stage_started_at=now - timedelta(seconds=30),
        )
        await pg_session.commit()

        recovered = await DocumentRepository(pg_session).recover_expired_leases(
            now,
            max_attempts=3,
            terminal_error_code=str(ProcessingErrorCode.PROCESSING_INTERRUPTED),
            terminal_error_message="abandoned",
        )
        await pg_session.commit()
        assert len(recovered) == 1
        assert recovered[0].status == DocumentStatus.PENDING
        assert recovered[0].processing_stage == DocumentProcessingStage.QUEUED
