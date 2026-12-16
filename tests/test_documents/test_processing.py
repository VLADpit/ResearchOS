"""Tests for DocumentProcessingService.

Unit tests use a MagicMock session (repository SQL is covered by PostgreSQL
integration tests), real or fake storage adapters rooted in tmp_path, and
stub extractors implementing the PdfExtractor protocol. Integration tests use
the shared TEST_DATABASE_URL infrastructure (skipped when unset). Synthetic
PDF bytes are used; no external services are involved.
"""

import asyncio
import hashlib
import io
import threading
import time
from pathlib import Path
from typing import BinaryIO
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from researchos.documents.extraction import (
    EncryptedPdfError,
    ExtractedDocumentDTO,
    ExtractedPageDTO,
    ExtractionWarningDTO,
    InvalidPdfError,
    PdfExtractionError,
    PdfReadError,
)
from researchos.documents.models import Document, DocumentStatus, ExtractionResult
from researchos.documents.processing import (
    DocumentNotFoundError,
    DocumentProcessingService,
    DocumentStateConflictError,
    ExtractionFailedError,
    InvalidDocumentStatusError,
    ProcessingErrorCode,
)
from researchos.documents.repository import DocumentRepository
from researchos.documents.service import DocumentService
from researchos.documents.storage import LocalStorageAdapter
from researchos.documents.storage.base import (
    ChecksumMismatchError,
    ObjectNotFoundError,
)
from researchos.papers.models import Paper

PDF_CONTENT = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"
CHECKSUM = hashlib.sha256(PDF_CONTENT).hexdigest()


def _sample_dto() -> ExtractedDocumentDTO:
    """A distinctive extraction result used as stub extractor output."""
    return ExtractedDocumentDTO(
        parser_name="stub-parser",
        parser_version="9.9.9",
        page_count=2,
        extracted_metadata={"title": "Synthetic", "author": None},
        pages=[
            ExtractedPageDTO(page_number=1, text="alpha"),
            ExtractedPageDTO(page_number=2, text=""),
        ],
        warnings=[ExtractionWarningDTO(code="page_empty", message="Page is empty", page_number=2)],
    )


class StubExtractor:
    """Minimal PdfExtractor implementation returning a fixed DTO or raising."""

    def __init__(
        self,
        dto: ExtractedDocumentDTO | None = None,
        exc: Exception | None = None,
        delay: float = 0.0,
    ) -> None:
        self._dto = dto
        self._exc = exc
        self._delay = delay
        self.calls = 0
        self.captured: list[BinaryIO] = []
        self.captured_bytes: list[bytes] = []

    def extract(self, content: BinaryIO) -> ExtractedDocumentDTO:
        self.calls += 1
        self.captured.append(content)
        # Snapshot the bytes before the stream is closed by the caller and
        # rewind so the stream position stays intact for the service.
        data = content.read()
        content.seek(0)
        self.captured_bytes.append(data)
        if self._delay:
            time.sleep(self._delay)
        if self._exc is not None:
            raise self._exc
        if self._dto is None:
            raise AssertionError("stub extractor misconfigured")
        return self._dto


class GatedExtractor:
    """Extractor for deterministic concurrency tests.

    Signals ``started`` once extraction begins (proving ownership was
    claimed) and blocks until ``proceed`` is set by the test, so overlapping
    attempts are orchestrated by events instead of timing delays.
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
        # Return the same shape regardless of the (unused) content bytes.
        return _sample_dto()


class FakeStorage:
    """Storage double returning fixed content or raising a configured error."""

    def __init__(self, content: bytes = PDF_CONTENT, open_error: Exception | None = None) -> None:
        self._content = content
        self._open_error = open_error
        self.opened: list[BinaryIO] = []

    def save(self, checksum: str, content: BinaryIO, *, extension: str = "pdf") -> str:
        raise NotImplementedError("processing never writes to storage")

    def open_read(self, checksum: str, *, extension: str = "pdf") -> BinaryIO:
        if self._open_error is not None:
            raise self._open_error
        stream = io.BytesIO(self._content)
        self.opened.append(stream)
        return stream

    def exists(self, checksum: str, *, extension: str = "pdf") -> bool:
        return True


class TrackingStorage(LocalStorageAdapter):
    """Real local storage that records every stream and checksum it serves."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.opened: list[BinaryIO] = []
        self.requested_checksums: list[str] = []

    def open_read(self, checksum: str, *, extension: str = "pdf") -> BinaryIO:
        stream = super().open_read(checksum, extension=extension)
        self.opened.append(stream)
        self.requested_checksums.append(checksum)
        return stream


