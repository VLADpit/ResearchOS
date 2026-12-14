"""API tests for the structured-extraction endpoints (task 05.11.1.5).

Two layers of coverage:

- Unit tests override ``get_document_service`` and ``get_structuring_service``
  with :class:`AsyncMock` services, so routing, status codes, error mapping
  and response serialization are verified without any database.
- PostgreSQL integration tests (skipped when ``TEST_DATABASE_URL`` is unset)
  exercise the real services on the migrated test database, covering
  idempotent structuring runs, pagination, cross-document scoping and the
  exact serialized payload.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.api.deps import (
    get_document_service,
    get_paper_service,
    get_structuring_service,
)
from researchos.documents.models import (
    Document,
    DocumentStatus,
    ExtractionResult,
    StructuredExtraction,
)
from researchos.documents.repository import DocumentRepository, ExtractionResultRepository
from researchos.documents.service import DocumentService
from researchos.documents.storage import LocalStorageAdapter
from researchos.documents.structuring import (
    STRUCTURER_NAME,
    STRUCTURER_VERSION,
    HeuristicSegmenter,
    SourcePageDTO,
    compute_input_sha256,
    structured_document_to_json,
    structuring_warnings_to_json,
)
from researchos.documents.structuring.exceptions import (
    ExtractionResultNotFoundError,
    InvalidExtractionPagesError,
    StructuringRunError,
)
from researchos.documents.structuring.service import StructuringService
from researchos.main import create_app
from researchos.papers.models import Paper
from researchos.papers.service import PaperService
from researchos.providers.base import PaperProvider

IMRAD_TEXT = """Introduction
Scientific research requires clear structure.
We propose a method for organizing it.

