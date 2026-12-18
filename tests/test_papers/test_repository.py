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

from researchos.papers.dto import InternalPaperDTO, PaperListSort
from researchos.papers.models import Paper
from researchos.papers.repository import PaperRepository
from researchos.workspace.models import PaperLibraryState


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


async def _add_state(
    session: AsyncSession,
    paper: Paper,
    *,
    is_favorite: bool = False,
    read_status: str = "unread",
) -> None:
    """Insert one library-state row for an existing paper."""
    session.add(
        PaperLibraryState(
            paper_id=paper.id,
            is_favorite=is_favorite,
            read_status=read_status,
        )
    )
    await session.flush()


class TestListPapersFilters:
    async def test_search_matches_title_case_insensitively(self, pg_session: AsyncSession) -> None:
        repo = PaperRepository(pg_session)
        saved = await repo.save_many(
            [
                _make_dto(external_id="W1", title="Quantum machine learning"),
                _make_dto(external_id="W2", title="Classical algorithms"),
            ]
        )
        papers, total = await repo.list_papers(page=1, per_page=10, search="QUANTUM")
        assert total == 1
        assert [p.external_id for p in papers] == ["W1"]
        assert saved[0].external_id == "W1"

    async def test_search_matches_doi(self, pg_session: AsyncSession) -> None:
        repo = PaperRepository(pg_session)
        await repo.save_many(
            [
                _make_dto(external_id="W1", title="A", doi="10.1000/special-doi"),
                _make_dto(external_id="W2", title="B", doi=None),
            ]
        )
        papers, total = await repo.list_papers(page=1, per_page=10, search="special-doi")
        assert total == 1
        assert [p.external_id for p in papers] == ["W1"]

    async def test_search_escapes_like_wildcards(self, pg_session: AsyncSession) -> None:
        repo = PaperRepository(pg_session)
        await repo.save_many(
            [
                _make_dto(external_id="W1", title="100% pure graphene"),
                _make_dto(external_id="W2", title="Anything else"),
            ]
        )
        # "%" must be matched literally, not as a wildcard.
        papers, total = await repo.list_papers(page=1, per_page=10, search="100%")
        assert total == 1
        assert [p.external_id for p in papers] == ["W1"]

    async def test_favorite_filter_treats_missing_state_as_false(
        self, pg_session: AsyncSession
    ) -> None:
        repo = PaperRepository(pg_session)
        saved = await repo.save_many(
            [_make_dto(external_id="W1", title="A"), _make_dto(external_id="W2", title="B")]
        )
        await _add_state(pg_session, saved[0], is_favorite=True)

        favorites, total = await repo.list_papers(page=1, per_page=10, is_favorite=True)
        assert total == 1
        assert [p.external_id for p in favorites] == ["W1"]

        others, total = await repo.list_papers(page=1, per_page=10, is_favorite=False)
        assert total == 1
        assert [p.external_id for p in others] == ["W2"]

    async def test_read_status_filter_treats_missing_state_as_unread(
        self, pg_session: AsyncSession
    ) -> None:
        repo = PaperRepository(pg_session)
        saved = await repo.save_many(
            [
                _make_dto(external_id="W1", title="A"),
                _make_dto(external_id="W2", title="B"),
                _make_dto(external_id="W3", title="C"),
            ]
        )
        await _add_state(pg_session, saved[0], read_status="read")
        await _add_state(pg_session, saved[1], read_status="in_progress")

        unread, total = await repo.list_papers(page=1, per_page=10, read_status="unread")
        assert total == 1
        assert [p.external_id for p in unread] == ["W3"]

        in_progress, _ = await repo.list_papers(page=1, per_page=10, read_status="in_progress")
        assert [p.external_id for p in in_progress] == ["W2"]

    async def test_count_and_pagination_apply_before_limit(self, pg_session: AsyncSession) -> None:
        repo = PaperRepository(pg_session)
        saved = await repo.save_many(
            [_make_dto(external_id=f"W{i}", title=f"Paper {i}") for i in range(1, 11)]
        )
        # Mark only the last two inserts as favorites.
        for paper in saved[-2:]:
            await _add_state(pg_session, paper, is_favorite=True)

        page1, total = await repo.list_papers(page=1, per_page=3, is_favorite=True)
        # The count reflects the filtered set (2), not the whole table (10).
        assert total == 2
        assert len(page1) == 2

        page2, total2 = await repo.list_papers(page=2, per_page=3, is_favorite=True)
        assert total2 == 2
        assert page2 == []

    async def test_combined_filters_search_and_state(self, pg_session: AsyncSession) -> None:
        repo = PaperRepository(pg_session)
        saved = await repo.save_many(
            [
                _make_dto(external_id="W1", title="Quantum A"),
                _make_dto(external_id="W2", title="Quantum B"),
            ]
        )
        await _add_state(pg_session, saved[1], is_favorite=True)

        papers, total = await repo.list_papers(
            page=1, per_page=10, search="quantum", is_favorite=True
        )
        assert total == 1
        assert [p.external_id for p in papers] == ["W2"]


class TestListPapersSorts:
    async def test_title_sort_with_id_tie_breaker(self, pg_session: AsyncSession) -> None:
        repo = PaperRepository(pg_session)
        await repo.save_many(
            [
                # Lowercase titles keep the expectation collation-independent.
                _make_dto(external_id="W1", title="alpha"),
                _make_dto(external_id="W2", title="alpha"),
                _make_dto(external_id="W3", title="beta"),
            ]
        )
        papers, total = await repo.list_papers(page=1, per_page=10, sort=PaperListSort.TITLE)
        assert total == 3
        # Equal titles are ordered deterministically by the id tie-breaker.
        assert [p.external_id for p in papers] == ["W1", "W2", "W3"]

    async def test_year_sort_places_missing_years_last(self, pg_session: AsyncSession) -> None:
        repo = PaperRepository(pg_session)
        await repo.save_many(
            [
                _make_dto(external_id="W1", title="A", publication_year=2020),
                _make_dto(external_id="W2", title="B", publication_year=None),
                _make_dto(external_id="W3", title="C", publication_year=2024),
            ]
        )
        desc, _ = await repo.list_papers(page=1, per_page=10, sort=PaperListSort.YEAR_DESC)
        assert [p.external_id for p in desc] == ["W3", "W1", "W2"]
        asc, _ = await repo.list_papers(page=1, per_page=10, sort=PaperListSort.YEAR_ASC)
        # Ascending order: 2020 before 2024; the missing year stays last.
        assert [p.external_id for p in asc] == ["W1", "W3", "W2"]

    async def test_oldest_sort_reverses_newest(self, pg_session: AsyncSession) -> None:
        repo = PaperRepository(pg_session)
        await repo.save_many(
            [_make_dto(external_id=f"W{i}", title=f"Paper {i}") for i in range(1, 4)]
        )
        papers, _ = await repo.list_papers(page=1, per_page=10, sort=PaperListSort.OLDEST)
        assert [p.external_id for p in papers] == ["W1", "W2", "W3"]


class TestGetExistingIds:
    async def test_returns_only_existing_ids(self, pg_session: AsyncSession) -> None:
        repo = PaperRepository(pg_session)
        saved = await repo.save_many([_make_dto(external_id="W1"), _make_dto(external_id="W2")])
        existing = await repo.get_existing_ids([saved[0].id, 999_999, saved[1].id])
        assert set(existing) == {saved[0].id, saved[1].id}

    async def test_empty_input_returns_empty_list(self, pg_session: AsyncSession) -> None:
        repo = PaperRepository(pg_session)
        assert await repo.get_existing_ids([]) == []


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
