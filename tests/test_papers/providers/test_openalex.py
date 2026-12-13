"""Tests for the OpenAlex provider using httpx.MockTransport.

No real OpenAlex API calls are made. All responses are simulated.
"""

import email.utils
import time
from datetime import date

import httpx
import pytest

from researchos.papers.dto import InternalPaperDTO
from researchos.providers.openalex import (
    OpenAlexProvider,
    ProviderAuthError,
    ProviderClientError,
    ProviderRateLimitError,
    ProviderServerError,
    ProviderUnavailableError,
    _map_openalex_error,
    _normalize_authors,
    _normalize_doi,
    _reconstruct_abstract,
)


def _make_request(status_code: int, json: dict | None = None) -> httpx.Response:
    """Build an httpx.Response for testing against a mock transport."""
    request = httpx.Request("GET", "https://api.openalex.org/works")
    return httpx.Response(status_code=status_code, json=json, request=request)


def _successful_search_response() -> dict:
    return {
        "meta": {"count": 2},
        "results": [
            {
                "id": "https://openalex.org/W100",
                "title": "Paper One",
                "publication_year": 2023,
                "publication_date": "2023-01-10",
                "doi": "https://doi.org/10.1000/one",
                "abstract_inverted_index": {"hello": [0], "world": [1]},
                "authorships": [
                    {"author": {"display_name": "Alice", "id": "https://openalex.org/A1"}}
                ],
                "primary_location": {"source": {"display_name": "Journal A"}},
            },
            {
                "id": "https://openalex.org/W200",
                "title": "Paper Two",
                "publication_year": 2024,
                "publication_date": None,
                "doi": None,
                "abstract_inverted_index": None,
                "authorships": [],
                "primary_location": None,
            },
        ],
    }


