"""API-level tests for the Paper Discovery endpoints.

Uses a fake provider and in-memory doubles for the session and repository:
no database access and no live OpenAlex calls. The ``get_paper_service``
dependency is overridden with a pre-built service; the health-test
``mock_session`` fixture is deliberately NOT reused because an AsyncMock
cannot back the real ``session.begin()`` transaction used by the service.
"""

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from researchos.api.deps import get_paper_service
from researchos.main import create_app
from researchos.papers.dto import InternalPaperDTO, PaperListSort, PaperSearchResult
from researchos.papers.models import Paper
from researchos.papers.service import PaperService, ServiceValidationError
from researchos.providers.base import PaperProvider
from researchos.providers.openalex import (
    ProviderAuthError,
    ProviderClientError,
    ProviderError,
    ProviderRateLimitError,
    ProviderServerError,
    ProviderUnavailableError,
)


def _make_paper(**overrides: object) -> Paper:
    """Build an in-memory ORM record with all serialized fields populated."""
    fields: dict[str, object] = {
        "id": 1,
        "source": "openalex",
        "external_id": "W123456789",
        "title": "Example paper",
        "doi": None,
        "publication_year": None,
        "publication_date": None,
        "abstract": None,
        "authors": [{"name": "Example Author", "external_id": "A123"}],
        "raw_metadata": {"upstream": "raw-provider-payload"},
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
        "updated_at": datetime(2026, 1, 1, tzinfo=UTC),
    }
    fields.update(overrides)
    return Paper(**fields)


class FakeProvider(PaperProvider):
    """Provider double recording calls and optionally failing."""

    def __init__(
        self,
        dtos: list[InternalPaperDTO] | None = None,
        total: int = 0,
        error: Exception | None = None,
    ) -> None:
        self._dtos = dtos if dtos is not None else []
        self._total = total
        self._error = error
        self.calls: list[tuple[str, int, int]] = []

    async def search(
        self, query: str, page: int = 1, per_page: int = 10
    ) -> tuple[list[InternalPaperDTO], int]:
        self.calls.append((query, page, per_page))
        if self._error is not None:
            raise self._error
        return list(self._dtos), self._total


class FakeSession:
    """Minimal session double supporting the service transaction context."""

    @asynccontextmanager
    async def begin(self) -> AsyncIterator["FakeSession"]:
        yield self


class FakeRepository:
    """Repository double returning preset results without SQL."""

    def __init__(
        self,
        saved_papers: list[Paper] | None = None,
        list_result: tuple[list[Paper], int] = ([], 0),
        get_result: Paper | None = None,
    ) -> None:
        self._saved_papers = saved_papers if saved_papers is not None else []
        self._list_result = list_result
        self._get_result = get_result
        self.list_calls: list[dict[str, object]] = []

    async def save_many(self, papers: Sequence[InternalPaperDTO]) -> list[Paper]:
        return list(self._saved_papers)

    async def get_by_id(self, paper_id: int) -> Paper | None:
        return self._get_result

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
        self.list_calls.append(
            {
                "page": page,
                "per_page": per_page,
                "search": search,
                "is_favorite": is_favorite,
                "read_status": read_status,
                "sort": sort,
            }
        )
        return self._list_result


def _build_service(
    provider: PaperProvider,
    repository: FakeRepository | None = None,
) -> PaperService:
    service = PaperService(FakeSession(), provider)
    service._repository = repository or FakeRepository()
    return service


def _build_app(service: PaperService) -> FastAPI:
    app = create_app()

    async def override_get_paper_service() -> AsyncIterator[PaperService]:
        yield service

    app.dependency_overrides[get_paper_service] = override_get_paper_service
    return app


def _build_client(
    provider: PaperProvider | None = None,
    repository: FakeRepository | None = None,
) -> AsyncClient:
    service = _build_service(provider or FakeProvider(), repository)
    return AsyncClient(
        transport=ASGITransport(app=_build_app(service)),
        base_url="http://test",
    )


