"""Tests for the document ingestion service.

Unit tests use a mocked session and a real LocalStorageAdapter rooted in
tmp_path; PostgreSQL integration tests use the shared TEST_DATABASE_URL
infrastructure (skipped when unset). Synthetic PDF byte sequences are used;
no external PDF libraries are involved.
"""

import asyncio
import hashlib
import io
import tempfile
import time
from pathlib import Path
from typing import BinaryIO
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from researchos.documents.models import Document, DocumentStatus
from researchos.documents.repository import DocumentRepository
from researchos.documents.service import (
    DocumentService,
    DuplicateDocumentError,
    FileTooLargeError,
    InvalidDocumentError,
    PaperNotFoundError,
    UnsupportedFileTypeError,
)
from researchos.documents.storage import LocalStorageAdapter
from researchos.documents.storage.base import StorageError, build_storage_key
from researchos.papers.models import Paper

PDF_CONTENT = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"
_MAX_SIZE = 50 * 1024 * 1024


class _ChunkStream:
    """Binary stream yielding fixed-size chunks up to ``total`` bytes."""

    def __init__(self, chunk_size: int, total: int) -> None:
        self._chunk = b"x" * chunk_size
        self._remaining = total

    def read(self, size: int = -1) -> bytes:
        if self._remaining <= 0:
            return b""
        take = min(size if size > 0 else len(self._chunk), len(self._chunk), self._remaining)
        self._remaining -= take
        return self._chunk[:take]


async def _create_paper(session: AsyncSession, external_id: str = "W1") -> Paper:
    """Insert and commit a minimal paper row to serve as an FK target."""
    paper = Paper(source="openalex", external_id=external_id, title=f"Paper {external_id}")
    session.add(paper)
    await session.commit()
    return paper


def _fake_db_session() -> MagicMock:
    """Minimal session double exercising only the service DB surface.

    Repository logic itself is covered by PostgreSQL integration tests;
    here the session only needs ``begin()`` as an async context manager
    and ``execute()`` returning a scalar result, so the service can run
    its full flow without a database.
    """
    document = Document(
        id=1,
        paper_id=1,
        original_filename="paper.pdf",
        mime_type="application/pdf",
        file_size_bytes=1,
        sha256_checksum="0" * 64,
        storage_key="sha256/00/" + "0" * 64 + ".pdf",
    )
    result = MagicMock()
    result.scalar_one_or_none.return_value = document

    class _Transaction:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *exc_info: object) -> bool:
            return False

    session = MagicMock()
    session.execute = AsyncMock(return_value=result)
    # The paper existence check reads via ``session.scalar``; a truthy id
    # stands for "paper exists". Override per test to exercise the 404 path.
    session.scalar = AsyncMock(return_value=1)
    session.begin.return_value = _Transaction()
    return session