class TestOpenAlexProviderSearch:
    async def test_successful_search_returns_dtos_and_total(self) -> None:
        payload = _successful_search_response()

        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.params["search"] == "quantum computing"
            assert request.url.params["page"] == "1"
            assert request.url.params["per-page"] == "10"
            return httpx.Response(200, json=payload, request=request)

        transport = httpx.MockTransport(handler)
        async with OpenAlexProvider(
            client=httpx.AsyncClient(transport=transport, base_url="https://api.openalex.org")
        ) as provider:
            dtos, total = await provider.search("quantum computing", page=1, per_page=10)

        assert total == 2
        assert len(dtos) == 2

        expected_dto_0 = InternalPaperDTO(
            source="openalex",
            external_id="W100",
            title="Paper One",
            doi="10.1000/one",
            publication_year=2023,
            publication_date=date(2023, 1, 10),
            abstract="hello world",
            authors=[{"name": "Alice", "external_id": "A1"}],
        )
        assert dtos[0].source == expected_dto_0.source
        assert dtos[0].external_id == expected_dto_0.external_id
        assert dtos[0].title == expected_dto_0.title
        assert dtos[0].doi == expected_dto_0.doi
        assert dtos[0].publication_year == expected_dto_0.publication_year
        assert dtos[0].publication_date == expected_dto_0.publication_date
        assert dtos[0].abstract == expected_dto_0.abstract
        assert dtos[0].authors == expected_dto_0.authors
        assert dtos[0].raw_metadata["id"] == "https://openalex.org/W100"
        assert dtos[0].raw_metadata["title"] == "Paper One"

        expected_dto_1 = InternalPaperDTO(
            source="openalex",
            external_id="W200",
            title="Paper Two",
            doi=None,
            publication_year=2024,
            publication_date=None,
            abstract=None,
            authors=[],
        )
        assert dtos[1].source == expected_dto_1.source
        assert dtos[1].external_id == expected_dto_1.external_id
        assert dtos[1].title == expected_dto_1.title
        assert dtos[1].doi == expected_dto_1.doi
        assert dtos[1].publication_year == expected_dto_1.publication_year
        assert dtos[1].publication_date == expected_dto_1.publication_date
        assert dtos[1].abstract == expected_dto_1.abstract
        assert dtos[1].authors == expected_dto_1.authors
        assert dtos[1].raw_metadata["id"] == "https://openalex.org/W200"
        assert dtos[1].raw_metadata["title"] == "Paper Two"

    async def test_raw_metadata_preserves_original_json_record(self) -> None:
        """raw_metadata must be the original provider JSON, not a validated dump."""
        payload = {
            "meta": {"count": 1},
            "results": [
                {
                    "id": "https://openalex.org/W500",
                    "title": "Paper With Unknown Fields",
                    "publication_year": 2021,
                    "unknown_top_level": {"nested": [1, 2, {"deep": "value"}]},
                    "another_unknown_field": "text",
                },
            ],
        }

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=payload, request=request)

        transport = httpx.MockTransport(handler)
        async with OpenAlexProvider(
            client=httpx.AsyncClient(transport=transport, base_url="https://api.openalex.org")
        ) as provider:
            dtos, total = await provider.search("query")

        assert total == 1
        assert len(dtos) == 1
        dto = dtos[0]
        # The full original record must be preserved, including unknown fields.
        assert dto.raw_metadata == payload["results"][0]
        assert dto.raw_metadata["unknown_top_level"]["nested"][2]["deep"] == "value"
        # Normalized fields remain correct.
        assert dto.external_id == "W500"
        assert dto.title == "Paper With Unknown Fields"
        assert dto.publication_year == 2021
        assert dto.doi is None
        assert dto.publication_date is None
        assert dto.abstract is None
        assert dto.authors == []

    async def test_empty_results(self) -> None:
        payload = {"meta": {"count": 0}, "results": []}

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=payload, request=request)

        transport = httpx.MockTransport(handler)
        async with OpenAlexProvider(
            client=httpx.AsyncClient(transport=transport, base_url="https://api.openalex.org")
        ) as provider:
            dtos, total = await provider.search("nothing")

        assert dtos == []
        assert total == 0

    async def test_malformed_work_records_are_skipped(self) -> None:
        payload = {
            "meta": {"count": 1},
            "results": [
                {"title": "Missing ID and other fields"},
                {
                    "id": "https://openalex.org/W300",
                    "title": "Valid Paper",
                },
            ],
        }

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=payload, request=request)

        transport = httpx.MockTransport(handler)
        async with OpenAlexProvider(
            client=httpx.AsyncClient(transport=transport, base_url="https://api.openalex.org")
        ) as provider:
            dtos, total = await provider.search("query")

        assert total == 1
        assert len(dtos) == 1
        assert dtos[0].external_id == "W300"
        assert dtos[0].title == "Valid Paper"

    def test_abstract_reconstruction_from_inverted_index(self) -> None:
        inverted_index = {
            "machine": [2],
            "learning": [0],
            "is": [1],
            "great": [3],
        }
        assert _reconstruct_abstract(inverted_index) == "learning is machine great"

    def test_abstract_none_when_no_inverted_index(self) -> None:
        assert _reconstruct_abstract(None) is None
        assert _reconstruct_abstract({}) is None

    def test_doi_normalization_strips_prefix(self) -> None:
        assert _normalize_doi("https://doi.org/10.1000/example") == "10.1000/example"
        assert _normalize_doi("10.1000/example") == "10.1000/example"
        assert _normalize_doi(None) is None
        assert _normalize_doi("") is None

    def test_author_normalization(self) -> None:
        authorships = [
            {"author": {"display_name": "Alice", "id": "https://openalex.org/A1"}},
            {"author": {"display_name": "Bob"}},
            {"author": {}},
        ]
        authors = _normalize_authors(authorships)
        assert authors == [
            {"name": "Alice", "external_id": "A1"},
            {"name": "Bob", "external_id": None},
            {"name": None, "external_id": None},
        ]


class TestOpenAlexProviderUnexpectedJson:
    """Tests for unexpected/malformed top-level JSON structures."""

    async def test_missing_meta_key(self) -> None:
        payload = {"results": []}

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=payload, request=request)

        transport = httpx.MockTransport(handler)
        async with OpenAlexProvider(
            client=httpx.AsyncClient(transport=transport, base_url="https://api.openalex.org")
        ) as provider:
            dtos, total = await provider.search("query")

        assert dtos == []
        assert total == 0

    async def test_meta_is_not_a_dict(self) -> None:
        payload = {"meta": "not-a-dict", "results": []}

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=payload, request=request)

        transport = httpx.MockTransport(handler)
        async with OpenAlexProvider(
            client=httpx.AsyncClient(transport=transport, base_url="https://api.openalex.org")
        ) as provider:
            dtos, total = await provider.search("query")

        assert dtos == []
        assert total == 0

    async def test_missing_results_key(self) -> None:
        payload = {"meta": {"count": 5}}

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=payload, request=request)

        transport = httpx.MockTransport(handler)
        async with OpenAlexProvider(
            client=httpx.AsyncClient(transport=transport, base_url="https://api.openalex.org")
        ) as provider:
            dtos, total = await provider.search("query")

        assert dtos == []
        assert total == 5

    async def test_results_is_not_a_list(self) -> None:
        payload = {"meta": {"count": 0}, "results": "not-a-list"}

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=payload, request=request)

        transport = httpx.MockTransport(handler)
        async with OpenAlexProvider(
            client=httpx.AsyncClient(transport=transport, base_url="https://api.openalex.org")
        ) as provider:
            dtos, total = await provider.search("query")

        assert dtos == []
        assert total == 0

    async def test_count_is_not_an_int(self) -> None:
        payload = {"meta": {"count": "not-an-int"}, "results": []}

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=payload, request=request)

        transport = httpx.MockTransport(handler)
        async with OpenAlexProvider(
            client=httpx.AsyncClient(transport=transport, base_url="https://api.openalex.org")
        ) as provider:
            dtos, total = await provider.search("query")

        assert dtos == []
        assert total == 0

    async def test_empty_payload(self) -> None:
        payload = {}

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=payload, request=request)

        transport = httpx.MockTransport(handler)
        async with OpenAlexProvider(
            client=httpx.AsyncClient(transport=transport, base_url="https://api.openalex.org")
        ) as provider:
            dtos, total = await provider.search("query")

        assert dtos == []
        assert total == 0