class TestSearchEndpoint:
    async def test_successful_search(self) -> None:
        provider = FakeProvider(total=1250)
        repository = FakeRepository(saved_papers=[_make_paper()])
        async with _build_client(provider, repository) as client:
            response = await client.post(
                "/api/v1/papers/search", json={"query": "quantum machine learning"}
            )

        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 1250
        assert data["page"] == 1
        assert data["per_page"] == 20
        assert len(data["items"]) == 1
        assert provider.calls == [("quantum machine learning", 1, 20)]

    async def test_empty_search_returns_200_with_empty_items(self) -> None:
        provider = FakeProvider(total=0)
        async with _build_client(provider, FakeRepository()) as client:
            response = await client.post("/api/v1/papers/search", json={"query": "nothing"})

        assert response.status_code == 200
        data = response.json()
        assert data["items"] == []
        assert data["total"] == 0

    async def test_search_pagination_is_forwarded(self) -> None:
        provider = FakeProvider(total=100)
        repository = FakeRepository(saved_papers=[_make_paper()])
        async with _build_client(provider, repository) as client:
            response = await client.post(
                "/api/v1/papers/search",
                json={"query": "query", "page": 2, "per_page": 25},
            )

        assert response.status_code == 200
        data = response.json()
        assert data["page"] == 2
        assert data["per_page"] == 25
        assert provider.calls == [("query", 2, 25)]

    async def test_response_omits_raw_metadata(self) -> None:
        provider = FakeProvider(total=1)
        repository = FakeRepository(saved_papers=[_make_paper()])
        async with _build_client(provider, repository) as client:
            response = await client.post("/api/v1/papers/search", json={"query": "query"})

        item = response.json()["items"][0]
        assert "raw_metadata" not in item
        assert "upstream" not in response.text

    async def test_author_external_id_serialized_as_author_id(self) -> None:
        provider = FakeProvider(total=1)
        repository = FakeRepository(saved_papers=[_make_paper()])
        async with _build_client(provider, repository) as client:
            response = await client.post("/api/v1/papers/search", json={"query": "query"})

        authors = response.json()["items"][0]["authors"]
        assert authors == [{"name": "Example Author", "author_id": "A123"}]


class TestValidationErrors:
    async def test_empty_query_rejected(self) -> None:
        async with _build_client() as client:
            response = await client.post("/api/v1/papers/search", json={"query": ""})
        assert response.status_code == 422

    async def test_whitespace_only_query_rejected(self) -> None:
        async with _build_client() as client:
            response = await client.post("/api/v1/papers/search", json={"query": "   \t\n"})
        assert response.status_code == 422

    async def test_page_below_one_rejected(self) -> None:
        async with _build_client() as client:
            response = await client.post("/api/v1/papers/search", json={"query": "q", "page": 0})
        assert response.status_code == 422

    async def test_per_page_below_one_rejected(self) -> None:
        async with _build_client() as client:
            response = await client.post(
                "/api/v1/papers/search", json={"query": "q", "per_page": 0}
            )
        assert response.status_code == 422

    async def test_per_page_above_maximum_rejected(self) -> None:
        async with _build_client() as client:
            response = await client.post(
                "/api/v1/papers/search", json={"query": "q", "per_page": 101}
            )
        assert response.status_code == 422

    async def test_service_validation_error_maps_to_422(self) -> None:
        class AlwaysInvalidService(PaperService):
            async def search_papers(
                self, query: str, page: int = 1, per_page: int = 20
            ) -> PaperSearchResult:
                raise ServiceValidationError("query must not be empty")

        service = AlwaysInvalidService(FakeSession(), FakeProvider())
        async with AsyncClient(
            transport=ASGITransport(app=_build_app(service)), base_url="http://test"
        ) as client:
            response = await client.post("/api/v1/papers/search", json={"query": "q"})

        assert response.status_code == 422
        assert response.json()["detail"] == "Invalid request parameters."