class TestUploadValidation:
    async def test_missing_paper_rejected_before_storage(self, tmp_path: Path) -> None:
        session = _fake_db_session()
        session.scalar = AsyncMock(return_value=None)
        storage = LocalStorageAdapter(tmp_path / "documents")
        service = DocumentService(session, storage)
        with pytest.raises(PaperNotFoundError):
            await service.upload(
                paper_id=404,
                original_filename="paper.pdf",
                mime_type="application/pdf",
                content=io.BytesIO(PDF_CONTENT),
            )
        # The existence check precedes the storage write: no orphan object.
        assert list(storage.root.rglob("*.pdf")) == []

    async def test_empty_upload_rejected(self, tmp_path: Path) -> None:
        service = DocumentService(_fake_db_session(), LocalStorageAdapter(tmp_path / "documents"))
        with pytest.raises(InvalidDocumentError, match="empty"):
            await service.upload(
                paper_id=1,
                original_filename="paper.pdf",
                mime_type="application/pdf",
                content=io.BytesIO(b""),
            )

    async def test_oversized_upload_rejected_during_copy(self, tmp_path: Path) -> None:
        service = DocumentService(_fake_db_session(), LocalStorageAdapter(tmp_path / "documents"))
        stream = _ChunkStream(chunk_size=1024 * 1024, total=_MAX_SIZE + 1024 * 1024)
        with pytest.raises(FileTooLargeError):
            await service.upload(
                paper_id=1,
                original_filename="big.pdf",
                mime_type=None,
                content=stream,  # type: ignore[arg-type]
            )

    async def test_invalid_pdf_signature_rejected(self, tmp_path: Path) -> None:
        service = DocumentService(_fake_db_session(), LocalStorageAdapter(tmp_path / "documents"))
        with pytest.raises(UnsupportedFileTypeError):
            await service.upload(
                paper_id=1,
                original_filename="fake.pdf",
                mime_type="application/pdf",
                content=io.BytesIO(b"this is definitely not a PDF" * 10),
            )

    async def test_pdf_header_within_first_1024_bytes_accepted(self, tmp_path: Path) -> None:
        service = DocumentService(_fake_db_session(), LocalStorageAdapter(tmp_path / "documents"))
        # 512 bytes of preamble followed by the signature stays inside the
        # 1024-byte scan window.
        content = io.BytesIO(b"P" * 512 + PDF_CONTENT)
        document = await service.upload(
            paper_id=1, original_filename="paper.pdf", mime_type=None, content=content
        )
        assert document is not None

    async def test_generic_mime_accepted_for_valid_pdf(self, tmp_path: Path) -> None:
        service = DocumentService(_fake_db_session(), LocalStorageAdapter(tmp_path / "documents"))
        for mime in (None, "application/octet-stream"):
            document = await service.upload(
                paper_id=1,
                original_filename="paper.pdf",
                mime_type=mime,
                content=io.BytesIO(PDF_CONTENT),
            )
            assert document is not None

    async def test_incorrect_mime_does_not_bypass_signature(self, tmp_path: Path) -> None:
        service = DocumentService(_fake_db_session(), LocalStorageAdapter(tmp_path / "documents"))
        png_like = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
        with pytest.raises(UnsupportedFileTypeError):
            await service.upload(
                paper_id=1,
                original_filename="image.png",
                mime_type="image/png",
                content=io.BytesIO(png_like),
            )

    async def test_correct_checksum_passed_to_storage(self, tmp_path: Path) -> None:
        storage = LocalStorageAdapter(tmp_path / "documents")
        service = DocumentService(_fake_db_session(), storage)
        await service.upload(
            paper_id=1,
            original_filename="paper.pdf",
            mime_type=None,
            content=io.BytesIO(PDF_CONTENT),
        )
        expected = hashlib.sha256(PDF_CONTENT).hexdigest()
        assert storage.exists(expected)
        with storage.open_read(expected) as stream:
            assert stream.read() == PDF_CONTENT

    def test_sanitize_filename_strips_directories(self) -> None:
        assert DocumentService._sanitize_filename("../../etc/passwd.pdf") == "passwd.pdf"
        assert DocumentService._sanitize_filename("C:\\docs\\paper.pdf") == "paper.pdf"

    def test_sanitize_filename_rejects_empty(self) -> None:
        with pytest.raises(InvalidDocumentError):
            DocumentService._sanitize_filename("   ")
        with pytest.raises(InvalidDocumentError):
            DocumentService._sanitize_filename("../../")

    def test_sanitize_filename_truncates_long_names(self) -> None:
        sanitized = DocumentService._sanitize_filename("a" * 300 + ".pdf")
        assert len(sanitized) == 255
        assert sanitized.endswith(".pdf")

    async def test_spool_closed_after_errors(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        created: list[BinaryIO] = []
        real_factory = tempfile.SpooledTemporaryFile

        def tracking_factory(**kwargs: object) -> BinaryIO:
            spool = real_factory(**kwargs)
            created.append(spool)
            return spool

        monkeypatch.setattr(tempfile, "SpooledTemporaryFile", tracking_factory)
        service = DocumentService(_fake_db_session(), LocalStorageAdapter(tmp_path / "documents"))
        with pytest.raises(InvalidDocumentError):
            await service.upload(
                paper_id=1,
                original_filename="paper.pdf",
                mime_type=None,
                content=io.BytesIO(b""),
            )
        assert created
        assert all(spool.closed for spool in created)


class TestUploadPersistence:
    async def test_valid_upload_creates_pending_document(
        self, pg_session: AsyncSession, tmp_path: Path, migrated_test_database: str
    ) -> None:
        paper = await _create_paper(pg_session)
        storage = LocalStorageAdapter(tmp_path / "documents")
        service = DocumentService(pg_session, storage)
        document = await service.upload(
            paper_id=paper.id,
            original_filename="paper.pdf",
            mime_type="application/pdf",
            content=io.BytesIO(PDF_CONTENT),
        )

        checksum = hashlib.sha256(PDF_CONTENT).hexdigest()
        assert document.status == DocumentStatus.PENDING
        assert document.mime_type == "application/pdf"
        assert document.file_size_bytes == len(PDF_CONTENT)
        assert document.sha256_checksum == checksum
        assert document.storage_key == build_storage_key(checksum)
        assert document.original_filename == "paper.pdf"
        assert storage.exists(checksum)

        # The success path commits: a fresh session observes the row.
        engine = create_async_engine(migrated_test_database, poolclass=NullPool)
        try:
            observer = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)()
            async with observer:
                assert await observer.get(Document, document.id) is not None
        finally:
            await engine.dispose()

    async def test_duplicate_same_paper_raises_and_leaves_record(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        paper = await _create_paper(pg_session)
        service = DocumentService(pg_session, LocalStorageAdapter(tmp_path / "documents"))
        document = await service.upload(
            paper_id=paper.id,
            original_filename="paper.pdf",
            mime_type=None,
            content=io.BytesIO(PDF_CONTENT),
        )

        with pytest.raises(DuplicateDocumentError):
            await service.upload(
                paper_id=paper.id,
                original_filename="copy.pdf",
                mime_type=None,
                content=io.BytesIO(PDF_CONTENT),
            )

        count = await pg_session.scalar(select(func.count()).select_from(Document))
        assert count == 1
        # The session remains usable after the expected duplicate error.
        assert await pg_session.scalar(select(1)) == 1
        await pg_session.refresh(document)
        assert document.status == DocumentStatus.PENDING

    async def test_duplicate_does_not_modify_status_or_errors(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        paper = await _create_paper(pg_session)
        service = DocumentService(pg_session, LocalStorageAdapter(tmp_path / "documents"))
        document = await service.upload(
            paper_id=paper.id,
            original_filename="paper.pdf",
            mime_type=None,
            content=io.BytesIO(PDF_CONTENT),
        )
        repo = DocumentRepository(pg_session)
        await repo.update_status(
            document.id,
            DocumentStatus.FAILED,
            error_code="pdf_invalid",
            error_message="Stored object failed validation.",
        )
        await pg_session.commit()

        with pytest.raises(DuplicateDocumentError):
            await service.upload(
                paper_id=paper.id,
                original_filename="paper.pdf",
                mime_type=None,
                content=io.BytesIO(PDF_CONTENT),
            )

        await pg_session.refresh(document)
        assert document.status == DocumentStatus.FAILED
        assert document.error_code == "pdf_invalid"
        assert document.error_message == "Stored object failed validation."

    async def test_same_checksum_different_papers_reuses_object(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        paper_one = await _create_paper(pg_session, "W1")
        paper_two = await _create_paper(pg_session, "W2")
        storage = LocalStorageAdapter(tmp_path / "documents")
        service = DocumentService(pg_session, storage)
        first = await service.upload(
            paper_id=paper_one.id,
            original_filename="paper.pdf",
            mime_type=None,
            content=io.BytesIO(PDF_CONTENT),
        )
        second = await service.upload(
            paper_id=paper_two.id,
            original_filename="paper.pdf",
            mime_type=None,
            content=io.BytesIO(PDF_CONTENT),
        )

        assert first.id != second.id
        assert first.storage_key == second.storage_key
        physical_files = list(storage.root.rglob("*.pdf"))
        assert len(physical_files) == 1

    async def test_storage_failure_creates_no_document(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        paper = await _create_paper(pg_session)

        class FailingStorage(LocalStorageAdapter):
            def save(self, checksum: str, content: BinaryIO) -> str:
                raise StorageError("disk unavailable")

        service = DocumentService(pg_session, FailingStorage(tmp_path / "documents"))
        with pytest.raises(StorageError):
            await service.upload(
                paper_id=paper.id,
                original_filename="paper.pdf",
                mime_type=None,
                content=io.BytesIO(PDF_CONTENT),
            )

        count = await pg_session.scalar(select(func.count()).select_from(Document))
        assert count == 0

    async def test_missing_paper_raises_and_stores_nothing(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        storage = LocalStorageAdapter(tmp_path / "documents")
        service = DocumentService(pg_session, storage)
        with pytest.raises(PaperNotFoundError):
            await service.upload(
                paper_id=999999,
                original_filename="paper.pdf",
                mime_type=None,
                content=io.BytesIO(PDF_CONTENT),
            )

        # The existence check runs inside the service's own read transaction
        # before storage: no orphan physical object is created, no document
        # row exists and the session stays usable afterwards.
        checksum = hashlib.sha256(PDF_CONTENT).hexdigest()
        assert not storage.exists(checksum)
        count = await pg_session.scalar(select(func.count()).select_from(Document))
        assert count == 0
        assert await pg_session.scalar(select(1)) == 1

    async def test_db_failure_after_storage_rolls_back_and_keeps_object(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        paper = await _create_paper(pg_session)
        storage = LocalStorageAdapter(tmp_path / "documents")
        service = DocumentService(pg_session, storage)

        class FailingStatusRepository(DocumentRepository):
            """Fails after the insert so the write transaction must roll back."""

            async def update_status(self, document_id: int, status: object) -> None:
                raise RuntimeError("simulated persistence failure")

        service._repository = FailingStatusRepository(pg_session)
        with pytest.raises(RuntimeError, match="simulated persistence failure"):
            await service.upload(
                paper_id=paper.id,
                original_filename="paper.pdf",
                mime_type=None,
                content=io.BytesIO(PDF_CONTENT),
            )

        # The failed write transaction rolled back: no document row survives,
        # while the already stored physical object is kept for reuse.
        count = await pg_session.scalar(select(func.count()).select_from(Document))
        assert count == 0
        checksum = hashlib.sha256(PDF_CONTENT).hexdigest()
        assert storage.exists(checksum)
        assert await pg_session.scalar(select(1)) == 1

    async def test_no_transaction_open_during_storage(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        paper = await _create_paper(pg_session)

        class TransactionSpyStorage(LocalStorageAdapter):
            transaction_open_during_save: bool | None = None

            def __init__(self, root: Path, session: AsyncSession) -> None:
                super().__init__(root)
                self._session = session

            def save(self, checksum: str, content: BinaryIO) -> str:
                TransactionSpyStorage.transaction_open_during_save = self._session.in_transaction()
                return super().save(checksum, content)

        storage = TransactionSpyStorage(tmp_path / "documents", pg_session)
        service = DocumentService(pg_session, storage)
        await service.upload(
            paper_id=paper.id,
            original_filename="paper.pdf",
            mime_type=None,
            content=io.BytesIO(PDF_CONTENT),
        )
        assert TransactionSpyStorage.transaction_open_during_save is False

    async def test_concurrent_duplicate_uploads_create_one_document(
        self,
        pg_session: AsyncSession,
        tmp_path: Path,
        migrated_test_database: str,
    ) -> None:
        paper = await _create_paper(pg_session)
        storage = LocalStorageAdapter(tmp_path / "documents")
        engine_a = create_async_engine(migrated_test_database, poolclass=NullPool)
        engine_b = create_async_engine(migrated_test_database, poolclass=NullPool)
        try:
            session_a = async_sessionmaker(engine_a, expire_on_commit=False, class_=AsyncSession)()
            session_b = async_sessionmaker(engine_b, expire_on_commit=False, class_=AsyncSession)()
            service_a = DocumentService(session_a, storage)
            service_b = DocumentService(session_b, storage)

            results = await asyncio.gather(
                service_a.upload(
                    paper_id=paper.id,
                    original_filename="paper.pdf",
                    mime_type=None,
                    content=io.BytesIO(PDF_CONTENT),
                ),
                service_b.upload(
                    paper_id=paper.id,
                    original_filename="paper.pdf",
                    mime_type=None,
                    content=io.BytesIO(PDF_CONTENT),
                ),
                return_exceptions=True,
            )

            successes = [item for item in results if not isinstance(item, BaseException)]
            duplicates = [item for item in results if isinstance(item, DuplicateDocumentError)]
            assert len(successes) == 1
            assert len(duplicates) == 1
            assert isinstance(successes[0], Document)

            count = await pg_session.scalar(select(func.count()).select_from(Document))
            assert count == 1
            physical_files = list(storage.root.rglob("*.pdf"))
            assert len(physical_files) == 1
            await session_a.close()
            await session_b.close()
        finally:
            await engine_a.dispose()
            await engine_b.dispose()


class TestNonBlockingUpload:
    async def test_slow_storage_does_not_block_event_loop(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        paper = await _create_paper(pg_session)

        class SlowStorage(LocalStorageAdapter):
            def save(self, checksum: str, content: BinaryIO) -> str:
                # Simulate a slow blocking disk write inside the adapter.
                time.sleep(0.4)
                return super().save(checksum, content)

        service = DocumentService(pg_session, SlowStorage(tmp_path / "documents"))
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
        await service.upload(
            paper_id=paper.id,
            original_filename="paper.pdf",
            mime_type=None,
            content=io.BytesIO(PDF_CONTENT),
        )
        running = False
        await heartbeat_task

        # The event loop must keep ticking during the ~0.4 s blocking save:
        # if the storage call ran on the loop, the counter would not advance.
        assert ticks - ticks_at_start >= 10