Methods
We collected twelve papers from three venues."""


class FakeProvider(PaperProvider):
    """Provider double that never calls OpenAlex."""

    async def search(
        self, query: str, page: int = 1, per_page: int = 10
    ) -> tuple[list[object], int]:
        return [], 0


def _build_app(
    document_service: Any, paper_service: PaperService, structuring_service: Any
) -> FastAPI:
    """Wire a test app with overridden service dependencies."""
    app = create_app()
    app.state.provider = FakeProvider()

    async def override_paper_service() -> AsyncIterator[PaperService]:
        yield paper_service

    async def override_document_service() -> AsyncIterator[DocumentService]:
        yield document_service

    async def override_structuring_service() -> AsyncIterator[StructuringService]:
        yield structuring_service

    app.dependency_overrides[get_paper_service] = override_paper_service
    app.dependency_overrides[get_document_service] = override_document_service
    app.dependency_overrides[get_structuring_service] = override_structuring_service
    return app


def _mocked_document_service() -> AsyncMock:
    """DocumentService mock with an existing document by default."""
    service = AsyncMock(spec=DocumentService)
    service.get_document.return_value = Document(
        id=1,
        paper_id=10,
        original_filename="paper.pdf",
        mime_type="application/pdf",
        file_size_bytes=1024,
        sha256_checksum=sha256(b"doc").hexdigest(),
        storage_key="sha256/ab/secret.pdf",
        status=DocumentStatus.COMPLETED.value,
        attempts=1,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        updated_at=datetime(2026, 1, 2, tzinfo=UTC),
    )
    return service


def _structured_record(**overrides: Any) -> StructuredExtraction:
    """Construct an in-memory StructuredExtraction for unit tests."""
    fields: dict[str, Any] = {
        "id": 3,
        "source_extraction_id": 7,
        "structurer_name": STRUCTURER_NAME,
        "structurer_version": STRUCTURER_VERSION,
        "input_sha256": "a" * 64,
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
        "structured_data": {"schema_version": 1, "sections": []},
        "warnings": [
            {"code": "no_headings", "message": "no heading recognized", "page_number": None}
        ],
    }
    fields.update(overrides)
    return StructuredExtraction(**fields)  # type: ignore[arg-type]


async def _client_for(document_service: Any, structuring_service: Any) -> AsyncClient:
    """Build a test client around (mock) document and structuring services."""
    paper_service = PaperService(AsyncMock(spec=AsyncSession), FakeProvider())
    app = _build_app(document_service, paper_service, structuring_service)
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.fixture
async def pg_client(pg_session: AsyncSession, tmp_path: Path) -> AsyncIterator[AsyncClient]:
    """API client wired to real services on the migrated test database."""
    storage = LocalStorageAdapter(tmp_path / "documents")
    app = _build_app(
        DocumentService(pg_session, storage),
        PaperService(pg_session, FakeProvider()),
        StructuringService(pg_session, HeuristicSegmenter()),
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client
    app.dependency_overrides.clear()


async def _create_document(session: AsyncSession, seed: str) -> Document:
    """Insert and commit a paper -> document chain."""
    paper = Paper(source="openalex", external_id=f"W-{seed}", title=f"Paper {seed}")
    session.add(paper)
    await session.commit()
    checksum = sha256(seed.encode()).hexdigest()
    repo = DocumentRepository(session)
    document, _ = await repo.create(
        paper_id=paper.id,
        original_filename=f"{seed}.pdf",
        mime_type="application/pdf",
        file_size_bytes=1024,
        sha256_checksum=checksum,
        storage_key=f"sha256/{checksum[:2]}/{checksum}.pdf",
    )
    await session.commit()
    return document


async def _add_extraction(
    session: AsyncSession, document_id: int, pages: list[dict[str, Any]]
) -> int:
    """Insert and commit one successful extraction run; return its id."""
    repo = ExtractionResultRepository(session)
    result = await repo.add(
        ExtractionResult(
            document_id=document_id,
            parser_name="pypdf",
            parser_version="5.0.0",
            page_count=len(pages),
            extracted_metadata={},
            pages=pages,
            warnings=[],
        )
    )
    await session.commit()
    return result.id


class TestStructuredExtractionEndpointsUnit:
    """Routing, status codes and error mapping against mocked services."""

    async def test_missing_document_returns_404(self) -> None:
        document_service = _mocked_document_service()
        document_service.get_document.return_value = None
        structuring = AsyncMock(spec=StructuringService)
        async with await _client_for(document_service, structuring) as client:
            assert (
                await client.get("/api/v1/documents/999/structured-extractions")
            ).status_code == 404
            assert (
                await client.get("/api/v1/documents/999/structured-extractions/latest")
            ).status_code == 404
            assert (
                await client.get("/api/v1/documents/999/structured-extractions/1")
            ).status_code == 404

    async def test_structure_scopes_to_the_document(self) -> None:
        # The router delegates the (document_id, extraction_id) scope check
        # to the service so no read autobegins a transaction before the
        # service's own session.begin().
        document_service = _mocked_document_service()
        structuring = AsyncMock(spec=StructuringService)
        structuring.structure_extraction.return_value = (_structured_record(), True)
        async with await _client_for(document_service, structuring) as client:
            response = await client.post("/api/v1/documents/1/extractions/7/structure")
        assert response.status_code == 200
        structuring.structure_extraction.assert_awaited_once_with(7, document_id=1)

    async def test_structure_success_full_response(self) -> None:
        document_service = _mocked_document_service()
        structuring = AsyncMock(spec=StructuringService)
        record = _structured_record()
        structuring.structure_extraction.return_value = (record, True)
        async with await _client_for(document_service, structuring) as client:
            response = await client.post("/api/v1/documents/1/extractions/7/structure")
        assert response.status_code == 200
        data = response.json()
        assert data["inserted"] is True
        extraction = data["extraction"]
        assert extraction["id"] == 3
        assert extraction["source_extraction_id"] == 7
        assert extraction["structurer_name"] == STRUCTURER_NAME
        assert extraction["structurer_version"] == STRUCTURER_VERSION
        assert extraction["input_sha256"] == "a" * 64
        assert extraction["structured_data"] == {"schema_version": 1, "sections": []}
        assert extraction["warnings"] == [
            {"code": "no_headings", "message": "no heading recognized", "page_number": None}
        ]
        structuring.structure_extraction.assert_awaited_once_with(7, document_id=1)

    async def test_structure_idempotent_flag(self) -> None:
        document_service = _mocked_document_service()
        structuring = AsyncMock(spec=StructuringService)
        structuring.structure_extraction.return_value = (_structured_record(), False)
        async with await _client_for(document_service, structuring) as client:
            response = await client.post("/api/v1/documents/1/extractions/7/structure")
        assert response.status_code == 200
        assert response.json()["inserted"] is False

    @pytest.mark.parametrize(
        ("error", "expected_status"),
        [
            (InvalidExtractionPagesError("malformed"), 422),
            (StructuringRunError("segmentation failed"), 500),
            (ExtractionResultNotFoundError("vanished"), 404),
        ],
    )
    async def test_error_mapping_safe_bodies(self, error: Exception, expected_status: int) -> None:
        document_service = _mocked_document_service()
        structuring = AsyncMock(spec=StructuringService)
        structuring.structure_extraction.side_effect = error
        async with await _client_for(document_service, structuring) as client:
            response = await client.post("/api/v1/documents/1/extractions/7/structure")
        assert response.status_code == expected_status
        body = response.json()
        assert set(body) == {"detail"}
        assert "malformed" not in response.text
        assert "Traceback" not in response.text

    async def test_list_omits_structured_data(self) -> None:
        document_service = _mocked_document_service()
        structuring = AsyncMock(spec=StructuringService)
        structuring.list_for_document.return_value = ([_structured_record()], 1)
        async with await _client_for(document_service, structuring) as client:
            response = await client.get("/api/v1/documents/1/structured-extractions")
        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 1 and data["page"] == 1 and data["per_page"] == 20
        item = data["items"][0]
        assert item["id"] == 3
        assert item["source_extraction_id"] == 7
        assert "structured_data" not in item
        assert "warnings" not in item

    @pytest.mark.parametrize("query", ["?page=0", "?per_page=0", "?per_page=101", "?page=-1"])
    async def test_invalid_pagination_returns_422(self, query: str) -> None:
        document_service = _mocked_document_service()
        structuring = AsyncMock(spec=StructuringService)
        async with await _client_for(document_service, structuring) as client:
            response = await client.get(f"/api/v1/documents/1/structured-extractions{query}")
        assert response.status_code == 422

    async def test_latest_empty_and_available(self) -> None:
        document_service = _mocked_document_service()
        structuring = AsyncMock(spec=StructuringService)
        structuring.get_latest_for_document.return_value = None
        async with await _client_for(document_service, structuring) as client:
            empty = await client.get("/api/v1/documents/1/structured-extractions/latest")
        assert empty.status_code == 200
        assert empty.json() == {"available": False, "extraction": None}

        structuring.get_latest_for_document.return_value = _structured_record()
        async with await _client_for(document_service, structuring) as client:
            available = await client.get("/api/v1/documents/1/structured-extractions/latest")
        assert available.status_code == 200
        data = available.json()
        assert data["available"] is True
        assert data["extraction"]["id"] == 3
        assert "structured_data" in data["extraction"]

    async def test_scoped_get_missing_returns_404(self) -> None:
        document_service = _mocked_document_service()
        structuring = AsyncMock(spec=StructuringService)
        structuring.get_for_document.return_value = None
        async with await _client_for(document_service, structuring) as client:
            response = await client.get("/api/v1/documents/1/structured-extractions/42")
        assert response.status_code == 404


class TestStructuredExtractionIntegration:
    """Real services on the migrated PostgreSQL test database."""

    async def test_structure_success_full_payload(
        self, pg_client: AsyncClient, pg_session: AsyncSession
    ) -> None:
        document = await _create_document(pg_session, "structure-ok")
        pages = [{"page_number": 1, "text": IMRAD_TEXT}]
        extraction_id = await _add_extraction(pg_session, document.id, pages)

        response = await pg_client.post(
            f"/api/v1/documents/{document.id}/extractions/{extraction_id}/structure"
        )
        assert response.status_code == 200
        data = response.json()
        assert data["inserted"] is True
        extraction = data["extraction"]
        assert extraction["source_extraction_id"] == extraction_id
        assert extraction["structurer_name"] == STRUCTURER_NAME
        assert extraction["structurer_version"] == STRUCTURER_VERSION
        expected_pages = [SourcePageDTO(1, IMRAD_TEXT)]
        assert extraction["input_sha256"] == compute_input_sha256(expected_pages)
        assert len(extraction["input_sha256"]) == 64
        expected_dto = HeuristicSegmenter().structure(expected_pages)
        assert extraction["structured_data"] == structured_document_to_json(expected_dto)
        assert extraction["warnings"] == structuring_warnings_to_json(expected_dto.warnings)

    async def test_structure_is_idempotent(
        self, pg_client: AsyncClient, pg_session: AsyncSession
    ) -> None:
        document = await _create_document(pg_session, "structure-twice")
        extraction_id = await _add_extraction(
            pg_session, document.id, [{"page_number": 1, "text": IMRAD_TEXT}]
        )
        url = f"/api/v1/documents/{document.id}/extractions/{extraction_id}/structure"
        first = (await pg_client.post(url)).json()
        second = (await pg_client.post(url)).json()
        assert first["inserted"] is True
        assert second["inserted"] is False
        assert second["extraction"]["id"] == first["extraction"]["id"]

        listing = await pg_client.get(f"/api/v1/documents/{document.id}/structured-extractions")
        assert listing.json()["total"] == 1

    async def test_foreign_or_missing_extraction_returns_404(
        self, pg_client: AsyncClient, pg_session: AsyncSession
    ) -> None:
        document = await _create_document(pg_session, "owner-doc")
        other = await _create_document(pg_session, "intruder-doc")
        foreign_id = await _add_extraction(
            pg_session, other.id, [{"page_number": 1, "text": "elsewhere"}]
        )
        # Capture ids up front: failed runs roll back their transaction and
        # expire ORM objects, so later attribute access would lazy-load.
        document_id = document.id
        # Extraction of another document -> 404.
        assert (
            await pg_client.post(
                f"/api/v1/documents/{document_id}/extractions/{foreign_id}/structure"
            )
        ).status_code == 404
        # Missing extraction -> 404.
        assert (
            await pg_client.post(f"/api/v1/documents/{document_id}/extractions/999999/structure")
        ).status_code == 404
        # Missing document -> 404.
        assert (
            await pg_client.post("/api/v1/documents/999999/extractions/1/structure")
        ).status_code == 404

    async def test_invalid_stored_pages_returns_422(
        self, pg_client: AsyncClient, pg_session: AsyncSession
    ) -> None:
        document = await _create_document(pg_session, "bad-pages")
        extraction_id = await _add_extraction(
            pg_session, document.id, [{"page_number": "1", "text": "x"}]
        )
        # Capture the id before the failed run rolls back and expires objects.
        document_id = document.id
        response = await pg_client.post(
            f"/api/v1/documents/{document_id}/extractions/{extraction_id}/structure"
        )
        assert response.status_code == 422
        assert response.json() == {"detail": "Stored extraction pages are invalid."}
        # Nothing was persisted for the failed run.
        listing = await pg_client.get(f"/api/v1/documents/{document_id}/structured-extractions")
        assert listing.json()["total"] == 0

    async def test_latest_empty_then_available(
        self, pg_client: AsyncClient, pg_session: AsyncSession
    ) -> None:
        document = await _create_document(pg_session, "latest-flow")
        # Capture the id up front: the read-only request below leaves an
        # autobegun transaction that the explicit rollback expires, and ORM
        # attribute access afterwards would lazy-load outside an async context.
        document_id = document.id
        empty = await pg_client.get(
            f"/api/v1/documents/{document_id}/structured-extractions/latest"
        )
        assert empty.status_code == 200
        assert empty.json() == {"available": False, "extraction": None}
        # The read-only request leaves an autobegun transaction on the shared
        # test session; closing it mirrors the per-request session lifecycle
        # used in production (rollback on dependency teardown).
        await pg_session.rollback()

        extraction_id = await _add_extraction(
            pg_session, document_id, [{"page_number": 1, "text": IMRAD_TEXT}]
        )
        structured = (
            await pg_client.post(
                f"/api/v1/documents/{document_id}/extractions/{extraction_id}/structure"
            )
        ).json()
        latest = await pg_client.get(
            f"/api/v1/documents/{document_id}/structured-extractions/latest"
        )
        assert latest.status_code == 200
        data = latest.json()
        assert data["available"] is True
        assert data["extraction"]["id"] == structured["extraction"]["id"]
        assert "structured_data" in data["extraction"]

    async def test_list_pagination_and_scoping(
        self, pg_client: AsyncClient, pg_session: AsyncSession
    ) -> None:
        document = await _create_document(pg_session, "paged-doc")
        other = await _create_document(pg_session, "other-doc")
        ids = []
        for seed in ("one", "two", "three"):
            extraction_id = await _add_extraction(
                pg_session, document.id, [{"page_number": 1, "text": f"text {seed}"}]
            )
            structured = (
                await pg_client.post(
                    f"/api/v1/documents/{document.id}/extractions/{extraction_id}/structure"
                )
            ).json()
            ids.append(structured["extraction"]["id"])
        # An artifact of another document must never leak into this listing.
        other_extraction = await _add_extraction(
            pg_session, other.id, [{"page_number": 1, "text": "elsewhere"}]
        )
        await pg_client.post(
            f"/api/v1/documents/{other.id}/extractions/{other_extraction}/structure"
        )

        page_one = await pg_client.get(
            f"/api/v1/documents/{document.id}/structured-extractions?page=1&per_page=2"
        )
        page_two = await pg_client.get(
            f"/api/v1/documents/{document.id}/structured-extractions?page=2&per_page=2"
        )
        assert page_one.status_code == 200 and page_two.status_code == 200
        first = page_one.json()
        second = page_two.json()
        assert first["total"] == 3 and first["page"] == 1 and first["per_page"] == 2
        assert second["total"] == 3
        # Newest first (created_at DESC, id DESC tie-breaker).
        newest_first = list(reversed(ids))
        assert [item["id"] for item in first["items"]] == newest_first[:2]
        assert [item["id"] for item in second["items"]] == newest_first[2:]
        # Compact summaries only: no structured payload in list items.
        for item in first["items"]:
            assert set(item) == {
                "id",
                "source_extraction_id",
                "structurer_name",
                "structurer_version",
                "input_sha256",
                "created_at",
            }

    async def test_scoped_get_and_cross_document_isolation(
        self, pg_client: AsyncClient, pg_session: AsyncSession
    ) -> None:
        document = await _create_document(pg_session, "scoped-doc")
        other = await _create_document(pg_session, "scoped-other")
        extraction_id = await _add_extraction(
            pg_session, document.id, [{"page_number": 1, "text": IMRAD_TEXT}]
        )
        structured = (
            await pg_client.post(
                f"/api/v1/documents/{document.id}/extractions/{extraction_id}/structure"
            )
        ).json()
        artifact_id = structured["extraction"]["id"]

        own = await pg_client.get(
            f"/api/v1/documents/{document.id}/structured-extractions/{artifact_id}"
        )
        assert own.status_code == 200
        assert own.json()["id"] == artifact_id
        assert "structured_data" in own.json()

        # The same artifact is invisible through a different document id.
        foreign = await pg_client.get(
            f"/api/v1/documents/{other.id}/structured-extractions/{artifact_id}"
        )
        assert foreign.status_code == 404
        # Missing artifact -> 404.
        missing = await pg_client.get(
            f"/api/v1/documents/{document.id}/structured-extractions/999999"
        )
        assert missing.status_code == 404

    async def test_no_internal_fields_leaked(
        self, pg_client: AsyncClient, pg_session: AsyncSession
    ) -> None:
        document = await _create_document(pg_session, "leak-check")
        extraction_id = await _add_extraction(
            pg_session, document.id, [{"page_number": 1, "text": IMRAD_TEXT}]
        )
        await pg_client.post(
            f"/api/v1/documents/{document.id}/extractions/{extraction_id}/structure"
        )
        listing = await pg_client.get(f"/api/v1/documents/{document.id}/structured-extractions")
        latest = await pg_client.get(
            f"/api/v1/documents/{document.id}/structured-extractions/latest"
        )
        for response in (listing, latest):
            assert response.status_code == 200
            assert "storage_key" not in response.text
            assert "processing_token" not in response.text
            assert "lease_expires_at" not in response.text
        # Raw page content is not part of the compact listing.
        assert "Scientific research requires" not in listing.text