def _make_document(
    status: DocumentStatus | str = DocumentStatus.PROCESSING, checksum: str = CHECKSUM
) -> Document:
    return Document(
        id=1,
        paper_id=1,
        original_filename="paper.pdf",
        mime_type="application/pdf",
        file_size_bytes=len(PDF_CONTENT),
        sha256_checksum=checksum,
        storage_key=f"sha256/{checksum[:2]}/{checksum}.pdf",
        status=status if isinstance(status, str) else status.value,
    )


def _fake_session(
    document: Document | None,
    *,
    claim_result: Document | None = ...,
    final_result: Document | None = ...,
) -> MagicMock:
    """Minimal session double exercising the processing service DB surface.

    The service issues exactly two UPDATE executions per run: the Phase A
    ownership claim and the terminal transition (complete or fail).
    ``claim_result``/``final_result`` control what each returns: the loaded
    document by default, ``None`` for the conflict case, or ``...`` to echo
    the document.
    """
    effective_claim = document if claim_result is ... else claim_result
    effective_final = document if final_result is ... else final_result

    class _Transaction:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *exc_info: object) -> bool:
            return False

    claim_exec_result = MagicMock()
    claim_exec_result.scalar_one_or_none.return_value = effective_claim
    final_exec_result = MagicMock()
    final_exec_result.scalar_one_or_none.return_value = effective_final

    session = MagicMock()
    session.get = AsyncMock(return_value=document)
    session.execute = AsyncMock(side_effect=[claim_exec_result, final_exec_result])
    session.begin.return_value = _Transaction()
    session.add = MagicMock()
    session.flush = AsyncMock()
    return session


class TestProcessingGuards:
    async def test_missing_document_raises_not_found(self) -> None:
        service = DocumentProcessingService(_fake_session(None), FakeStorage(), StubExtractor())
        with pytest.raises(DocumentNotFoundError, match="does not exist"):
            await service.process_document(42)

    @pytest.mark.parametrize("status", ["uploaded", "pending", "failed"])
    async def test_invalid_status_rejected_without_side_effects(self, status: str) -> None:
        session = _fake_session(_make_document(status))
        extractor = StubExtractor(dto=_sample_dto())
        storage = FakeStorage()
        service = DocumentProcessingService(session, storage, extractor)

        with pytest.raises(InvalidDocumentStatusError, match=status):
            await service.process_document(1)

        # No extraction and no storage access happened for an invalid state.
        assert extractor.calls == 0
        assert storage.opened == []
        session.add.assert_not_called()


