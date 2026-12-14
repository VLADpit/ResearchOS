"""PostgreSQL integration tests for :class:`StructuredExtractionRepository`.

Exercises the repository against the dedicated migrated test database
provided by the shared ``pg_session`` fixture (PostgreSQL only, no SQLite).
Helpers build the paper → document → extraction chain each artifact needs as
its foreign-key anchor.
"""

import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from researchos.documents.models import Document, ExtractionResult, StructuredExtraction
from researchos.documents.structuring.repository import StructuredExtractionRepository
from researchos.papers.models import Paper

_SHA_A = "a" * 64
_SHA_B = "b" * 64


async def _create_extraction(pg_session: AsyncSession) -> ExtractionResult:
    """Build a committed paper → document → extraction chain."""
    paper = Paper(source="openalex", external_id="W1", title="Paper W1")
    pg_session.add(paper)
    await pg_session.commit()
    document = Document(
        paper_id=paper.id,
        original_filename="paper.pdf",
        mime_type="application/pdf",
        file_size_bytes=12345,
        sha256_checksum="a" * 64,
        storage_key="aa/" + "a" * 64 + ".pdf",
    )
    pg_session.add(document)
    await pg_session.commit()
    result = ExtractionResult(
        document_id=document.id,
        parser_name="pypdf",
        parser_version="0.0.1",
        page_count=1,
        extracted_metadata={},
        pages=[{"page_number": 1, "text": "Hello"}],
        warnings=[],
    )
    pg_session.add(result)
    await pg_session.commit()
    return result


async def _create_second_extraction(
    pg_session: AsyncSession,
) -> tuple[ExtractionResult, int]:
    """Create a second document with its own extraction; return it and its document id."""
    paper = Paper(source="openalex", external_id="W2", title="Paper W2")
    pg_session.add(paper)
    await pg_session.commit()
    document = Document(
        paper_id=paper.id,
        original_filename="second.pdf",
        mime_type="application/pdf",
        file_size_bytes=54321,
        sha256_checksum="b" * 64,
        storage_key="bb/" + "b" * 64 + ".pdf",
    )
    pg_session.add(document)
    await pg_session.commit()
    result = ExtractionResult(
        document_id=document.id,
        parser_name="pypdf",
        parser_version="0.0.1",
        page_count=1,
        extracted_metadata={},
        pages=[{"page_number": 1, "text": "World"}],
        warnings=[],
    )
    pg_session.add(result)
    await pg_session.commit()
    return result, document.id


def _create_kwargs(extraction: ExtractionResult, **overrides: object) -> dict[str, object]:
    kwargs: dict[str, object] = {
        "source_extraction_id": extraction.id,
        "structurer_name": "heuristic-segmenter",
        "structurer_version": "0.1.0",
        "input_sha256": _SHA_A,
        "structured_data": {"schema_version": 1, "sections": []},
        "warnings": [],
    }
    kwargs.update(overrides)
    return kwargs


