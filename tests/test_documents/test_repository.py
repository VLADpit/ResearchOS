"""PostgreSQL integration tests for DocumentRepository.

Requires the shared TEST_DATABASE_URL infrastructure from tests/conftest.py
(skipped when unset). Synthetic checksums and filenames are used; no
filesystem, storage adapter or HTTP operations are involved.
"""

import asyncio
from datetime import UTC, datetime
from hashlib import sha256

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from researchos.documents.models import Document, DocumentStatus, ExtractionResult
from researchos.documents.repository import DocumentRepository, ExtractionResultRepository
from researchos.papers.models import Paper


async def _create_paper(session: AsyncSession, external_id: str = "W1") -> Paper:
    """Insert and commit a minimal paper row to serve as an FK target."""
    paper = Paper(source="openalex", external_id=external_id, title=f"Paper {external_id}")
    session.add(paper)
    await session.commit()
    return paper


def _checksum(seed: str) -> str:
    return sha256(seed.encode()).hexdigest()


def _doc_kwargs(paper: Paper, seed: str = "doc-a", **overrides: object) -> dict[str, object]:
    """Return valid create() keyword arguments with optional overrides."""
    checksum = _checksum(seed)
    fields: dict[str, object] = {
        "paper_id": paper.id,
        "original_filename": f"{seed}.pdf",
        "mime_type": "application/pdf",
        "file_size_bytes": 1024,
        "sha256_checksum": checksum,
        "storage_key": f"sha256/{checksum[:2]}/{checksum}.pdf",
    }
    fields.update(overrides)
    return fields


class TestDocumentRepositoryBasics:
    async def test_create_and_retrieve(self, pg_session: AsyncSession) -> None:
        paper = await _create_paper(pg_session)
        repo = DocumentRepository(pg_session)
        document, inserted = await repo.create(**_doc_kwargs(paper))  # type: ignore[arg-type]

        assert inserted is True
        assert document.id is not None
        assert document.status == DocumentStatus.UPLOADED
        assert document.attempts == 0
        fetched = await repo.get_by_id(document.id)
        assert fetched is not None
        assert fetched.paper_id == paper.id
        assert fetched.original_filename == "doc-a.pdf"

    async def test_get_missing_id_returns_none(self, pg_session: AsyncSession) -> None:
        repo = DocumentRepository(pg_session)
        assert await repo.get_by_id(999999) is None

    async def test_get_by_paper_and_checksum(self, pg_session: AsyncSession) -> None:
        paper = await _create_paper(pg_session)
        repo = DocumentRepository(pg_session)
        document, _ = await repo.create(**_doc_kwargs(paper))  # type: ignore[arg-type]

        found = await repo.get_by_paper_and_checksum(paper.id, _checksum("doc-a"))
        assert found is not None and found.id == document.id
        assert await repo.get_by_paper_and_checksum(paper.id, _checksum("other")) is None

    async def test_uppercase_checksum_normalized(self, pg_session: AsyncSession) -> None:
        paper = await _create_paper(pg_session)
        repo = DocumentRepository(pg_session)
        upper = _checksum("doc-a").upper()
        document, _ = await repo.create(**_doc_kwargs(paper, sha256_checksum=upper))  # type: ignore[arg-type]

        assert document.sha256_checksum == _checksum("doc-a")
        found = await repo.get_by_paper_and_checksum(paper.id, upper)
        assert found is not None and found.id == document.id

    async def test_duplicate_create_returns_existing(self, pg_session: AsyncSession) -> None:
        paper = await _create_paper(pg_session)
        repo = DocumentRepository(pg_session)
        first, first_inserted = await repo.create(**_doc_kwargs(paper))  # type: ignore[arg-type]
        second, second_inserted = await repo.create(**_doc_kwargs(paper))  # type: ignore[arg-type]

        assert second.id == first.id
        assert first_inserted is True
        assert second_inserted is False
        count = await pg_session.scalar(select(func.count()).select_from(Document))
        assert count == 1

    async def test_same_checksum_for_different_papers(self, pg_session: AsyncSession) -> None:
        paper_one = await _create_paper(pg_session, "W1")
        paper_two = await _create_paper(pg_session, "W2")
        repo = DocumentRepository(pg_session)
        first, _ = await repo.create(**_doc_kwargs(paper_one))  # type: ignore[arg-type]
        second, _ = await repo.create(**_doc_kwargs(paper_two))  # type: ignore[arg-type]

        assert first.id != second.id
        assert first.sha256_checksum == second.sha256_checksum

    async def test_invalid_paper_fk_not_treated_as_duplicate(
        self, pg_session: AsyncSession
    ) -> None:
        paper = await _create_paper(pg_session)
        repo = DocumentRepository(pg_session)
        with pytest.raises(IntegrityError):
            await repo.create(**_doc_kwargs(paper, paper_id=999999))  # type: ignore[arg-type]
        await pg_session.rollback()

    async def test_invalid_status_rejected(self, pg_session: AsyncSession) -> None:
        paper = await _create_paper(pg_session)
        repo = DocumentRepository(pg_session)
        document, _ = await repo.create(**_doc_kwargs(paper))  # type: ignore[arg-type]

        with pytest.raises(ValueError, match="unsupported document status"):
            await repo.update_status(document.id, "bogus")  # type: ignore[arg-type]


