"""PostgreSQL integration tests for PaperRepository.

All tests run against the real test PostgreSQL database via the ``pg_session``
fixture (never SQLite). Transaction commits inside tests are performed by the
tests themselves because the repository never commits; the future service layer
owns write transactions in production code.
"""

import asyncio
from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from researchos.papers.dto import InternalPaperDTO
from researchos.papers.models import Paper
from researchos.papers.repository import PaperRepository


def _make_dto(
    *,
    source: str = "openalex",
    external_id: str = "W1",
    title: str = "Default Title",
    doi: str | None = None,
    publication_year: int | None = None,
    publication_date: date | None = None,
    abstract: str | None = None,
    authors: list[dict[str, Any]] | None = None,
    raw_metadata: dict[str, Any] | None = None,
) -> InternalPaperDTO:
    return InternalPaperDTO(
        source=source,
        external_id=external_id,
        title=title,
        doi=doi,
        publication_year=publication_year,
        publication_date=publication_date,
        abstract=abstract,
        authors=authors if authors is not None else [],
        raw_metadata=raw_metadata if raw_metadata is not None else {},
    )


class TestSaveMany:
    async def test_empty_input_returns_empty_list(self, pg_session: AsyncSession) -> None:
        repo = PaperRepository(pg_session)
        result = await repo.save_many([])
        assert result == []
        count = await pg_session.scalar(select(func.count()).select_from(Paper))
        assert count == 0

    async def test_insert_single_paper(self, pg_session: AsyncSession) -> None:
        repo = PaperRepository(pg_session)
        dto = _make_dto(
            external_id="W100",
            title="Quantum Everything",
            doi="10.1000/quantum",
            publication_year=2023,
            publication_date=date(2023, 5, 1),
            abstract="An abstract.",
        )
        saved = await repo.save_many([dto])
        assert len(saved) == 1
        paper = saved[0]
        assert paper.source == "openalex"
        assert paper.external_id == "W100"
        assert paper.title == "Quantum Everything"
        assert paper.doi == "10.1000/quantum"
        assert paper.publication_year == 2023
        assert paper.publication_date == date(2023, 5, 1)
        assert paper.abstract == "An abstract."

    async def test_insert_multiple_papers(self, pg_session: AsyncSession) -> None:
        repo = PaperRepository(pg_session)
        dtos = [_make_dto(external_id=f"W{i}", title=f"Paper {i}") for i in range(1, 4)]
        saved = await repo.save_many(dtos)
        assert len(saved) == 3
        count = await pg_session.scalar(select(func.count()).select_from(Paper))
        assert count == 3

    async def test_duplicate_keys_in_same_batch_keep_first_occurrence(
        self, pg_session: AsyncSession
    ) -> None:
        repo = PaperRepository(pg_session)
        first = _make_dto(external_id="W200", title="First")
        second = _make_dto(external_id="W200", title="Second")
        saved = await repo.save_many([first, second])
        assert len(saved) == 1
        assert saved[0].title == "First"
        count = await pg_session.scalar(select(func.count()).select_from(Paper))
        assert count == 1

    async def test_repeated_save_is_idempotent(self, pg_session: AsyncSession) -> None:
        repo = PaperRepository(pg_session)
        dto = _make_dto(external_id="W300", title="Original")
        first = await repo.save_many([dto])
        second = await repo.save_many([dto])
        assert first[0].id == second[0].id
        count = await pg_session.scalar(select(func.count()).select_from(Paper))
        assert count == 1

    async def test_first_write_wins_does_not_overwrite_existing(
        self, pg_session: AsyncSession
    ) -> None:
        repo = PaperRepository(pg_session)
        original = _make_dto(external_id="W400", title="Original Title", abstract="Original")
        updated = _make_dto(external_id="W400", title="Changed Title", abstract="Changed")
        saved = await repo.save_many([original])
        saved_id = saved[0].id
        again = await repo.save_many([updated])
        assert again[0].id == saved_id
        assert again[0].title == "Original Title"
        assert again[0].abstract == "Original"

    async def test_returned_records_follow_input_order(self, pg_session: AsyncSession) -> None:
        repo = PaperRepository(pg_session)
        # Sorted key order (insert order) differs from input order deliberately.
        dtos = [
            _make_dto(external_id="W9", title="C"),
            _make_dto(external_id="W3", title="A"),
            _make_dto(external_id="W6", title="B"),
        ]
        saved = await repo.save_many(dtos)
        assert [p.external_id for p in saved] == ["W9", "W3", "W6"]
        assert [p.title for p in saved] == ["C", "A", "B"]

    async def test_jsonb_fields_are_preserved(self, pg_session: AsyncSession) -> None:
        repo = PaperRepository(pg_session)
        authors = [
            {"name": "Alice", "external_id": "A1"},
            {"name": None, "external_id": None},
        ]
        raw = {
            "id": "https://openalex.org/W500",
            "unknown_field": {"nested": [1, 2, {"deep": "value"}]},
            "unicode": "привет",
        }
        dto = _make_dto(external_id="W500", authors=authors, raw_metadata=raw)
        saved = await repo.save_many([dto])
        fetched = await pg_session.get(Paper, saved[0].id)
        assert fetched is not None
        assert fetched.authors == authors
        assert fetched.raw_metadata == raw

    async def test_same_external_id_different_sources_stay_separate(
        self, pg_session: AsyncSession
    ) -> None:
        repo = PaperRepository(pg_session)
        openalex_dto = _make_dto(source="openalex", external_id="X1", title="From OpenAlex")
        arxiv_dto = _make_dto(source="arxiv", external_id="X1", title="From arXiv")
        saved = await repo.save_many([openalex_dto, arxiv_dto])
        assert len(saved) == 2
        count = await pg_session.scalar(select(func.count()).select_from(Paper))
        assert count == 2

    async def test_duplicate_doi_with_different_external_ids_allowed(
        self, pg_session: AsyncSession
    ) -> None:
        repo = PaperRepository(pg_session)
        first = _make_dto(external_id="W600", title="First", doi="10.1000/shared")
        second = _make_dto(external_id="W601", title="Second", doi="10.1000/shared")
        saved = await repo.save_many([first, second])
        assert len(saved) == 2
        assert saved[0].doi == saved[1].doi == "10.1000/shared"