class TestOpenAlexProviderAuthentication:
    async def test_bearer_header_sent_when_api_key_configured(self) -> None:
        captured_headers: dict[str, str] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured_headers.update(request.headers)
            return httpx.Response(
                200,
                json={"meta": {"count": 0}, "results": []},
                request=request,
            )

        transport = httpx.MockTransport(handler)
        async with OpenAlexProvider(
            client=httpx.AsyncClient(transport=transport, base_url="https://api.openalex.org"),
            api_key="test-secret-key",
        ) as provider:
            await provider.search("query")
        auth_header = next(
            (v for k, v in captured_headers.items() if k.lower() == "authorization"),
            None,
        )
        assert auth_header == "Bearer test-secret-key"

    async def test_no_authorization_header_when_no_api_key(self) -> None:
        captured_headers: dict[str, str] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured_headers.update(request.headers)
            return httpx.Response(
                200,
                json={"meta": {"count": 0}, "results": []},
                request=request,
            )

        transport = httpx.MockTransport(handler)
        async with OpenAlexProvider(
            client=httpx.AsyncClient(transport=transport, base_url="https://api.openalex.org"),
            api_key=None,
        ) as provider:
            await provider.search("query")
        assert "Authorization" not in captured_headers

    async def test_api_key_never_in_exception_messages(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                401,
                json={"message": "Invalid API key"},
                request=httpx.Request("GET", "https://api.openalex.org/works"),
            )

        transport = httpx.MockTransport(handler)
        async with OpenAlexProvider(
            client=httpx.AsyncClient(transport=transport, base_url="https://api.openalex.org"),
            api_key="secret-key",
        ) as provider:
            with pytest.raises(ProviderAuthError) as exc_info:
                await provider.search("query")
            assert "secret-key" not in str(exc_info.value)


class TestOpenAlexProviderErrorMapping:
    def test_400_maps_to_provider_client_error(self) -> None:
        error = _map_openalex_error(400, "bad request")
        assert isinstance(error, ProviderClientError)
        assert error.status_code == 502

    def test_401_maps_to_provider_auth_error(self) -> None:
        error = _map_openalex_error(401, "unauthorized")
        assert isinstance(error, ProviderAuthError)
        assert error.status_code == 502

    def test_403_maps_to_provider_auth_error(self) -> None:
        error = _map_openalex_error(403, "forbidden")
        assert isinstance(error, ProviderAuthError)
        assert error.status_code == 502

    def test_429_maps_to_provider_rate_limit_error(self) -> None:
        error = _map_openalex_error(429, "rate limited")
        assert isinstance(error, ProviderRateLimitError)
        assert error.status_code == 503

    def test_500_maps_to_provider_server_error(self) -> None:
        error = _map_openalex_error(500, "internal error")
        assert isinstance(error, ProviderServerError)
        assert error.status_code == 502

    def test_503_maps_to_provider_server_error(self) -> None:
        error = _map_openalex_error(503, "service unavailable")
        assert isinstance(error, ProviderServerError)
        assert error.status_code == 502

    def test_unknown_status_maps_to_client_error(self) -> None:
        error = _map_openalex_error(418, "teapot")
        assert isinstance(error, ProviderClientError)
        assert error.status_code == 502