class TestDocumentRepositoryListing:
    async def test_list_by_paper_pagination(self, pg_session: AsyncSession) -> None:
        paper = await _create_paper(pg_session)
        repo = DocumentRepository(pg_session)
        for index in range(3):
            await repo.create(**_doc_kwargs(paper, seed=f"doc-{index}"))  # type: ignore[arg-type]

        items, total = await repo.list_by_paper(paper.id, page=1, per_page=2)
        assert total == 3
        assert len(items) == 2
        items_page2, total_page2 = await repo.list_by_paper(paper.id, page=2, per_page=2)
        assert total_page2 == 3
        assert len(items_page2) == 1

    async def test_deterministic_ordering_when_timestamps_match(
        self, pg_session: AsyncSession
    ) -> None:
        paper = await _create_paper(pg_session)
        repo = DocumentRepository(pg_session)
        # Both inserts share one transaction, so now() gives identical
        # created_at values; ordering must fall back to id DESC.
        await repo.create(**_doc_kwargs(paper, seed="first"))  # type: ignore[arg-type]
        await repo.create(**_doc_kwargs(paper, seed="second"))  # type: ignore[arg-type]
        await pg_session.commit()

        items, total = await repo.list_by_paper(paper.id)
        assert total == 2
        assert [item.id for item in items] == sorted([item.id for item in items], reverse=True)

    async def test_invalid_pagination_rejected(self, pg_session: AsyncSession) -> None:
        paper = await _create_paper(pg_session)
        repo = DocumentRepository(pg_session)
        with pytest.raises(ValueError):
            await repo.list_by_paper(paper.id, page=0)
        with pytest.raises(ValueError):
            await repo.list_by_paper(paper.id, per_page=0)
        with pytest.raises(ValueError):
            await repo.list_by_paper(paper.id, per_page=101)


class TestDocumentRepositoryStatusUpdates:
    async def test_update_status_persists(self, pg_session: AsyncSession) -> None:
        paper = await _create_paper(pg_session)
        repo = DocumentRepository(pg_session)
        document, _ = await repo.create(**_doc_kwargs(paper))  # type: ignore[arg-type]

        updated = await repo.update_status(document.id, DocumentStatus.PROCESSING)
        assert updated is not None and updated.status == DocumentStatus.PROCESSING
        await pg_session.refresh(document)
        assert document.status == DocumentStatus.PROCESSING

    async def test_update_attempts(self, pg_session: AsyncSession) -> None:
        paper = await _create_paper(pg_session)
        repo = DocumentRepository(pg_session)
        document, _ = await repo.create(**_doc_kwargs(paper))  # type: ignore[arg-type]

        updated = await repo.update_status(document.id, DocumentStatus.PENDING, attempts=2)
        assert updated is not None and updated.attempts == 2
        assert updated.status == DocumentStatus.PENDING

    async def test_update_error_fields(self, pg_session: AsyncSession) -> None:
        paper = await _create_paper(pg_session)
        repo = DocumentRepository(pg_session)
        document, _ = await repo.create(**_doc_kwargs(paper))  # type: ignore[arg-type]

        updated = await repo.update_status(
            document.id,
            DocumentStatus.FAILED,
            error_code="pdf_invalid",
            error_message="File is not a valid PDF.",
        )
        assert updated is not None
        assert updated.status == DocumentStatus.FAILED
        assert updated.error_code == "pdf_invalid"
        assert updated.error_message == "File is not a valid PDF."

    async def test_update_missing_id_returns_none(self, pg_session: AsyncSession) -> None:
        repo = DocumentRepository(pg_session)
        assert await repo.update_status(999999, DocumentStatus.PENDING) is None