class TestListEndpoint:
    async def test_local_listing(self) -> None:
        repository = FakeRepository(list_result=([_make_paper()], 12))
        async with _build_client(FakeProvider(), repository) as client:
            response = await client.get("/api/v1/papers?page=1&per_page=5")

        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 12
        assert data["page"] == 1
        assert data["per_page"] == 5
        assert len(data["items"]) == 1
        assert "raw_metadata" not in data["items"][0]

    async def test_invalid_pagination_rejected(self) -> None:
        async with _build_client() as client:
            assert (await client.get("/api/v1/papers?page=0")).status_code == 422
            assert (await client.get("/api/v1/papers?per_page=0")).status_code == 422
            assert (await client.get("/api/v1/papers?per_page=101")).status_code == 422

    async def test_default_listing_sends_no_filters(self) -> None:
        repository = FakeRepository()
        async with _build_client(FakeProvider(), repository) as client:
            response = await client.get("/api/v1/papers")

        assert response.status_code == 200
        assert repository.list_calls == [
            {
                "page": 1,
                "per_page": 20,
                "search": None,
                "is_favorite": None,
                "read_status": None,
                "sort": PaperListSort.NEWEST,
            }
        ]

    async def test_filters_and_sort_are_forwarded_to_the_service(self) -> None:
        repository = FakeRepository()
        async with _build_client(FakeProvider(), repository) as client:
            response = await client.get(
                "/api/v1/papers?q=quantum&is_favorite=true&read_status=in_progress&sort=title"
            )

        assert response.status_code == 200
        assert repository.list_calls == [
            {
                "page": 1,
                "per_page": 20,
                "search": "quantum",
                "is_favorite": True,
                "read_status": "in_progress",
                "sort": PaperListSort.TITLE,
            }
        ]

    async def test_invalid_read_status_rejected(self) -> None:
        async with _build_client() as client:
            response = await client.get("/api/v1/papers?read_status=bogus")
        assert response.status_code == 422

    async def test_invalid_sort_rejected(self) -> None:
        async with _build_client() as client:
            response = await client.get("/api/v1/papers?sort=random")
        assert response.status_code == 422

    async def test_overlong_query_rejected(self) -> None:
        async with _build_client() as client:
            response = await client.get(f"/api/v1/papers?q={'a' * 257}")
        assert response.status_code == 422


class TestGetEndpoint:
    async def test_existing_paper_returned(self) -> None:
        paper = _make_paper(id=7, external_id="W7", title="Stored paper")
        repository = FakeRepository(get_result=paper)
        async with _build_client(FakeProvider(), repository) as client:
            response = await client.get("/api/v1/papers/7")

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == 7
        assert data["external_id"] == "W7"
        assert data["title"] == "Stored paper"
        assert data["authors"][0]["author_id"] == "A123"
        assert "raw_metadata" not in data

    async def test_missing_paper_returns_404(self) -> None:
        async with _build_client() as client:
            response = await client.get("/api/v1/papers/999999")

        assert response.status_code == 404
        assert response.json()["detail"] == "Paper not found."


class TestProviderErrorMapping:
    """Provider exceptions must map to safe, fixed HTTP responses."""

    async def _search_with_error(self, error: Exception):
        provider = FakeProvider(error=error)
        async with _build_client(provider) as client:
            return await client.post("/api/v1/papers/search", json={"query": "query"})

    async def test_rate_limit_maps_to_503(self) -> None:
        response = await self._search_with_error(
            ProviderRateLimitError("rate limited", retry_after=None)
        )
        assert response.status_code == 503
        assert response.json()["detail"] == (
            "Upstream provider rate limit exceeded; please retry later."
        )

    async def test_rate_limit_includes_retry_after_header(self) -> None:
        response = await self._search_with_error(
            ProviderRateLimitError("rate limited", retry_after=42.2)
        )
        assert response.status_code == 503
        assert response.headers["retry-after"] == "43"

    async def test_rate_limit_without_retry_after_omits_header(self) -> None:
        response = await self._search_with_error(
            ProviderRateLimitError("rate limited", retry_after=None)
        )
        assert "retry-after" not in response.headers

    async def test_unavailable_maps_to_503(self) -> None:
        response = await self._search_with_error(ProviderUnavailableError("network failure"))
        assert response.status_code == 503
        assert response.json()["detail"] == ("Upstream provider is currently unavailable.")

    async def test_server_error_maps_to_502(self) -> None:
        response = await self._search_with_error(ProviderServerError("upstream 500"))
        assert response.status_code == 502
        assert response.json()["detail"] == "Upstream provider request failed."

    async def test_client_error_maps_to_502(self) -> None:
        response = await self._search_with_error(ProviderClientError("upstream 400"))
        assert response.status_code == 502

    async def test_auth_error_maps_to_502(self) -> None:
        response = await self._search_with_error(ProviderAuthError("upstream 401"))
        assert response.status_code == 502

    async def test_base_provider_error_maps_to_502(self) -> None:
        response = await self._search_with_error(ProviderError("unknown failure"))
        assert response.status_code == 502

    async def test_error_response_leaks_no_internal_details(self) -> None:
        response = await self._search_with_error(
            ProviderUnavailableError("connection failed token=sk-secret-123 https://api.internal/x")
        )
        assert response.status_code == 503
        assert "sk-secret-123" not in response.text
        assert "api.internal" not in response.text
        assert "Traceback" not in response.text