class TestGetById:
    async def test_existing_id_returns_paper(self, pg_session: AsyncSession) -> None:
        repo = PaperRepository(pg_session)
        saved = await repo.save_many([_make_dto(external_id="W700", title="Findable")])
        paper = await repo.get_by_id(saved[0].id)
        assert paper is not None
        assert paper.external_id == "W700"
        assert paper.title == "Findable"

    async def test_missing_id_returns_none(self, pg_session: AsyncSession) -> None:
        repo = PaperRepository(pg_session)
        assert await repo.get_by_id(999_999) is None


class TestListPapers:
    async def test_empty_database(self, pg_session: AsyncSession) -> None:
        repo = PaperRepository(pg_session)
        papers, total = await repo.list_papers(page=1, per_page=10)
        assert papers == []
        assert total == 0

    async def test_total_count_independent_of_pagination(self, pg_session: AsyncSession) -> None:
        repo = PaperRepository(pg_session)
        dtos = [_make_dto(external_id=f"W{i}", title=f"Paper {i}") for i in range(1, 6)]
        await repo.save_many(dtos)
        _, total = await repo.list_papers(page=1, per_page=2)
        assert total == 5
        _, total_other_page = await repo.list_papers(page=3, per_page=2)
        assert total_other_page == 5

    async def test_first_and_subsequent_pages(self, pg_session: AsyncSession) -> None:
        repo = PaperRepository(pg_session)
        dtos = [_make_dto(external_id=f"W{i}", title=f"Paper {i}") for i in range(1, 6)]
        await repo.save_many(dtos)

        first_page, total = await repo.list_papers(page=1, per_page=2)
        assert total == 5
        # Insertion order is W1..W5; ordering is created_at DESC, id DESC.
        assert [p.external_id for p in first_page] == ["W5", "W4"]

        second_page, _ = await repo.list_papers(page=2, per_page=2)
        assert [p.external_id for p in second_page] == ["W3", "W2"]

        third_page, _ = await repo.list_papers(page=3, per_page=2)
        assert [p.external_id for p in third_page] == ["W1"]

    async def test_stable_ordering_for_equal_created_at(self, pg_session: AsyncSession) -> None:
        repo = PaperRepository(pg_session)
        # One bulk insert: all rows share the transaction timestamp, so the
        # id DESC tie-breaker must decide the order deterministically.
        dtos = [_make_dto(external_id=f"W{i}", title=f"Paper {i}") for i in range(1, 4)]
        await repo.save_many(dtos)
        papers, total = await repo.list_papers(page=1, per_page=10)
        assert total == 3
        assert [p.id for p in papers] == sorted((p.id for p in papers), reverse=True)
        assert [p.external_id for p in papers] == ["W3", "W2", "W1"]
        # Repeated listing is stable.
        again, _ = await repo.list_papers(page=1, per_page=10)
        assert [p.id for p in again] == [p.id for p in papers]


class TestConcurrentSaves:
    async def test_concurrent_saves_same_key_create_single_record(
        self, pg_session: AsyncSession, migrated_test_database: str
    ) -> None:
        """Two independent sessions racing on the same key must not error.

        Each task commits inside its own coroutine: ON CONFLICT DO NOTHING
        blocks the loser until the winner commits, so committing only after
        gathering would deadlock.
        """
        dto = _make_dto(external_id="W800", title="Contended Paper")

        engine_b = create_async_engine(migrated_test_database, poolclass=NullPool)
        factory_b = async_sessionmaker(engine_b, expire_on_commit=False, class_=AsyncSession)

        async def save_and_commit(session: AsyncSession) -> list[Paper]:
            saved = await PaperRepository(session).save_many([dto])
            await session.commit()
            return saved

        async def run_on_independent_session() -> list[Paper]:
            async with factory_b() as session_b:
                return await save_and_commit(session_b)

        try:
            saved_primary, saved_other = await asyncio.gather(
                save_and_commit(pg_session),
                run_on_independent_session(),
            )
        finally:
            await engine_b.dispose()

        assert len(saved_primary) == 1
        assert len(saved_other) == 1
        # Both callers resolved to the same persisted record.
        assert saved_primary[0].id == saved_other[0].id
        # Exactly one row exists.
        count = await pg_session.scalar(select(func.count()).select_from(Paper))
        assert count == 1
        # Both callers can retrieve the persisted record.
        fetched = await pg_session.get(Paper, saved_primary[0].id)
        assert fetched is not None
        assert fetched.title == "Contended Paper"