class TestProcessingFailureMapping:
    @pytest.mark.parametrize(
        ("error", "expected_code", "via_storage"),
        [
            (ChecksumMismatchError("corrupt"), ProcessingErrorCode.STORAGE_CHECKSUM_MISMATCH, True),
            (ObjectNotFoundError("gone"), ProcessingErrorCode.STORAGE_OBJECT_MISSING, True),
            (InvalidPdfError("bad"), ProcessingErrorCode.PDF_INVALID, False),
            (EncryptedPdfError("locked"), ProcessingErrorCode.PDF_ENCRYPTED, False),
            (PdfReadError("broken"), ProcessingErrorCode.PDF_READ_FAILED, False),
            (PdfExtractionError("generic"), ProcessingErrorCode.PDF_EXTRACTION_FAILED, False),
        ],
    )
    async def test_errors_map_to_stable_codes(
        self, error: Exception, expected_code: ProcessingErrorCode, via_storage: bool
    ) -> None:
        storage = FakeStorage(open_error=error) if via_storage else FakeStorage()
        extractor = StubExtractor(exc=error)
        service = DocumentProcessingService(_fake_session(_make_document()), storage, extractor)

        with pytest.raises(ExtractionFailedError) as exc_info:
            await service.process_document(1)

        assert exc_info.value.error_code == expected_code
        # Storage-open errors never reach the extractor; extractor errors
        # still receive the storage stream.
        assert extractor.calls == (0 if via_storage else 1)

    async def test_unexpected_extractor_error_uses_safe_message(self) -> None:
        secret = r"C:\internal\path\traceback-detail"
        service = DocumentProcessingService(
            _fake_session(_make_document()),
            FakeStorage(),
            StubExtractor(exc=RuntimeError(secret)),
        )
        with pytest.raises(ExtractionFailedError) as exc_info:
            await service.process_document(1)
        assert exc_info.value.error_code == ProcessingErrorCode.EXTRACTION_UNEXPECTED
        assert secret not in str(exc_info.value)
        # The original exception is preserved via the cause chain.
        assert isinstance(exc_info.value.__cause__, RuntimeError)

    async def test_failure_recording_failure_still_raises_processing_error(self) -> None:
        session = _fake_session(_make_document())
        begin_calls = 0

        class DegradedTransaction:
            """Succeeds on Phase A, fails on the failure-recording transaction."""

            async def __aenter__(self) -> None:
                nonlocal begin_calls
                begin_calls += 1
                if begin_calls == 2:
                    raise RuntimeError("database unavailable")

            async def __aexit__(self, *exc_info: object) -> bool:
                return False

        session.begin.return_value = DegradedTransaction()
        service = DocumentProcessingService(
            session, FakeStorage(), StubExtractor(exc=InvalidPdfError("bad"))
        )
        with pytest.raises(ExtractionFailedError) as exc_info:
            await service.process_document(1)
        assert exc_info.value.error_code == ProcessingErrorCode.PDF_INVALID
        # The database failure is attached as implicit context, not swallowed.
        assert isinstance(exc_info.value.__context__, RuntimeError)


class TestProcessingSuccess:
    async def test_successful_run_returns_persisted_result(self) -> None:
        session = _fake_session(_make_document())
        service = DocumentProcessingService(
            session, FakeStorage(content=PDF_CONTENT), StubExtractor(dto=_sample_dto())
        )
        result = await service.process_document(1)

        assert isinstance(result, ExtractionResult)
        assert result.document_id == 1
        assert result.parser_name == "stub-parser"
        assert result.parser_version == "9.9.9"
        assert result.page_count == 2
        assert result.pages == [
            {"page_number": 1, "text": "alpha"},
            {"page_number": 2, "text": ""},
        ]
        assert result.warnings == [
            {"code": "page_empty", "message": "Page is empty", "page_number": 2}
        ]
        assert result.extracted_metadata == {"title": "Synthetic", "author": None}
        assert result.run_at is not None and result.run_at.tzinfo is not None
        session.add.assert_called_once()

    async def test_completed_document_is_reprocessable(self) -> None:
        service = DocumentProcessingService(
            _fake_session(_make_document(DocumentStatus.COMPLETED)),
            FakeStorage(content=PDF_CONTENT),
            StubExtractor(dto=_sample_dto()),
        )
        result = await service.process_document(1)
        assert result.parser_name == "stub-parser"

    async def test_claim_conflict_rejected_before_extraction(self) -> None:
        # The ownership claim matches zero rows: another attempt owns the doc.
        session = _fake_session(_make_document(), claim_result=None)
        extractor = StubExtractor(dto=_sample_dto())
        service = DocumentProcessingService(session, FakeStorage(content=PDF_CONTENT), extractor)
        with pytest.raises(DocumentStateConflictError, match="already owned"):
            await service.process_document(1)
        # Rejected at claim time: extraction never starts.
        assert extractor.calls == 0
        session.add.assert_not_called()

    async def test_stale_ownership_conflicts_at_final_persistence(self) -> None:
        # The claim succeeds but the token guard fails at Phase C: ownership
        # was stolen or replaced during extraction.
        session = _fake_session(_make_document(), final_result=None)
        service = DocumentProcessingService(
            session, FakeStorage(content=PDF_CONTENT), StubExtractor(dto=_sample_dto())
        )
        with pytest.raises(DocumentStateConflictError, match="ownership was lost"):
            await service.process_document(1)

    async def test_storage_is_requested_with_document_checksum(self, tmp_path: Path) -> None:
        storage = TrackingStorage(tmp_path / "documents")
        storage.save(CHECKSUM, io.BytesIO(PDF_CONTENT))
        service = DocumentProcessingService(
            _fake_session(_make_document()), storage, StubExtractor(dto=_sample_dto())
        )
        await service.process_document(1)
        assert storage.requested_checksums == [CHECKSUM]

    async def test_extractor_receives_the_stored_object_stream(self) -> None:
        extractor = StubExtractor(dto=_sample_dto())
        service = DocumentProcessingService(
            _fake_session(_make_document()), FakeStorage(content=PDF_CONTENT), extractor
        )
        await service.process_document(1)
        assert extractor.calls == 1
        # The PDF is read exactly once and the extractor saw its full bytes.
        assert extractor.captured_bytes == [PDF_CONTENT]

    async def test_streams_are_closed_on_success(self, tmp_path: Path) -> None:
        storage = TrackingStorage(tmp_path / "documents")
        storage.save(CHECKSUM, io.BytesIO(PDF_CONTENT))
        service = DocumentProcessingService(
            _fake_session(_make_document()), storage, StubExtractor(dto=_sample_dto())
        )
        await service.process_document(1)
        assert storage.opened and all(stream.closed for stream in storage.opened)

    async def test_streams_are_closed_on_failure(self, tmp_path: Path) -> None:
        storage = TrackingStorage(tmp_path / "documents")
        storage.save(CHECKSUM, io.BytesIO(PDF_CONTENT))
        service = DocumentProcessingService(
            _fake_session(_make_document()),
            storage,
            StubExtractor(exc=EncryptedPdfError("locked")),
        )
        with pytest.raises(ExtractionFailedError):
            await service.process_document(1)
        assert storage.opened and all(stream.closed for stream in storage.opened)

    async def test_real_extractor_on_corrupt_bytes_fails(self, tmp_path: Path) -> None:
        from researchos.documents.extraction import PypdfExtractor

        corrupt = b"not a pdf at all" * 10
        corrupt_checksum = hashlib.sha256(corrupt).hexdigest()
        storage = LocalStorageAdapter(tmp_path / "documents")
        storage.save(corrupt_checksum, io.BytesIO(corrupt))
        service = DocumentProcessingService(
            _fake_session(_make_document(checksum=corrupt_checksum)), storage, PypdfExtractor()
        )
        with pytest.raises(ExtractionFailedError) as exc_info:
            await service.process_document(1)
        assert exc_info.value.error_code == ProcessingErrorCode.PDF_READ_FAILED


