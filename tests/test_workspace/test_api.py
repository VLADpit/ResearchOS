"""API-level tests for the library-state endpoints.

Uses in-memory doubles for the session and repository: no database access.
The ``get_workspace_service`` dependency is overridden with a pre-built
service, mirroring ``tests/test_papers/test_api.py``.
"""

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from researchos.api.deps import get_workspace_service
from researchos.main import create_app
from researchos.papers.models import Paper
from researchos.workspace.dto import PaperLibraryStateDTO
from researchos.workspace.models import PaperLibraryState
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
    def __init__(self, paper: Paper | None = None) -> None:
        self._paper = paper

    async def get_by_id(self, paper_id: int) -> Paper | None:
        return self._paper

    async def get_existing_ids(self, paper_ids: Sequence[int]) -> list[int]:
        return [paper_id for paper_id in paper_ids if self._paper is not None]


class FakeLibraryStateRepository:
    def __init__(self, state: PaperLibraryState | None = None) -> None:
        self._state = state
        self.create_calls: list[tuple[int, bool, str]] = []
        self.update_calls: list[tuple[int, bool | None, str | None]] = []

    async def get_state(self, paper_id: int) -> PaperLibraryState | None:
        return self._state

    async def get_states(self, paper_ids: Sequence[int]) -> dict[int, PaperLibraryState]:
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


def _build_app(
    paper: Paper | None = None,
    state: PaperLibraryState | None = None,
) -> tuple[FastAPI, PaperLibraryStateService]:
    service = _build_service(paper, state)
    app = create_app()

    async def override_get_workspace_service() -> AsyncIterator[PaperLibraryStateService]:
        yield service

    app.dependency_overrides[get_workspace_service] = override_get_workspace_service
    return app, service


def _to_dto_response(dto: PaperLibraryStateDTO) -> dict[str, object]:
    return {
        "paper_id": dto.paper_id,
        "is_favorite": dto.is_favorite,
        "read_status": dto.read_status,
    }


class TestGetEndpoint:
    async def test_returns_defaults_for_existing_paper_without_state(self) -> None:
        app, _ = _build_app(paper=_make_paper())
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/papers/1/library-state")

        assert response.status_code == 200
        assert response.json() == _to_dto_response(PaperLibraryStateDTO(paper_id=1))

    async def test_returns_persisted_state(self) -> None:
        state = _make_state(is_favorite=True, read_status="in_progress")
        app, _ = _build_app(paper=_make_paper(), state=state)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/papers/1/library-state")

        assert response.status_code == 200
        assert response.json() == _to_dto_response(
            PaperLibraryStateDTO(paper_id=1, is_favorite=True, read_status="in_progress")
        )

    async def test_returns_404_for_unknown_paper(self) -> None:
        app, _ = _build_app()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/papers/42/library-state")

        assert response.status_code == 404
        assert response.json()["detail"] == "Paper not found."


class TestPatchEndpoint:
    async def test_patch_creates_row_on_first_change(self) -> None:
        app, service = _build_app(paper=_make_paper())
        repository = service._repository
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.patch(
                "/api/v1/papers/1/library-state", json={"is_favorite": True}
            )

        assert response.status_code == 200
        assert response.json() == _to_dto_response(
            PaperLibraryStateDTO(paper_id=1, is_favorite=True, read_status="unread")
        )
        assert repository.create_calls == [(1, True, "unread")]
        assert repository.update_calls == []

    async def test_patch_updates_only_provided_fields(self) -> None:
        state = _make_state(is_favorite=False, read_status="read")
        app, service = _build_app(paper=_make_paper(), state=state)
        repository = service._repository
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.patch(
                "/api/v1/papers/1/library-state", json={"is_favorite": True}
            )

        assert response.status_code == 200
        assert response.json() == _to_dto_response(
            PaperLibraryStateDTO(paper_id=1, is_favorite=True, read_status="read")
        )
        assert repository.update_calls == [(1, True, None)]

    @pytest.mark.parametrize("read_status", ["unread", "in_progress", "read"])
    async def test_patch_accepts_every_valid_read_status(self, read_status: str) -> None:
        app, _ = _build_app(paper=_make_paper())
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.patch(
                "/api/v1/papers/1/library-state",
                json={"read_status": read_status},
            )

        assert response.status_code == 200
        assert response.json()["read_status"] == read_status

    async def test_patch_rejected_when_body_is_empty(self) -> None:
        app, _ = _build_app(paper=_make_paper())
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.patch("/api/v1/papers/1/library-state", json={})

        assert response.status_code == 422

    async def test_patch_rejected_for_invalid_read_status(self) -> None:
        app, _ = _build_app(paper=_make_paper())
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.patch(
                "/api/v1/papers/1/library-state", json={"read_status": "bogus"}
            )

        assert response.status_code == 422

    async def test_repeated_patch_is_idempotent(self) -> None:
        app, _ = _build_app(paper=_make_paper())
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            first = await client.patch(
                "/api/v1/papers/1/library-state",
                json={"is_favorite": True, "read_status": "read"},
            )
            second = await client.patch(
                "/api/v1/papers/1/library-state",
                json={"is_favorite": True, "read_status": "read"},
            )

        assert first.status_code == 200
        assert second.status_code == 200
        assert (
            first.json()
            == second.json()
            == _to_dto_response(
                PaperLibraryStateDTO(paper_id=1, is_favorite=True, read_status="read")
            )
        )

    async def test_patch_returns_404_for_unknown_paper(self) -> None:
        app, _ = _build_app()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.patch(
                "/api/v1/papers/42/library-state", json={"is_favorite": True}
            )

        assert response.status_code == 404
        assert response.json()["detail"] == "Paper not found."


class TestBatchEndpoint:
    async def test_returns_states_for_requested_papers(self) -> None:
        state = _make_state(paper_id=1, is_favorite=True, read_status="in_progress")
        app, _ = _build_app(paper=_make_paper(), state=state)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/papers/library-states?paper_ids=1&paper_ids=2")

        # 200 (not 422) proves the static route wins over /papers/{paper_id}.
        # Paper 2 has no state row in this double, so it comes back with defaults.
        assert response.status_code == 200
        assert response.json() == {
            "items": [
                _to_dto_response(
                    PaperLibraryStateDTO(paper_id=1, is_favorite=True, read_status="in_progress")
                ),
                _to_dto_response(PaperLibraryStateDTO(paper_id=2)),
            ]
        }

    async def test_returns_defaults_for_papers_without_state_rows(self) -> None:
        app, _ = _build_app(paper=_make_paper(), state=None)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/papers/library-states?paper_ids=7")

        assert response.status_code == 200
        assert response.json() == {"items": [_to_dto_response(PaperLibraryStateDTO(paper_id=7))]}

    async def test_repeated_query_params_are_accepted(self) -> None:
        app, _ = _build_app(paper=_make_paper(), state=None)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/papers/library-states?paper_ids=1&paper_ids=2")

        assert response.status_code == 200
        assert [item["paper_id"] for item in response.json()["items"]] == [1, 2]

    async def test_empty_paper_ids_rejected(self) -> None:
        app, _ = _build_app(paper=_make_paper())
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/papers/library-states?paper_ids=")
        assert response.status_code == 422

    async def test_missing_paper_ids_rejected(self) -> None:
        app, _ = _build_app(paper=_make_paper())
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/papers/library-states")
        assert response.status_code == 422

    async def test_non_integer_paper_id_rejected(self) -> None:
        app, _ = _build_app(paper=_make_paper())
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/papers/library-states?paper_ids=abc")
        assert response.status_code == 422