class TestStructuredExtractionRepository:
    async def test_create_and_jsonb_roundtrip(self, pg_session: AsyncSession) -> None:
        extraction = await _create_extraction(pg_session)
        repo = StructuredExtractionRepository(pg_session)
        payload = {
            "schema_version": 1,
            "sections": [
                {
                    "heading": "Методы \u4f8b \U0001f600",
                    "spans": [
                        {
                            "page_number": 1,
                            "start_offset": 0,
                            "end_offset": 5,
                            "raw_text": "Метод",
                        }
                    ],
                }
            ],
        }
        record, inserted = await repo.create(**_create_kwargs(extraction, structured_data=payload))
        await pg_session.commit()
        assert inserted is True

        fetched = await repo.get_by_id(record.id)
        assert fetched is not None
        assert fetched.structured_data == payload
        assert fetched.warnings == []
        assert fetched.created_at is not None and fetched.created_at.tzinfo is not None

    async def test_warnings_roundtrip(self, pg_session: AsyncSession) -> None:
        extraction = await _create_extraction(pg_session)
        repo = StructuredExtractionRepository(pg_session)
        warnings = [{"code": "page_empty", "message": "стр. пуста", "page_number": 1}]
        record, inserted = await repo.create(**_create_kwargs(extraction, warnings=warnings))
        await pg_session.commit()
        assert inserted is True

        fetched = await repo.get_by_id(record.id)
        assert fetched is not None
        assert fetched.warnings == warnings

    async def test_idempotent_reinsert(self, pg_session: AsyncSession) -> None:
        extraction = await _create_extraction(pg_session)
        repo = StructuredExtractionRepository(pg_session)
        first, inserted = await repo.create(**_create_kwargs(extraction))
        await pg_session.commit()
        assert inserted is True

        second, inserted_again = await repo.create(**_create_kwargs(extraction))
        await pg_session.commit()
        assert inserted_again is False
        assert second.id == first.id

        items = await repo.list_by_source_extraction(extraction.id)
        assert len(items) == 1
        assert items[0].id == first.id

    async def test_different_structurer_version_creates_new_row(
        self, pg_session: AsyncSession
    ) -> None:
        extraction = await _create_extraction(pg_session)
        repo = StructuredExtractionRepository(pg_session)
        first, inserted = await repo.create(**_create_kwargs(extraction))
        second, inserted_other = await repo.create(
            **_create_kwargs(extraction, structurer_version="0.2.0")
        )
        await pg_session.commit()
        assert inserted is True and inserted_other is True
        assert first.id != second.id

    async def test_different_input_sha256_creates_new_row(self, pg_session: AsyncSession) -> None:
        extraction = await _create_extraction(pg_session)
        repo = StructuredExtractionRepository(pg_session)
        first, inserted = await repo.create(**_create_kwargs(extraction))
        second, inserted_other = await repo.create(
            **_create_kwargs(extraction, input_sha256=_SHA_B)
        )
        await pg_session.commit()
        assert inserted is True and inserted_other is True
        assert first.id != second.id

    async def test_invalid_source_extraction_fk_not_hidden(self, pg_session: AsyncSession) -> None:
        repo = StructuredExtractionRepository(pg_session)
        with pytest.raises(IntegrityError):
            await repo.create(**_missing_extraction_kwargs())
            await pg_session.commit()
        await pg_session.rollback()

    async def test_invalid_input_sha256_check_not_hidden(self, pg_session: AsyncSession) -> None:
        extraction = await _create_extraction(pg_session)
        repo = StructuredExtractionRepository(pg_session)
        with pytest.raises(IntegrityError):
            await repo.create(**_create_kwargs(extraction, input_sha256="Z" * 64))
            await pg_session.commit()
        await pg_session.rollback()