class TestProcessingNonBlocking:
    async def test_slow_extraction_does_not_block_event_loop(self) -> None:
        service = DocumentProcessingService(
            _fake_session(_make_document()),
            FakeStorage(content=PDF_CONTENT),
            StubExtractor(dto=_sample_dto(), delay=0.4),
        )
        ticks = 0
        running = True

        async def heartbeat() -> None:
            nonlocal ticks
            while running:
                ticks += 1
                await asyncio.sleep(0.01)

        heartbeat_task = asyncio.create_task(heartbeat())
        await asyncio.sleep(0.05)
        ticks_at_start = ticks
        await service.process_document(1)
        running = False
        await heartbeat_task

        # The loop must keep ticking during the ~0.4 s blocking extraction:
        # if it ran on the loop, the counter would not advance.
        assert ticks - ticks_at_start >= 10


class TestExternalOwnership:
    """Externally claimed attempts (worker mode): verify, never re-claim."""

    @staticmethod
    def _claimed_document(token: str = "a" * 64) -> Document:
        document = _make_document(DocumentStatus.PROCESSING)
        document.processing_token = token
        return document

    @staticmethod
    def _external_session(
        document: Document | None, *, final_result: Document | None = ...
    ) -> MagicMock:
        """Session double for the external-token path.

        Phase A is a plain read (``session.get``); the only ``execute`` is
        the terminal token-guarded transition, proving no second claim runs.
        """
        effective_final = document if final_result is ... else final_result

        class _Transaction:
            async def __aenter__(self) -> None:
                return None

            async def __aexit__(self, *exc_info: object) -> bool:
                return False

        final_exec_result = MagicMock()
        final_exec_result.scalar_one_or_none.return_value = effective_final

        session = MagicMock()
        session.get = AsyncMock(return_value=document)
        session.execute = AsyncMock(side_effect=[final_exec_result])
        session.begin.return_value = _Transaction()
        session.add = MagicMock()
        session.flush = AsyncMock()
        return session

    async def test_external_token_success_runs_without_second_claim(self) -> None:
        session = self._external_session(self._claimed_document("tok"))
        service = DocumentProcessingService(
            session, FakeStorage(content=PDF_CONTENT), StubExtractor(dto=_sample_dto())
        )
        result = await service.process_document(1, processing_token="tok")
        assert result.parser_name == "stub-parser"
        # Exactly one UPDATE (the terminal transition): no claim was issued.
        assert session.execute.await_count == 1

    async def test_external_token_mismatch_rejected_before_extraction(self) -> None:
        session = self._external_session(self._claimed_document("persisted"))
        extractor = StubExtractor(dto=_sample_dto())
        service = DocumentProcessingService(session, FakeStorage(content=PDF_CONTENT), extractor)
        with pytest.raises(DocumentStateConflictError, match="does not match"):
            await service.process_document(1, processing_token="stale")
        assert extractor.calls == 0
        session.add.assert_not_called()

    async def test_external_token_wrong_status_rejected(self) -> None:
        document = _make_document(DocumentStatus.COMPLETED)
        document.processing_token = "tok"
        session = self._external_session(document)
        service = DocumentProcessingService(
            session, FakeStorage(content=PDF_CONTENT), StubExtractor(dto=_sample_dto())
        )
        with pytest.raises(DocumentStateConflictError, match="not owned"):
            await service.process_document(1, processing_token="tok")

    async def test_missing_document_with_external_token_raises_not_found(self) -> None:
        session = self._external_session(None)
        service = DocumentProcessingService(session, FakeStorage(), StubExtractor())
        with pytest.raises(DocumentNotFoundError, match="does not exist"):
            await service.process_document(42, processing_token="tok")

    async def test_stale_failure_is_reported_as_ownership_conflict(self) -> None:
        # Ownership was recovered/replaced during extraction: the token-guarded
        # failure write matches zero rows, so a conflict is raised instead of
        # a persisted failure the stale worker no longer owns.
        session = self._external_session(self._claimed_document("tok"), final_result=None)
        service = DocumentProcessingService(
            session, FakeStorage(content=PDF_CONTENT), StubExtractor(exc=InvalidPdfError("bad"))
        )
        with pytest.raises(DocumentStateConflictError, match="ownership was lost"):
            await service.process_document(1, processing_token="tok")