class TestOpenAlexProviderHttpErrorHandling:
    async def test_400_raises_client_error_not_retried(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(400, json={"message": "bad"}, request=request)

        transport = httpx.MockTransport(handler)
        async with OpenAlexProvider(
            client=httpx.AsyncClient(transport=transport, base_url="https://api.openalex.org")
        ) as provider:
            with pytest.raises(ProviderClientError):
                await provider.search("query")

    async def test_401_raises_auth_error_not_retried(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={"message": "unauthorized"}, request=request)

        transport = httpx.MockTransport(handler)
        async with OpenAlexProvider(
            client=httpx.AsyncClient(transport=transport, base_url="https://api.openalex.org")
        ) as provider:
            with pytest.raises(ProviderAuthError):
                await provider.search("query")

    async def test_403_raises_auth_error_not_retried(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(403, json={"message": "forbidden"}, request=request)

        transport = httpx.MockTransport(handler)
        async with OpenAlexProvider(
            client=httpx.AsyncClient(transport=transport, base_url="https://api.openalex.org")
        ) as provider:
            with pytest.raises(ProviderAuthError):
                await provider.search("query")

    async def test_5xx_raises_server_error_after_retries(self) -> None:
        call_count = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal call_count
            call_count += 1
            return httpx.Response(500, json={"message": "error"}, request=request)

        transport = httpx.MockTransport(handler)
        async with OpenAlexProvider(
            client=httpx.AsyncClient(transport=transport, base_url="https://api.openalex.org")
        ) as provider:
            with pytest.raises(ProviderServerError):
                await provider.search("query")
            assert call_count == 3

    async def test_429_raises_rate_limit_error_after_retries(self) -> None:
        call_count = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal call_count
            call_count += 1
            return httpx.Response(429, json={"message": "too many"}, request=request)

        transport = httpx.MockTransport(handler)
        async with OpenAlexProvider(
            client=httpx.AsyncClient(transport=transport, base_url="https://api.openalex.org")
        ) as provider:
            with pytest.raises(ProviderRateLimitError):
                await provider.search("query")
            assert call_count == 3

    async def test_429_respects_retry_after(self) -> None:
        call_count = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal call_count
            call_count += 1
            return httpx.Response(
                429,
                json={"message": "too many"},
                headers={"Retry-After": "0.01"},
                request=request,
            )

        transport = httpx.MockTransport(handler)
        async with OpenAlexProvider(
            client=httpx.AsyncClient(transport=transport, base_url="https://api.openalex.org")
        ) as provider:
            with pytest.raises(ProviderRateLimitError) as exc_info:
                await provider.search("query")
            assert exc_info.value.retry_after == 0.01
            assert call_count == 3

    async def test_429_respects_retry_after_http_date(self) -> None:
        call_count = 0

        # A date about 1 hour in the future (enough to survive 3 retries).
        future = email.utils.formatdate(time.time() + 3600)

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal call_count
            call_count += 1
            return httpx.Response(
                429,
                json={"message": "too many"},
                headers={"Retry-After": future},
                request=request,
            )

        transport = httpx.MockTransport(handler)
        async with OpenAlexProvider(
            client=httpx.AsyncClient(transport=transport, base_url="https://api.openalex.org")
        ) as provider:
            with pytest.raises(ProviderRateLimitError) as exc_info:
                await provider.search("query")
            assert exc_info.value.retry_after is not None
            assert exc_info.value.retry_after >= 0
            assert call_count == 3

    async def test_connect_error_raises_unavailable_after_retries(self) -> None:
        transport = httpx.MockTransport(
            lambda request: (_ for _ in ()).throw(httpx.ConnectError("connection refused"))
        )
        async with OpenAlexProvider(
            client=httpx.AsyncClient(transport=transport, base_url="https://api.openalex.org")
        ) as provider:
            with pytest.raises(ProviderUnavailableError):
                await provider.search("query")

    async def test_timeout_raises_unavailable_after_retries(self) -> None:
        transport = httpx.MockTransport(
            lambda request: (_ for _ in ()).throw(httpx.ReadTimeout("read timed out"))
        )
        async with OpenAlexProvider(
            client=httpx.AsyncClient(transport=transport, base_url="https://api.openalex.org")
        ) as provider:
            with pytest.raises(ProviderUnavailableError):
                await provider.search("query")

    async def test_invalid_json_raises_client_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                content=b"not json",
                request=request,
            )

        transport = httpx.MockTransport(handler)
        async with OpenAlexProvider(
            client=httpx.AsyncClient(transport=transport, base_url="https://api.openalex.org")
        ) as provider:
            with pytest.raises(ProviderClientError):
                await provider.search("query")