class TestScopedLookups:
    async def test_documents_are_isolated(self, pg_session: AsyncSession) -> None:
        first_extraction = await _create_extraction(pg_session)
        second_extraction, second_document_id = await _create_second_extraction(pg_session)
        repo = StructuredExtractionRepository(pg_session)
        first, _ = await repo.create(**_create_kwargs(first_extraction))
        second, _ = await repo.create(**_create_kwargs(second_extraction))
        await pg_session.commit()

        # Each document only ever sees its own artifact (join through
        # extraction_results; the artifact has no stored document_id).
        items_a, total_a = await repo.list_by_document(first_extraction.document_id)
        assert total_a == 1 and [item.id for item in items_a] == [first.id]
        items_b, total_b = await repo.list_by_document(second_document_id)
        assert total_b == 1 and [item.id for item in items_b] == [second.id]
        assert (await repo.get_latest_by_document(first_extraction.document_id)).id == first.id
        assert (await repo.get_latest_by_document(second_document_id)).id == second.id

    async def test_latest_orders_by_created_at_then_id(self, pg_session: AsyncSession) -> None:
        extraction = await _create_extraction(pg_session)
        repo = StructuredExtractionRepository(pg_session)
        base = datetime(2026, 1, 1, tzinfo=timezone.utc)
        # Same-transaction inserts share one created_at: the id tie-breaker
        # must decide the latest deterministically.
        older, _ = await repo.create(**_create_kwargs(extraction, structurer_version="0.1.0"))
        await pg_session.execute(
            update(StructuredExtraction)
            .where(StructuredExtraction.id == older.id)
            .values(created_at=base - timedelta(hours=1))
        )
        middle, _ = await repo.create(
            **_create_kwargs(extraction, structurer_version="0.2.0", input_sha256=_SHA_B)
        )
        latest, _ = await repo.create(**_create_kwargs(extraction, structurer_version="0.3.0"))
        await pg_session.commit()

        resolved = await repo.get_latest_by_document(extraction.document_id)
        assert resolved is not None
        assert resolved.id == latest.id
        assert middle.id > older.id

        # Two rows forced to share the exact timestamp: id DESC wins.
        await pg_session.execute(
            update(StructuredExtraction)
            .where(StructuredExtraction.id == latest.id)
            .values(created_at=middle.created_at if middle.created_at else base)
        )
        await pg_session.commit()
        resolved = await repo.get_latest_by_document(extraction.document_id)
        assert resolved is not None
        assert resolved.id == latest.id

    async def test_missing_ids_return_empty(self, pg_session: AsyncSession) -> None:
        repo = StructuredExtractionRepository(pg_session)
        assert await repo.get_by_id(999999) is None
        assert await repo.get_latest_by_document(999999) is None
        items, total = await repo.list_by_document(999999)
        assert items == [] and total == 0
        assert await repo.list_by_source_extraction(999999) == []

    async def test_pagination_and_count(self, pg_session: AsyncSession) -> None:
        extraction = await _create_extraction(pg_session)
        repo = StructuredExtractionRepository(pg_session)
        created = []
        for index in range(5):
            record, _ = await repo.create(
                **_create_kwargs(
                    extraction,
                    structurer_version=f"0.{index}.0",
                    input_sha256=format(index, "064x"),
                )
            )
            created.append(record)
        await pg_session.commit()

        page_one, total = await repo.list_by_document(extraction.document_id, page=1, per_page=2)
        page_two, _ = await repo.list_by_document(extraction.document_id, page=2, per_page=2)
        page_three, _ = await repo.list_by_document(extraction.document_id, page=3, per_page=2)
        assert total == 5
        expected_order = [record.id for record in reversed(created)]
        assert [item.id for item in page_one] == expected_order[:2]
        assert [item.id for item in page_two] == expected_order[2:4]
        assert [item.id for item in page_three] == expected_order[4:]

    @pytest.mark.parametrize(("page", "per_page"), [(0, 20), (-1, 20), (1, 0), (1, 101)])
    async def test_invalid_pagination_rejected(
        self, pg_session: AsyncSession, page: int, per_page: int
    ) -> None:
        repo = StructuredExtractionRepository(pg_session)
        with pytest.raises(ValueError):
            await repo.list_by_document(1, page=page, per_page=per_page)

    async def test_list_by_source_extraction_orders_by_id(self, pg_session: AsyncSession) -> None:
        extraction = await _create_extraction(pg_session)
        repo = StructuredExtractionRepository(pg_session)
        ids = []
        for index in range(3):
            record, _ = await repo.create(
                **_create_kwargs(
                    extraction,
                    structurer_version=f"0.{index}.0",
                    input_sha256=format(index, "064x"),
                )
            )
            ids.append(record.id)
        await pg_session.commit()

        items = await repo.list_by_source_extraction(extraction.id)
        # Oldest first, regardless of created_at ordering used elsewhere.
        assert [item.id for item in items] == sorted(ids)


def _missing_extraction_kwargs() -> dict[str, object]:
    """Dedupe-key kwargs pointing at a non-existent extraction id."""
    return {
        "source_extraction_id": 999999,
        "structurer_name": "heuristic-segmenter",
        "structurer_version": "0.1.0",
        "input_sha256": _SHA_A,
        "structured_data": {},
        "warnings": [],
    }


class TestTransactionBehavior:
    async def test_caller_rollback_removes_insert(self, pg_session: AsyncSession) -> None:
        extraction = await _create_extraction(pg_session)
        source_extraction_id = extraction.id
        repo = StructuredExtractionRepository(pg_session)
        with pytest.raises(RuntimeError, match="simulated"):
            async with pg_session.begin():
                await repo.create(**_create_kwargs(extraction))
                raise RuntimeError("simulated caller failure")

        # The repository never commits, so the rollback removed the row.
        remaining = await repo.list_by_source_extraction(source_extraction_id)
        assert remaining == []

    async def test_concurrent_identical_inserts_dedupe(self, pg_session: AsyncSession) -> None:
        extraction = await _create_extraction(pg_session)
        # Two independent engines/sessions race the same dedupe key;
        # first-write-wins must leave exactly one row.
        factory = async_sessionmaker(
            create_async_engine(os.environ["TEST_DATABASE_URL"], poolclass=NullPool),
            expire_on_commit=False,
            class_=AsyncSession,
        )

        async def insert_once() -> bool:
            async with factory() as session:
                repo = StructuredExtractionRepository(session)
                async with session.begin():
                    _, inserted = await repo.create(**_create_kwargs(extraction))
                return inserted

        inserted_flags = await asyncio.gather(insert_once(), insert_once())
        assert sorted(inserted_flags) == [False, True]

        repo = StructuredExtractionRepository(pg_session)
        items = await repo.list_by_source_extraction(extraction.id)
        assert len(items) == 1