async def _create_paper(session: AsyncSession, external_id: str = "W1") -> Paper:
    """Insert and commit a minimal paper row to serve as an FK target."""
    paper = Paper(source="openalex", external_id=external_id, title=f"Paper {external_id}")
    session.add(paper)
    await session.commit()
    return paper


async def _create_uploaded_document(
    session: AsyncSession,
    storage: LocalStorageAdapter,
    paper_id: int,
    status: DocumentStatus = DocumentStatus.PROCESSING,
) -> Document:
    """Upload a synthetic PDF and move it to the given status (as a worker claim)."""
    document = await DocumentService(session, storage).upload(
        paper_id=paper_id,
        original_filename="paper.pdf",
        mime_type="application/pdf",
        content=io.BytesIO(PDF_CONTENT),
    )
    await DocumentRepository(session).update_status(document.id, status)
    await session.commit()
    return document


class TestProcessingIntegration:
    async def test_success_creates_result_and_completes_document(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        paper = await _create_paper(pg_session)
        storage = LocalStorageAdapter(tmp_path / "documents")
        document = await _create_uploaded_document(pg_session, storage, paper.id)
        service = DocumentProcessingService(pg_session, storage, StubExtractor(dto=_sample_dto()))

        result = await service.process_document(document.id)

        assert isinstance(result, ExtractionResult)
        assert result.id is not None
        assert result.document_id == document.id
        await pg_session.refresh(document)
        assert document.status == DocumentStatus.COMPLETED
        assert document.error_code is None
        assert document.error_message is None
        assert result.run_at is not None and result.run_at.tzinfo is not None

    async def test_all_dto_fields_are_persisted(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        paper = await _create_paper(pg_session)
        storage = LocalStorageAdapter(tmp_path / "documents")
        document = await _create_uploaded_document(pg_session, storage, paper.id)
        service = DocumentProcessingService(pg_session, storage, StubExtractor(dto=_sample_dto()))

        result = await service.process_document(document.id)

        assert result.parser_name == "stub-parser"
        assert result.parser_version == "9.9.9"
        assert result.page_count == 2
        assert result.extracted_metadata == {"title": "Synthetic", "author": None}
        assert result.pages == [
            {"page_number": 1, "text": "alpha"},
            {"page_number": 2, "text": ""},
        ]
        assert result.warnings == [
            {"code": "page_empty", "message": "Page is empty", "page_number": 2}
        ]

    async def test_two_successful_runs_create_two_results(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        paper = await _create_paper(pg_session)
        storage = LocalStorageAdapter(tmp_path / "documents")
        document = await _create_uploaded_document(pg_session, storage, paper.id)
        service = DocumentProcessingService(pg_session, storage, StubExtractor(dto=_sample_dto()))

        first = await service.process_document(document.id)
        # The document is now completed; explicit reprocessing is allowed and
        # must append a new artifact instead of overwriting the first one.
        second = await service.process_document(document.id)

        assert first.id != second.id
        count = await pg_session.scalar(select(func.count()).select_from(ExtractionResult))
        assert count == 2
        await pg_session.refresh(document)
        assert document.status == DocumentStatus.COMPLETED

    async def test_failure_marks_failed_without_result(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        paper = await _create_paper(pg_session)
        storage = LocalStorageAdapter(tmp_path / "documents")
        document = await _create_uploaded_document(pg_session, storage, paper.id)
        service = DocumentProcessingService(
            pg_session, storage, StubExtractor(exc=InvalidPdfError("bad"))
        )

        with pytest.raises(ExtractionFailedError) as exc_info:
            await service.process_document(document.id)
        assert exc_info.value.error_code == ProcessingErrorCode.PDF_INVALID

        await pg_session.refresh(document)
        assert document.status == DocumentStatus.FAILED
        assert document.error_code == ProcessingErrorCode.PDF_INVALID
        assert document.error_message == "Document content is not a valid PDF."
        count = await pg_session.scalar(select(func.count()).select_from(ExtractionResult))
        assert count == 0

    async def test_previous_result_survives_later_failure(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        paper = await _create_paper(pg_session)
        storage = LocalStorageAdapter(tmp_path / "documents")
        document = await _create_uploaded_document(pg_session, storage, paper.id)

        # First run succeeds; then a worker-style claim precedes a failing run.
        await DocumentProcessingService(
            pg_session, storage, StubExtractor(dto=_sample_dto())
        ).process_document(document.id)
        await DocumentRepository(pg_session).update_status(document.id, DocumentStatus.PROCESSING)
        await pg_session.commit()

        with pytest.raises(ExtractionFailedError):
            await DocumentProcessingService(
                pg_session, storage, StubExtractor(exc=EncryptedPdfError("locked"))
            ).process_document(document.id)

        count = await pg_session.scalar(select(func.count()).select_from(ExtractionResult))
        assert count == 1
        await pg_session.refresh(document)
        assert document.status == DocumentStatus.FAILED
        assert document.error_code == ProcessingErrorCode.PDF_ENCRYPTED

    async def test_persistence_failure_rolls_back_result_and_status(
        self,
        pg_session: AsyncSession,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        paper = await _create_paper(pg_session)
        storage = LocalStorageAdapter(tmp_path / "documents")
        document = await _create_uploaded_document(pg_session, storage, paper.id)
        service = DocumentProcessingService(pg_session, storage, StubExtractor(dto=_sample_dto()))

        async def _failing_update(self: DocumentRepository, *args: object, **kwargs: object):
            raise IntegrityError("UPDATE documents", {}, RuntimeError("simulated failure"))

        # The terminal status update fails after the ExtractionResult was
        # flushed: the whole transaction must roll back atomically.
        monkeypatch.setattr(DocumentRepository, "complete_processing", _failing_update)
        with pytest.raises(IntegrityError):
            await service.process_document(document.id)

        count = await pg_session.scalar(select(func.count()).select_from(ExtractionResult))
        assert count == 0
        await pg_session.refresh(document)
        assert document.status == DocumentStatus.PROCESSING

    async def test_invalid_status_does_not_start_extraction(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        paper = await _create_paper(pg_session)
        storage = TrackingStorage(tmp_path / "documents")
        document = await _create_uploaded_document(
            pg_session, storage, paper.id, status=DocumentStatus.PENDING
        )
        extractor = StubExtractor(dto=_sample_dto())
        service = DocumentProcessingService(pg_session, storage, extractor)

        with pytest.raises(InvalidDocumentStatusError):
            await service.process_document(document.id)

        assert extractor.calls == 0
        assert storage.opened == []
        count = await pg_session.scalar(select(func.count()).select_from(ExtractionResult))
        assert count == 0
        await pg_session.refresh(document)
        assert document.status == DocumentStatus.PENDING

    async def test_concurrent_runs_do_not_create_inconsistent_state(
        self,
        pg_session: AsyncSession,
        tmp_path: Path,
        migrated_test_database: str,
    ) -> None:
        paper = await _create_paper(pg_session)
        storage = LocalStorageAdapter(tmp_path / "documents")
        document = await _create_uploaded_document(pg_session, storage, paper.id)

        engine_a = create_async_engine(migrated_test_database, poolclass=NullPool)
        engine_b = create_async_engine(migrated_test_database, poolclass=NullPool)
        try:
            session_a = async_sessionmaker(engine_a, expire_on_commit=False, class_=AsyncSession)()
            session_b = async_sessionmaker(engine_b, expire_on_commit=False, class_=AsyncSession)()
            gated = GatedExtractor()
            task_a = asyncio.create_task(
                DocumentProcessingService(session_a, storage, gated).process_document(document.id)
            )
            # Deterministic handover: attempt A owns the document (its claim
            # committed) before attempt B even starts.
            assert await asyncio.to_thread(gated.started.wait, 10.0)

            with pytest.raises(DocumentStateConflictError, match="already owned"):
                await DocumentProcessingService(
                    session_b, storage, StubExtractor(dto=_sample_dto())
                ).process_document(document.id)
            gated.proceed.set()
            winner = await task_a
        finally:
            await engine_a.dispose()
            await engine_b.dispose()

        assert isinstance(winner, ExtractionResult)
        count = await pg_session.scalar(select(func.count()).select_from(ExtractionResult))
        assert count == 1
        await pg_session.refresh(document)
        assert document.status == DocumentStatus.COMPLETED
        assert document.processing_token is None


class TestProcessingOwnership:
    async def test_concurrent_reprocessing_of_completed_document_conflicts(
        self,
        pg_session: AsyncSession,
        tmp_path: Path,
        migrated_test_database: str,
    ) -> None:
        # The documented flaw: both attempts saw ``completed`` and a
        # status-only guard let both commit. The token claim must reject B.
        paper = await _create_paper(pg_session)
        storage = LocalStorageAdapter(tmp_path / "documents")
        document = await _create_uploaded_document(pg_session, storage, paper.id)
        await DocumentProcessingService(
            pg_session, storage, StubExtractor(dto=_sample_dto())
        ).process_document(document.id)
        await pg_session.refresh(document)
        assert document.status == DocumentStatus.COMPLETED

        engine_a = create_async_engine(migrated_test_database, poolclass=NullPool)
        engine_b = create_async_engine(migrated_test_database, poolclass=NullPool)
        try:
            session_a = async_sessionmaker(engine_a, expire_on_commit=False, class_=AsyncSession)()
            session_b = async_sessionmaker(engine_b, expire_on_commit=False, class_=AsyncSession)()
            gated = GatedExtractor()
            task_a = asyncio.create_task(
                DocumentProcessingService(session_a, storage, gated).process_document(document.id)
            )
            assert await asyncio.to_thread(gated.started.wait, 10.0)

            with pytest.raises(DocumentStateConflictError, match="already owned"):
                await DocumentProcessingService(
                    session_b, storage, StubExtractor(dto=_sample_dto())
                ).process_document(document.id)
            gated.proceed.set()
            winner = await task_a
        finally:
            await engine_a.dispose()
            await engine_b.dispose()

        assert isinstance(winner, ExtractionResult)
        # First run + reprocessing run only; no duplicate from the conflict.
        count = await pg_session.scalar(select(func.count()).select_from(ExtractionResult))
        assert count == 2
        await pg_session.refresh(document)
        assert document.status == DocumentStatus.COMPLETED
        assert document.processing_token is None

    async def test_stale_attempt_cannot_persist_extraction_result(
        self,
        pg_session: AsyncSession,
        tmp_path: Path,
        migrated_test_database: str,
    ) -> None:
        paper = await _create_paper(pg_session)
        storage = LocalStorageAdapter(tmp_path / "documents")
        document = await _create_uploaded_document(pg_session, storage, paper.id)

        engine_a = create_async_engine(migrated_test_database, poolclass=NullPool)
        try:
            session_a = async_sessionmaker(engine_a, expire_on_commit=False, class_=AsyncSession)()
            gated = GatedExtractor()
            task_a = asyncio.create_task(
                DocumentProcessingService(session_a, storage, gated).process_document(document.id)
            )
            assert await asyncio.to_thread(gated.started.wait, 10.0)

            # An external actor replaces the ownership token mid-extraction.
            row = await pg_session.get(Document, document.id)
            assert row is not None
            row.processing_token = "f" * 64
            await pg_session.commit()

            gated.proceed.set()
            with pytest.raises(DocumentStateConflictError, match="ownership was lost"):
                await task_a
        finally:
            await engine_a.dispose()

        # The stale attempt inserted nothing; its transaction rolled back.
        count = await pg_session.scalar(select(func.count()).select_from(ExtractionResult))
        assert count == 0
        await pg_session.refresh(document)
        assert document.status == DocumentStatus.PROCESSING
        assert document.processing_token == "f" * 64

    async def test_ownership_released_after_successful_processing(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        paper = await _create_paper(pg_session)
        storage = LocalStorageAdapter(tmp_path / "documents")
        document = await _create_uploaded_document(pg_session, storage, paper.id)
        service = DocumentProcessingService(pg_session, storage, StubExtractor(dto=_sample_dto()))

        await service.process_document(document.id)

        await pg_session.refresh(document)
        assert document.processing_token is None
        assert document.status == DocumentStatus.COMPLETED

    async def test_ownership_released_after_failed_processing(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        paper = await _create_paper(pg_session)
        storage = LocalStorageAdapter(tmp_path / "documents")
        document = await _create_uploaded_document(pg_session, storage, paper.id)
        service = DocumentProcessingService(
            pg_session, storage, StubExtractor(exc=InvalidPdfError("bad"))
        )

        with pytest.raises(ExtractionFailedError):
            await service.process_document(document.id)

        await pg_session.refresh(document)
        assert document.processing_token is None
        assert document.status == DocumentStatus.FAILED

    async def test_new_attempt_starts_after_previous_failure(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        # Existing retry policy: the service rejects ``failed`` documents; a
        # worker-style claim moves the document back to ``processing`` and a
        # fresh attempt may then run (the released token allows re-claiming).
        paper = await _create_paper(pg_session)
        storage = LocalStorageAdapter(tmp_path / "documents")
        document = await _create_uploaded_document(pg_session, storage, paper.id)
        # Capture the id once: a rolled-back Phase A transaction below
        # expires the long-lived instance, so later attribute access would
        # trigger lazy IO (the service itself re-reads rows per run).
        document_id = document.id

        with pytest.raises(ExtractionFailedError):
            await DocumentProcessingService(
                pg_session, storage, StubExtractor(exc=InvalidPdfError("bad"))
            ).process_document(document_id)

        with pytest.raises(InvalidDocumentStatusError):
            await DocumentProcessingService(
                pg_session, storage, StubExtractor(dto=_sample_dto())
            ).process_document(document_id)

        # Worker-style retry claim, then a new successful attempt.
        await DocumentRepository(pg_session).update_status(document_id, DocumentStatus.PROCESSING)
        await pg_session.commit()
        result = await DocumentProcessingService(
            pg_session, storage, StubExtractor(dto=_sample_dto())
        ).process_document(document_id)

        assert isinstance(result, ExtractionResult)
        await pg_session.refresh(document)
        assert document.status == DocumentStatus.COMPLETED
        assert document.processing_token is None
        assert document.error_code is None
        assert document.error_message is None
