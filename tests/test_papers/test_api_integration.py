"""PostgreSQL integration tests for the Paper Discovery API.

Requires the dedicated ``TEST_DATABASE_URL`` infrastructure from
``tests/test_papers/conftest.py`` (skipped when unset). A fake provider
supplies DTOs; persistence goes through the real ``PaperRepository`` and
the real ``PaperService`` transaction logic. No live OpenAlex calls.
"""

from collections.abc import AsyncIterator, Sequence
from datetime import date, datetime

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.api.deps import get_paper_service
from researchos.main import create_app
from researchos.papers.dto import InternalPaperDTO
from researchos.papers.models import Paper
from researchos.papers.repository import PaperRepository
from researchos.papers.service import PaperService
from researchos.providers.base import PaperProvider


def _make_dto(
    external_id: str = "W1",
    title: str = "Example paper",
    **overrides: object,
) -> InternalPaperDTO:
    fields: dict[str, object] = {
        "source": "openalex",
        "external_id": external_id,
        "title": title,
        "doi": None,
        "publication_year": None,
        "publication_date": None,
        "abstract": None,
        "authors": [{"name": "Example Author", "external_id": "A123"}],
        "raw_metadata": {"upstream_payload": "must-not-appear"},
    }
    fields.update(overrides)
    return InternalPaperDTO(**fields)  # type: ignore[arg-type]


class FakeProvider(PaperProvider):
    """Provider double returning preset DTOs; never calls OpenAlex."""

    def __init__(self, dtos: list[InternalPaperDTO] | None = None, total: int = 0) -> None:
        self._dtos = dtos if dtos is not None else []
        self._total = total

    async def search(
        self, query: str, page: int = 1, per_page: int = 10
    ) -> tuple[list[InternalPaperDTO], int]:
        return list(self._dtos), self._total


class ExplodingRepository(PaperRepository):
    """Persists the batch, then fails, to verify rollback of partial writes."""

    async def save_many(self, papers: Sequence[InternalPaperDTO]) -> list[Paper]:
        await super().save_many(papers)
        raise RuntimeError("simulated persistence failure")


@pytest.fixture
async def pg_client(
    pg_session: AsyncSession,
) -> AsyncIterator[tuple[AsyncClient, PaperService]]:
    """API client wired to a real service on the migrated test database."""
    provider = FakeProvider()
    service = PaperService(pg_session, provider)
    app = create_app()
    app.state.provider = provider

    async def override_get_paper_service() -> AsyncIterator[PaperService]:
        yield service

    app.dependency_overrides[get_paper_service] = override_get_paper_service
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, service


class TestSearchPersistence:
    async def test_search_persists_papers(self, pg_client) -> None:
        client, service = pg_client
        service._provider = FakeProvider(
            dtos=[_make_dto("W100", "One"), _make_dto("W200", "Two")], total=57
        )

        response = await client.post("/api/v1/papers/search", json={"query": "quantum"})

        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 57
        assert [item["external_id"] for item in data["items"]] == ["W100", "W200"]
        count = await service._session.scalar(select(func.count()).select_from(Paper))
        assert count == 2

    async def test_repeated_search_does_not_create_duplicates(self, pg_client) -> None:
        client, service = pg_client
        service._provider = FakeProvider(dtos=[_make_dto("W300", "Stable")], total=1)

        first = await client.post("/api/v1/papers/search", json={"query": "query"})
        second = await client.post("/api/v1/papers/search", json={"query": "query"})

        assert first.status_code == 200
        assert second.status_code == 200
        assert first.json()["items"][0]["id"] == second.json()["items"][0]["id"]
        count = await service._session.scalar(select(func.count()).select_from(Paper))
        assert count == 1

    async def test_failed_persistence_rolls_back(self, pg_client) -> None:
        client, service = pg_client
        service._provider = FakeProvider(
            dtos=[_make_dto("W400", "A"), _make_dto("W401", "B")], total=2
        )
        service._repository = ExplodingRepository(service._session)

        with pytest.raises(RuntimeError, match="simulated persistence failure"):
            await client.post("/api/v1/papers/search", json={"query": "query"})

        count = await service._session.scalar(select(func.count()).select_from(Paper))
        assert count == 0


class TestLocalLibraryEndpoints:
    async def test_list_returns_persisted_papers(self, pg_client) -> None:
        client, service = pg_client
        service._provider = FakeProvider(
            dtos=[_make_dto(f"W{i}", f"Paper {i}") for i in range(1, 4)], total=999
        )
        await client.post("/api/v1/papers/search", json={"query": "query"})

        response = await client.get("/api/v1/papers?page=1&per_page=2")

        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 3
        assert len(data["items"]) == 2
        assert {item["external_id"] for item in data["items"]} <= {"W1", "W2", "W3"}

    async def test_get_returns_persisted_record(self, pg_client) -> None:
        client, service = pg_client
        service._provider = FakeProvider(
            dtos=[_make_dto("W500", "Stored", doi="10.1000/stored")], total=1
        )
        search_response = await client.post("/api/v1/papers/search", json={"query": "query"})
        paper_id = search_response.json()["items"][0]["id"]

        response = await client.get(f"/api/v1/papers/{paper_id}")

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == paper_id
        assert data["external_id"] == "W500"
        assert data["doi"] == "10.1000/stored"

    async def test_get_missing_paper_returns_404(self, pg_client) -> None:
        client, _ = pg_client
        response = await client.get("/api/v1/papers/999999")
        assert response.status_code == 404


class TestResponseSerialization:
    async def test_serialization_contract(self, pg_client) -> None:
        client, service = pg_client
        service._provider = FakeProvider(
            dtos=[
                _make_dto(
                    "W600",
                    "Квантавыя навучанне — Ünïcødé Tïtlé",
                    publication_year=2025,
                    publication_date=date(2025, 3, 15),
                    abstract="Абстракт с Unicode",
                    authors=[{"name": "Юникод Аўтар", "external_id": "A600"}],
                    raw_metadata={"secret_payload": "never-expose"},
                )
            ],
            total=1,
        )

        response = await client.post("/api/v1/papers/search", json={"query": "unicode"})

        assert response.status_code == 200
        item = response.json()["items"][0]
        assert item["title"] == "Квантавыя навучанне — Ünïcødé Tïtlé"
        assert item["authors"] == [{"name": "Юникод Аўтар", "author_id": "A600"}]
        assert item["abstract"] == "Абстракт с Unicode"
        # Nullable fields serialize as null; DOI stays prefix-free.
        assert item["doi"] is None
        assert item["publication_year"] == 2025
        assert item["publication_date"] == "2025-03-15"
        # raw_metadata must never appear in the public response.
        assert "raw_metadata" not in item
        assert "never-expose" not in response.text
        # Standard Pydantic datetime serialization of tz-aware UTC values
        # (no custom conversion is applied by the application).
        for field in ("created_at", "updated_at"):
            parsed = datetime.fromisoformat(item[field].replace("Z", "+00:00"))
            assert parsed.tzinfo is not None
