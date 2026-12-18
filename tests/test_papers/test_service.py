"""Tests for PaperService.

Unit tests use a fake provider, a fake repository and a spy session that
records transaction events; no live OpenAlex HTTP calls are made. Integration
tests use the real PostgreSQL ``pg_session`` fixture with a fake provider.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.papers.dto import InternalPaperDTO, PaperListSort
from researchos.papers.models import Paper
from researchos.papers.repository import PaperRepository
from researchos.papers.service import PaperService, ServiceValidationError
from researchos.providers.base import PaperProvider
from researchos.providers.openalex import ProviderServerError


def _make_dto(external_id: str = "W1", title: str = "Paper") -> InternalPaperDTO:
    return InternalPaperDTO(
        source="openalex", external_id=external_id, title=title, doi="10.1000/x"
    )


class FakeProvider(PaperProvider):
    """Provider double recording calls and optionally failing."""

    def __init__(
        self,
        dtos: list[InternalPaperDTO] | None = None,
        total: int = 0,
        error: Exception | None = None,
        events: list[str] | None = None,
    ) -> None:
        self._dtos = dtos if dtos is not None else []
        self._total = total
        self._error = error
        self._events = events
        self.calls: list[tuple[str, int, int]] = []

    async def search(
        self, query: str, page: int = 1, per_page: int = 10
    ) -> tuple[list[InternalPaperDTO], int]:
        if self._events is not None:
            self._events.append("provider.search")
        self.calls.append((query, page, per_page))
        if self._error is not None:
            raise self._error
        return list(self._dtos), self._total


class FakeSession:
    """Spy session recording transaction lifecycle events."""

    def __init__(self, events: list[str] | None = None) -> None:
        self.events = events if events is not None else []
        self.in_transaction = False

    @asynccontextmanager
    async def begin(self) -> AsyncIterator["FakeSession"]:
        if self.in_transaction:
            raise RuntimeError("test fake: begin() while transaction open")
        self.events.append("begin")
        self.in_transaction = True
        try:
            yield self
        except BaseException:
            self.in_transaction = False
            self.events.append("rollback")
            raise
        else:
            self.in_transaction = False
            self.events.append("commit")


class FakeRepository:
    """Repository double recording batches and transaction visibility."""

    def __init__(self, session: FakeSession | None = None) -> None:
        self._session = session
        self.saved_batches: list[list[InternalPaperDTO]] = []
        self.transaction_seen: list[bool] = []
        self.save_error: Exception | None = None
        self.list_result: tuple[list[Paper], int] = ([], 0)
        self.get_result: Paper | None = None
        self.list_calls: list[tuple[int, int]] = []
        self.list_filters: dict[str, object] = {}
        self.get_calls: list[int] = []

    async def save_many(self, papers) -> list[Paper]:
        if self._session is not None:
            self.transaction_seen.append(self._session.in_transaction)
        batch = list(papers)
        self.saved_batches.append(batch)
        if self.save_error is not None:
            raise self.save_error
        return [
            Paper(id=i + 1, source=dto.source, external_id=dto.external_id, title=dto.title)
            for i, dto in enumerate(batch)
        ]

    async def get_by_id(self, paper_id: int) -> Paper | None:
        self.get_calls.append(paper_id)
        return self.get_result

    async def list_papers(
        self,
        page: int,
        per_page: int,
        *,
        search: str | None = None,
        is_favorite: bool | None = None,
        read_status: str | None = None,
        sort: object = None,
    ) -> tuple[list[Paper], int]:
        self.list_calls.append((page, per_page))
        self.list_filters = {
            "search": search,
            "is_favorite": is_favorite,
            "read_status": read_status,
            "sort": sort,
        }
        return self.list_result


def _build_service(
    provider: FakeProvider,
    session: FakeSession,
    repository: FakeRepository | None = None,
) -> tuple[PaperService, FakeRepository]:
    service = PaperService(session, provider)  # type: ignore[arg-type]
    repo = repository if repository is not None else FakeRepository(session)
    service._repository = repo
    return service, repo


class TestSearchSuccess:
    async def test_provider_called_with_expected_arguments(self) -> None:
        provider = FakeProvider(dtos=[_make_dto()], total=42)
        service, _ = _build_service(provider, FakeSession())

        await service.search_papers("quantum computing", page=2, per_page=15)

        assert provider.calls == [("quantum computing", 2, 15)]

    async def test_dtos_passed_to_repository_and_orm_records_returned(self) -> None:
        dtos = [_make_dto("W1", "One"), _make_dto("W2", "Two")]
        provider = FakeProvider(dtos=dtos, total=42)
        service, repo = _build_service(provider, FakeSession())

        result = await service.search_papers("query")

        assert repo.saved_batches == [dtos]
        assert [p.external_id for p in result.papers] == ["W1", "W2"]

    async def test_provider_total_page_and_per_page_preserved(self) -> None:
        provider = FakeProvider(dtos=[_make_dto()], total=137)
        service, _ = _build_service(provider, FakeSession())

        result = await service.search_papers("query", page=3, per_page=25)

        assert result.total == 137
        assert result.page == 3
        assert result.per_page == 25


class TestTransactionBehavior:
    async def test_provider_called_before_transaction_begins(self) -> None:
        events: list[str] = []
        provider = FakeProvider(dtos=[_make_dto()], total=1, events=events)
        session = FakeSession(events)
        service, _ = _build_service(provider, session)

        await service.search_papers("query")

        assert events[0] == "provider.search"
        assert events.index("begin") > events.index("provider.search")

    async def test_persistence_happens_inside_transaction(self) -> None:
        provider = FakeProvider(dtos=[_make_dto()], total=1)
        session = FakeSession()
        service, repo = _build_service(provider, session)

        await service.search_papers("query")

        assert repo.transaction_seen == [True]

    async def test_successful_persistence_commits(self) -> None:
        events: list[str] = []
        provider = FakeProvider(dtos=[_make_dto()], total=1, events=events)
        session = FakeSession(events)
        service, _ = _build_service(provider, session)

        await service.search_papers("query")

        assert events == ["provider.search", "begin", "commit"]
        assert session.in_transaction is False

    async def test_persistence_failure_rolls_back(self) -> None:
        events: list[str] = []
        provider = FakeProvider(dtos=[_make_dto()], total=1, events=events)
        session = FakeSession(events)
        repo = FakeRepository(session)
        repo.save_error = RuntimeError("db down")
        service, _ = _build_service(provider, session, repo)

        with pytest.raises(RuntimeError, match="db down"):
            await service.search_papers("query")

        assert events == ["provider.search", "begin", "rollback"]
        assert session.in_transaction is False

    async def test_provider_failure_does_not_start_transaction(self) -> None:
        events: list[str] = []
        provider = FakeProvider(error=ProviderServerError("upstream 500"))
        session = FakeSession(events)
        service, repo = _build_service(provider, session)

        with pytest.raises(ProviderServerError):
            await service.search_papers("query")

        assert "begin" not in events
        assert repo.saved_batches == []
        assert session.in_transaction is False

    async def test_no_transaction_open_after_success(self) -> None:
        provider = FakeProvider(dtos=[_make_dto()], total=1)
        session = FakeSession()
        service, _ = _build_service(provider, session)

        await service.search_papers("query")

        assert session.in_transaction is False


class TestEmptyResults:
    async def test_empty_provider_response_returns_empty_list_with_total(self) -> None:
        provider = FakeProvider(dtos=[], total=0)
        service, repo = _build_service(provider, FakeSession())

        result = await service.search_papers("nothing")

        assert result.papers == []
        assert result.total == 0
        # The empty batch reaches the repository, which issues no SQL for it.
        assert repo.saved_batches == [[]]


class TestLocalLibrary:
    async def test_list_papers_delegates_to_repository(self) -> None:
        paper = Paper(id=7, source="openalex", external_id="W7", title="Stored")
        provider = FakeProvider()
        session = FakeSession()
        repo = FakeRepository(session)
        repo.list_result = ([paper], 12)
        service, _ = _build_service(provider, session, repo)

        result = await service.list_papers(page=2, per_page=5)

        assert repo.list_calls == [(2, 5)]
        assert repo.list_filters == {
            "search": None,
            "is_favorite": None,
            "read_status": None,
            "sort": PaperListSort.NEWEST,
        }
        assert result.papers == [paper]
        # Local database count, not a provider count.
        assert result.total == 12
        assert result.page == 2
        assert result.per_page == 5
        # Read-only operation: no transaction opened.
        assert session.events == []
        assert provider.calls == []

    async def test_list_papers_forwards_filters_and_normalizes_search(self) -> None:
        repo = FakeRepository()
        service, _ = _build_service(FakeProvider(), FakeSession(), repo)

        await service.list_papers(
            page=1,
            per_page=10,
            search="  quantum  ",
            is_favorite=True,
            read_status="read",
            sort=PaperListSort.TITLE,
        )

        assert repo.list_filters == {
            "search": "quantum",
            "is_favorite": True,
            "read_status": "read",
            "sort": PaperListSort.TITLE,
        }

    async def test_list_papers_whitespace_only_search_is_dropped(self) -> None:
        repo = FakeRepository()
        service, _ = _build_service(FakeProvider(), FakeSession(), repo)

        await service.list_papers(search="   ")

        assert repo.list_filters["search"] is None

    async def test_list_papers_invalid_read_status_rejected(self) -> None:
        service, _ = _build_service(FakeProvider(), FakeSession())

        with pytest.raises(ServiceValidationError):
            await service.list_papers(read_status="bogus")

    async def test_get_paper_returns_existing_paper(self) -> None:
        paper = Paper(id=7, source="openalex", external_id="W7", title="Stored")
        repo = FakeRepository()
        repo.get_result = paper
        service, _ = _build_service(FakeProvider(), FakeSession(), repo)

        result = await service.get_paper(7)

        assert result is paper
        assert repo.get_calls == [7]

    async def test_get_paper_returns_none_for_missing_id(self) -> None:
        service, _ = _build_service(FakeProvider(), FakeSession())

        assert await service.get_paper(999_999) is None


class TestValidationError:
    @pytest.mark.parametrize("query", ["", "   ", "\t\n"])
    async def test_empty_or_whitespace_query_rejected(self, query: str) -> None:
        provider = FakeProvider()
        session = FakeSession()
        service, repo = _build_service(provider, session)

        with pytest.raises(ServiceValidationError):
            await service.search_papers(query)

        assert provider.calls == []
        assert repo.saved_batches == []
        assert session.events == []

    @pytest.mark.parametrize("page", [0, -1])
    async def test_invalid_page_rejected(self, page: int) -> None:
        provider = FakeProvider()
        service, _ = _build_service(provider, FakeSession())

        with pytest.raises(ServiceValidationError, match="page"):
            await service.search_papers("query", page=page)

        assert provider.calls == []

    @pytest.mark.parametrize("per_page", [0, -5])
    async def test_invalid_per_page_rejected(self, per_page: int) -> None:
        provider = FakeProvider()
        service, _ = _build_service(provider, FakeSession())

        with pytest.raises(ServiceValidationError, match="per_page"):
            await service.search_papers("query", per_page=per_page)

        assert provider.calls == []

    async def test_per_page_above_maximum_rejected(self) -> None:
        provider = FakeProvider()
        service, _ = _build_service(provider, FakeSession())

        with pytest.raises(ServiceValidationError, match="100"):
            await service.search_papers("query", per_page=101)

        assert provider.calls == []

    async def test_list_papers_validates_pagination(self) -> None:
        service, _ = _build_service(FakeProvider(), FakeSession())

        with pytest.raises(ServiceValidationError):
            await service.list_papers(page=0)
        with pytest.raises(ServiceValidationError):
            await service.list_papers(per_page=101)


class ExplodingRepository(PaperRepository):
    """Persists the batch, then fails, to verify rollback of partial writes."""

    async def save_many(self, papers) -> list[Paper]:
        await super().save_many(papers)
        raise RuntimeError("simulated persistence failure")


class TestServiceIntegration:
    """End-to-end service behavior against the real test PostgreSQL database."""

    async def test_search_persists_records(self, pg_session: AsyncSession) -> None:
        dtos = [_make_dto("W100", "One"), _make_dto("W200", "Two")]
        provider = FakeProvider(dtos=dtos, total=57)
        service = PaperService(pg_session, provider)

        result = await service.search_papers("quantum")

        assert result.total == 57
        assert [p.external_id for p in result.papers] == ["W100", "W200"]
        count = await pg_session.scalar(select(func.count()).select_from(Paper))
        assert count == 2

    async def test_repeated_search_does_not_create_duplicates(
        self, pg_session: AsyncSession
    ) -> None:
        provider = FakeProvider(dtos=[_make_dto("W300", "Stable")], total=1)
        service = PaperService(pg_session, provider)

        first = await service.search_papers("query")
        second = await service.search_papers("query")

        assert first.papers[0].id == second.papers[0].id
        count = await pg_session.scalar(select(func.count()).select_from(Paper))
        assert count == 1

    async def test_failed_transaction_leaves_no_partial_records(
        self, pg_session: AsyncSession
    ) -> None:
        dtos = [_make_dto("W400", "A"), _make_dto("W401", "B")]
        provider = FakeProvider(dtos=dtos, total=2)
        service = PaperService(pg_session, provider)
        service._repository = ExplodingRepository(pg_session)

        with pytest.raises(RuntimeError, match="simulated persistence failure"):
            await service.search_papers("query")

        count = await pg_session.scalar(select(func.count()).select_from(Paper))
        assert count == 0

    async def test_local_listing_returns_persisted_records(self, pg_session: AsyncSession) -> None:
        dtos = [_make_dto(f"W{i}", f"Paper {i}") for i in range(1, 4)]
        provider = FakeProvider(dtos=dtos, total=999)
        service = PaperService(pg_session, provider)
        await service.search_papers("query")

        result = await service.list_papers(page=1, per_page=2)

        # Local count, not the provider total.
        assert result.total == 3
        assert len(result.papers) == 2
        assert result.page == 1
        assert result.per_page == 2
        persisted = {p.external_id for p in result.papers}
        assert persisted.issubset({"W1", "W2", "W3"})