class TestConcurrencyAndTransactions:
    async def test_concurrent_duplicate_creation(
        self, pg_session: AsyncSession, migrated_test_database: str
    ) -> None:
        paper = await _create_paper(pg_session)
        kwargs = _doc_kwargs(paper)
        engine_a = create_async_engine(migrated_test_database, poolclass=NullPool)
        engine_b = create_async_engine(migrated_test_database, poolclass=NullPool)
        try:
            session_a = async_sessionmaker(engine_a, expire_on_commit=False, class_=AsyncSession)()
            session_b = async_sessionmaker(engine_b, expire_on_commit=False, class_=AsyncSession)()
            repo_a = DocumentRepository(session_a)
            repo_b = DocumentRepository(session_b)

            # Session A inserts and holds the row lock without committing;
            # session B's ON CONFLICT DO NOTHING then waits for that lock
            # and resolves to the existing row once A commits.
            task_a = asyncio.create_task(repo_a.create(**kwargs))  # type: ignore[arg-type]
            await asyncio.sleep(0.3)
            task_b = asyncio.create_task(repo_b.create(**kwargs))  # type: ignore[arg-type]
            await session_a.commit()
            doc_a, inserted_a = await task_a
            doc_b, inserted_b = await task_b

            assert doc_a.id == doc_b.id
            assert inserted_a is True
            assert inserted_b is False
            await session_a.close()
            await session_b.close()
        finally:
            await engine_a.dispose()
            await engine_b.dispose()

    async def test_caller_rollback_removes_document(self, pg_session: AsyncSession) -> None:
        paper = await _create_paper(pg_session)
        repo = DocumentRepository(pg_session)
        await repo.create(**_doc_kwargs(paper))  # type: ignore[arg-type]
        await pg_session.rollback()

        count = await pg_session.scalar(select(func.count()).select_from(Document))
        assert count == 0

    async def test_repository_never_commits_internally(
        self, pg_session: AsyncSession, migrated_test_database: str
    ) -> None:
        paper = await _create_paper(pg_session)
        repo = DocumentRepository(pg_session)
        document, _ = await repo.create(**_doc_kwargs(paper))  # type: ignore[arg-type]

        engine = create_async_engine(migrated_test_database, poolclass=NullPool)
        try:
            observer = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)()
            async with observer:
                # The row is invisible until the caller commits: the
                # repository must not commit on its own.
                visible = await observer.get(Document, document.id)
                assert visible is None
            await pg_session.commit()
            async with observer:
                visible = await observer.get(Document, document.id)
                assert visible is not None
        finally:
            await engine.dispose()


