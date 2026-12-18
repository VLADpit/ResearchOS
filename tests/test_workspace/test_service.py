"""Unit tests of ``PaperLibraryStateService`` with doubled session/repositories.

No database access: the service is exercised with in-memory doubles, mirroring
``tests/test_papers/test_api.py``.
"""

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import pytest

from researchos.papers.models import Paper
from researchos.workspace.dto import PaperLibraryStateDTO
from researchos.workspace.exceptions import PaperNotFoundError
from researchos.workspace.models import PaperLibraryState, ReadStatus
from researchos.workspace.service import PaperLibraryStateService


def _make_paper(paper_id: int = 1) -> Paper:
    return Paper(
        id=paper_id,
        source="openalex",
        external_id=f"W{paper_id}",
        title="Example paper",
        doi=None,
        publication_year=None,
        publication_date=None,
        abstract=None,
        authors=[],
        raw_metadata={},
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        updated_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def _make_state(
    paper_id: int = 1,
    *,
    is_favorite: bool = False,
    read_status: str = "unread",
) -> PaperLibraryState:
    return PaperLibraryState(
        paper_id=paper_id,
        is_favorite=is_favorite,
        read_status=read_status,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        updated_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


class FakeSession:
    """Minimal session double supporting the service's ``session.begin()``."""

    @asynccontextmanager
    async def begin(self) -> AsyncIterator["FakeSession"]:
        yield self


class FakePaperRepository:
    def __init__(self, paper: Paper | None = None, existing_ids: set[int] | None = None) -> None:
        self._paper = paper
        self._existing_ids = existing_ids

    async def get_by_id(self, paper_id: int) -> Paper | None:
        return self._paper

    async def get_existing_ids(self, paper_ids: Sequence[int]) -> list[int]:
        if self._existing_ids is None:
            # Mirror the real semantics on top of the single-paper double.
            return [paper_id for paper_id in paper_ids if self._paper is not None]
        return [paper_id for paper_id in paper_ids if paper_id in self._existing_ids]


class FakeLibraryStateRepository:
    def __init__(self, state: PaperLibraryState | None = None) -> None:
        self._state = state
        self.create_calls: list[tuple[int, bool, str]] = []
        self.update_calls: list[tuple[int, bool | None, str | None]] = []
        self.get_states_calls: list[Sequence[int]] = []

    async def get_state(self, paper_id: int) -> PaperLibraryState | None:
        return self._state

    async def get_states(self, paper_ids: Sequence[int]) -> dict[int, PaperLibraryState]:
        self.get_states_calls.append(paper_ids)
        if self._state is None:
            return {}
        return {paper_id: self._state for paper_id in paper_ids if paper_id == self._state.paper_id}

    async def create_state(
        self,
        paper_id: int,
        *,
        is_favorite: bool = False,
        read_status: str = "unread",
    ) -> PaperLibraryState:
        self.create_calls.append((paper_id, is_favorite, read_status))
        self._state = PaperLibraryState(
            paper_id=paper_id,
            is_favorite=is_favorite,
            read_status=read_status,
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
            updated_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
        return self._state

    async def update_state(
        self,
        paper_id: int,
        *,
        is_favorite: bool | None = None,
        read_status: str | None = None,
    ) -> PaperLibraryState | None:
        self.update_calls.append((paper_id, is_favorite, read_status))
        if self._state is None:
            return None
        self._state = PaperLibraryState(
            paper_id=self._state.paper_id,
            is_favorite=(is_favorite if is_favorite is not None else self._state.is_favorite),
            read_status=(read_status if read_status is not None else self._state.read_status),
            created_at=self._state.created_at,
            updated_at=datetime(2026, 6, 1, tzinfo=UTC),
        )
        return self._state


def _build_service(
    paper: Paper | None = None,
    state: PaperLibraryState | None = None,
) -> PaperLibraryStateService:
    service = PaperLibraryStateService(FakeSession())
    service._papers = FakePaperRepository(paper)
    service._repository = FakeLibraryStateRepository(state)
    return service


class TestGetLibraryState:
    async def test_returns_defaults_without_creating_a_row(self) -> None:
        service = _build_service(paper=_make_paper())

        dto = await service.get_library_state(1)

        assert dto == PaperLibraryStateDTO(paper_id=1, is_favorite=False, read_status="unread")
        assert service._repository.create_calls == []

    async def test_returns_persisted_state(self) -> None:
        state = _make_state(is_favorite=True, read_status="read")
        service = _build_service(paper=_make_paper(), state=state)

        dto = await service.get_library_state(1)

        assert dto == PaperLibraryStateDTO(paper_id=1, is_favorite=True, read_status="read")

    async def test_raises_when_paper_does_not_exist(self) -> None:
        service = _build_service(paper=None)

        with pytest.raises(PaperNotFoundError):
            await service.get_library_state(999999)


class TestUpdateLibraryState:
    async def test_creates_row_on_first_change(self) -> None:
        service = _build_service(paper=_make_paper())

        dto = await service.update_library_state(1, is_favorite=True)

        assert dto == PaperLibraryStateDTO(paper_id=1, is_favorite=True, read_status="unread")
        assert service._repository.create_calls == [(1, True, "unread")]
        assert service._repository.update_calls == []

    async def test_creates_row_with_defaults_for_empty_patch(self) -> None:
        service = _build_service(paper=_make_paper())

        await service.update_library_state(1)

        assert service._repository.create_calls == [(1, False, "unread")]

    async def test_partial_patch_does_not_reset_other_fields(self) -> None:
        state = _make_state(is_favorite=False, read_status="read")
        service = _build_service(paper=_make_paper(), state=state)

        dto = await service.update_library_state(1, is_favorite=True)

        assert dto == PaperLibraryStateDTO(paper_id=1, is_favorite=True, read_status="read")
        assert service._repository.update_calls == [(1, True, None)]
        assert service._repository.create_calls == []

    @pytest.mark.parametrize(
        "read_status", [ReadStatus.UNREAD, ReadStatus.IN_PROGRESS, ReadStatus.READ]
    )
    async def test_read_status_accepts_every_valid_value(self, read_status: str) -> None:
        service = _build_service(paper=_make_paper())

        dto = await service.update_library_state(1, read_status=read_status)

        assert dto.read_status == read_status

    async def test_repeated_patch_with_same_values_is_idempotent(self) -> None:
        service = _build_service(paper=_make_paper())

        first = await service.update_library_state(1, is_favorite=True, read_status="in_progress")
        second = await service.update_library_state(1, is_favorite=True, read_status="in_progress")

        assert first == second
        # First call creates the row; the repeated call updates it with the
        # same values — the resulting state is unchanged (idempotent).
        assert service._repository.update_calls == [(1, True, "in_progress")]
        assert service._repository.create_calls == [(1, True, "in_progress")]

    async def test_raises_when_paper_does_not_exist(self) -> None:
        service = _build_service(paper=None)

        with pytest.raises(PaperNotFoundError):
            await service.update_library_state(999999, is_favorite=True)


class TestGetLibraryStatesBatch:
    async def test_returns_defaults_for_papers_without_state_rows(self) -> None:
        service = _build_service(paper=_make_paper(), state=None)

        dtos = await service.get_library_states([1, 2])

        assert dtos == [PaperLibraryStateDTO(paper_id=1), PaperLibraryStateDTO(paper_id=2)]
        # The bulk lookup ran as a single repository query, not N+1.
        assert len(service._repository.get_states_calls) == 1

    async def test_returns_persisted_state_when_row_exists(self) -> None:
        service = _build_service(
            paper=_make_paper(),
            state=_make_state(paper_id=2, is_favorite=True, read_status="read"),
        )

        dtos = await service.get_library_states([1, 2])

        assert dtos == [
            PaperLibraryStateDTO(paper_id=1),
            PaperLibraryStateDTO(paper_id=2, is_favorite=True, read_status="read"),
        ]

    async def test_omits_unknown_paper_ids(self) -> None:
        service = _build_service(
            paper=_make_paper(),
            state=None,
        )
        service._papers = FakePaperRepository(existing_ids={1})

        dtos = await service.get_library_states([1, 999999])

        assert dtos == [PaperLibraryStateDTO(paper_id=1)]

    async def test_collapses_duplicates_keeping_first_occurrence(self) -> None:
        service = _build_service(
            paper=_make_paper(),
            state=_make_state(paper_id=2, is_favorite=True),
        )
        service._papers = FakePaperRepository(existing_ids={2, 1})

        dtos = await service.get_library_states([2, 1, 2])

        assert [dto.paper_id for dto in dtos] == [2, 1]

    async def test_empty_input_returns_empty_list_without_queries(self) -> None:
        service = _build_service(paper=_make_paper(), state=None)

        assert await service.get_library_states([]) == []
        assert service._repository.get_states_calls == []
