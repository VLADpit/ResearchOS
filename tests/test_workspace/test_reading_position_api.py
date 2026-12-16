"""API-level tests for the reading-position endpoints (Task 07.3-T2).

Uses the in-memory doubles from ``test_reading_position_service`` and
overrides the ``get_reading_position_service`` dependency with a pre-built
service: no database access, mirroring ``tests/test_workspace/test_api.py``.
"""

from collections.abc import AsyncIterator

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from researchos.api.deps import get_reading_position_service
from researchos.main import create_app
from researchos.workspace.service import ReadingPositionService
from tests.test_workspace.test_reading_position_service import (
    _build_service,
    _make_artifact,
    _make_document,
    _make_paper,
    _make_position,
    _valid_chain,
)

POSITION_URL = "/api/v1/papers/1/reading-position"


def _build_app(service: ReadingPositionService) -> FastAPI:
    app = create_app()

    async def override_get_reading_position_service() -> AsyncIterator[ReadingPositionService]:
        yield service

    app.dependency_overrides[get_reading_position_service] = override_get_reading_position_service
    return app


async def _request(method: str, url: str, service: ReadingPositionService, **kwargs: object):
    app = _build_app(service)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        request = getattr(client, method)
        return await request(url, **kwargs)


VALID_BODY = {
    "document_id": 11,
    "structured_extraction_id": 21,
    "section_id": "sec-1",
    "paragraph_index": 1,
}


def _expected_payload(paragraph_index: int = 1) -> dict[str, object]:
    return {
        "paper_id": 1,
        "document_id": 11,
        "structured_extraction_id": 21,
        "section_id": "sec-1",
        "paragraph_index": paragraph_index,
        "updated_at": "2026-06-01T00:00:00Z",
    }


class TestGetEndpoint:
    async def test_returns_null_without_a_saved_position(self) -> None:
        service = _build_service(paper=_make_paper())

        response = await _request("get", POSITION_URL, service)

        assert response.status_code == 200
        assert response.json() is None

    async def test_returns_the_saved_position(self) -> None:
        service = _build_service(paper=_make_paper(), position=_make_position())

        response = await _request("get", POSITION_URL, service)

        assert response.status_code == 200
        # The stored fixture uses the epoch timestamp (not the fake upsert's).
        assert response.json() == {
            **_expected_payload(paragraph_index=0),
            "updated_at": "2026-01-01T00:00:00Z",
        }

    async def test_returns_404_for_unknown_paper(self) -> None:
        service = _build_service()

        response = await _request("get", "/api/v1/papers/42/reading-position", service)

        assert response.status_code == 404
        assert response.json()["detail"] == "Paper not found."


class TestPutEndpoint:
    async def test_creates_the_position_on_first_save(self) -> None:
        service = _build_service(**_valid_chain())

        response = await _request("put", POSITION_URL, service, json=VALID_BODY)

        assert response.status_code == 200
        assert response.json() == _expected_payload()
        assert len(service._repository.save_calls) == 1

    async def test_repeated_put_with_same_body_is_safe(self) -> None:
        service = _build_service(**_valid_chain())

        first = await _request("put", POSITION_URL, service, json=VALID_BODY)
        second = await _request("put", POSITION_URL, service, json=VALID_BODY)

        assert first.status_code == 200
        assert second.status_code == 200
        assert first.json() == second.json()

    async def test_rejects_negative_paragraph_index(self) -> None:
        service = _build_service(**_valid_chain())

        response = await _request(
            "put", POSITION_URL, service, json={**VALID_BODY, "paragraph_index": -1}
        )

        assert response.status_code == 422
        assert service._repository.save_calls == []

    async def test_rejects_unknown_extra_fields(self) -> None:
        service = _build_service(**_valid_chain())

        response = await _request(
            "put", POSITION_URL, service, json={**VALID_BODY, "mode": "parallel"}
        )

        assert response.status_code == 422

    async def test_returns_404_for_unknown_paper(self) -> None:
        service = _build_service(document=_make_document(), artifact=_make_artifact())

        response = await _request(
            "put", "/api/v1/papers/42/reading-position", service, json=VALID_BODY
        )

        assert response.status_code == 404
        assert response.json()["detail"] == "Paper not found."

    async def test_returns_404_for_unknown_document(self) -> None:
        service = _build_service(paper=_make_paper(), artifact=_make_artifact())

        response = await _request("put", POSITION_URL, service, json=VALID_BODY)

        assert response.status_code == 404
        assert response.json()["detail"] == "Document not found."

    async def test_returns_422_for_document_of_another_paper(self) -> None:
        service = _build_service(
            paper=_make_paper(paper_id=1),
            document=_make_document(document_id=11, paper_id=2),
            artifact=_make_artifact(),
        )

        response = await _request("put", POSITION_URL, service, json=VALID_BODY)

        assert response.status_code == 422
        assert service._repository.save_calls == []

    async def test_returns_404_for_artifact_of_another_document(self) -> None:
        service = _build_service(
            paper=_make_paper(),
            document=_make_document(),
            extraction=None,
            artifact=_make_artifact(),
        )

        response = await _request("put", POSITION_URL, service, json=VALID_BODY)

        assert response.status_code == 404
        assert response.json()["detail"] == "Structured extraction not found for this document."

    async def test_returns_422_for_unknown_section(self) -> None:
        service = _build_service(**_valid_chain())

        response = await _request(
            "put", POSITION_URL, service, json={**VALID_BODY, "section_id": "sec-missing"}
        )

        assert response.status_code == 422
        assert service._repository.save_calls == []


class TestDeleteEndpoint:
    async def test_deletes_the_saved_position(self) -> None:
        service = _build_service(paper=_make_paper(), position=_make_position())

        response = await _request("delete", POSITION_URL, service)

        assert response.status_code == 204
        assert service._repository.delete_calls == [1]

    async def test_repeated_delete_is_safe(self) -> None:
        service = _build_service(paper=_make_paper())

        first = await _request("delete", POSITION_URL, service)
        second = await _request("delete", POSITION_URL, service)

        assert first.status_code == 204
        assert second.status_code == 204

    async def test_returns_404_for_unknown_paper(self) -> None:
        service = _build_service()

        response = await _request("delete", "/api/v1/papers/42/reading-position", service)

        assert response.status_code == 404
        assert response.json()["detail"] == "Paper not found."
        assert service._repository.delete_calls == []