class TestExtractionResultRepositoryReads:
    """PostgreSQL tests for the read-only ExtractionResultRepository methods."""

    @staticmethod
    def _result(document_id: int, *, run_at: datetime, page_count: int = 2) -> ExtractionResult:
        return ExtractionResult(
            document_id=document_id,
            parser_name="pypdf",
            parser_version="5.0.0",
            page_count=page_count,
            extracted_metadata={"title": "T"},
            pages=[
                {"page_number": 1, "text": "first"},
                {"page_number": 2, "text": ""},
            ],
            warnings=[{"code": "page_empty", "message": "empty", "page_number": 2}],
            run_at=run_at,
        )

    async def _create_document(self, session: AsyncSession, seed: str) -> Document:
        paper = await _create_paper(session, external_id=f"W-{seed}")
        repo = DocumentRepository(session)
        document, _ = await repo.create(**_doc_kwargs(paper, seed=seed))  # type: ignore[arg-type]
        return document

    async def test_latest_returns_newest_by_run_at(self, pg_session: AsyncSession) -> None:
        document = await self._create_document(pg_session, "ext-a")
        repo = ExtractionResultRepository(pg_session)
        old = self._result(document.id, run_at=datetime(2026, 1, 1, tzinfo=UTC))
        new = self._result(document.id, run_at=datetime(2026, 6, 1, tzinfo=UTC))
        await repo.add(old)
        await repo.add(new)

        latest = await repo.get_latest_by_document_id(document.id)
        assert latest is not None and latest.id == new.id

    async def test_latest_tie_breaks_by_id(self, pg_session: AsyncSession) -> None:
        document = await self._create_document(pg_session, "ext-b")
        repo = ExtractionResultRepository(pg_session)
        first = self._result(document.id, run_at=datetime(2026, 1, 1, tzinfo=UTC))
        second = self._result(document.id, run_at=datetime(2026, 1, 1, tzinfo=UTC))
        await repo.add(first)
        await repo.add(second)

        latest = await repo.get_latest_by_document_id(document.id)
        assert latest is not None and latest.id == second.id

    async def test_latest_missing_returns_none(self, pg_session: AsyncSession) -> None:
        document = await self._create_document(pg_session, "ext-c")
        repo = ExtractionResultRepository(pg_session)
        assert await repo.get_latest_by_document_id(document.id) is None

    async def test_list_returns_all_newest_first(self, pg_session: AsyncSession) -> None:
        document = await self._create_document(pg_session, "ext-d")
        other = await self._create_document(pg_session, "ext-e")
        repo = ExtractionResultRepository(pg_session)
        runs = [
            self._result(document.id, run_at=datetime(2026, month, 1, tzinfo=UTC))
            for month in (1, 3, 2)
        ]
        await repo.add(self._result(other.id, run_at=datetime(2026, 5, 1, tzinfo=UTC)))
        for item in runs:
            await repo.add(item)

        listed = await repo.list_by_document_id(document.id)
        assert [item.run_at for item in listed] == [
            datetime(2026, 3, 1, tzinfo=UTC),
            datetime(2026, 2, 1, tzinfo=UTC),
            datetime(2026, 1, 1, tzinfo=UTC),
        ]
        assert all(item.document_id == document.id for item in listed)

    async def test_get_by_id_and_document_id_scopes_to_document(
        self, pg_session: AsyncSession
    ) -> None:
        document = await self._create_document(pg_session, "ext-f")
        other = await self._create_document(pg_session, "ext-g")
        repo = ExtractionResultRepository(pg_session)
        own = self._result(document.id, run_at=datetime(2026, 1, 1, tzinfo=UTC))
        foreign = self._result(other.id, run_at=datetime(2026, 1, 1, tzinfo=UTC))
        await repo.add(own)
        await repo.add(foreign)

        found = await repo.get_by_id_and_document_id(document.id, own.id)
        assert found is not None and found.id == own.id
        # The foreign artifact is unreachable through the wrong document id.
        assert await repo.get_by_id_and_document_id(document.id, foreign.id) is None
        assert await repo.get_by_id_and_document_id(document.id, 999999) is None

    async def test_reads_do_not_commit(self, pg_session: AsyncSession) -> None:
        document = await self._create_document(pg_session, "ext-h")
        document_id = document.id
        repo = ExtractionResultRepository(pg_session)
        await repo.add(self._result(document_id, run_at=datetime(2026, 1, 1, tzinfo=UTC)))
        # Still inside the caller's transaction; reads must not commit it.
        assert await repo.get_latest_by_document_id(document_id) is not None
        await pg_session.rollback()
        assert await repo.list_by_document_id(document_id) == []
