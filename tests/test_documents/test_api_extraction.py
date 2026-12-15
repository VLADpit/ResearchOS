"""API tests for the extraction results and processing status endpoints.

Two layers of coverage:

- Unit tests override ``get_document_service`` with an :class:`AsyncMock`
  service, so routing, status codes and response serialization are verified
  without any database.
- PostgreSQL integration tests (skipped when ``TEST_DATABASE_URL`` is unset)
  exercise the real ``DocumentService`` + repositories on the migrated test
  database, covering ordering, cross-document scoping and payload fidelity
  (empty pages, warnings, metadata, failed-latest semantics).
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

from researchos.api.deps import get_document_service, get_paper_service
from researchos.documents.models import Document, DocumentStatus, ExtractionResult
from researchos.documents.repository import DocumentRepository, ExtractionResultRepository
from researchos.documents.service import DocumentService
from researchos.documents.storage import LocalStorageAdapter
from researchos.main import create_app
from researchos.papers.models import Paper
from researchos.papers.service import PaperService
from researchos.providers.base import PaperProvider


class FakeProvider(PaperProvider):
    """Provider double that never calls OpenAlex."""

    async def search(
        self, query: str, page: int = 1, per_page: int = 10
    ) -> tuple[list[object], int]:
        return [], 0


def _build_app(document_service: Any, paper_service: PaperService) -> FastAPI:
    """Wire a test app with overridden service dependencies."""
    app = create_app()
    app.state.provider = FakeProvider()

    async def override_paper_service() -> AsyncIterator[PaperService]:
        yield paper_service

    async def override_document_service() -> AsyncIterator[DocumentService]:
        yield document_service

    app.dependency_overrides[get_paper_service] = override_paper_service
    app.dependency_overrides[get_document_service] = override_document_service
    return app


async def _client_for(document_service: Any) -> AsyncClient:
    """Build a test client around a (mock or real) document service."""
    app = _build_app(document_service, PaperService(AsyncMock(spec=AsyncSession), FakeProvider()))
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _document(**overrides: Any) -> Document:
    """Construct an in-memory Document for unit tests."""
    fields: dict[str, Any] = {
        "id": 1,
        "paper_id": 10,
        "original_filename": "paper.pdf",
        "mime_type": "application/pdf",
        "file_size_bytes": 1024,
        "sha256_checksum": sha256(b"doc").hexdigest(),
        "storage_key": "sha256/ab/secret.pdf",
        "status": DocumentStatus.COMPLETED.value,
        "attempts": 1,
        "error_code": None,
        "error_message": None,
        "processing_token": "internal-token",
        "lease_expires_at": datetime(2026, 1, 1, tzinfo=UTC),
        "processing_stage": "completed",
        "stage_started_at": datetime(2026, 1, 1, tzinfo=UTC),
        "origin": "manual_upload",
        "source_url": None,
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
        "updated_at": datetime(2026, 1, 2, tzinfo=UTC),
    }
    fields.update(overrides)
    return Document(**fields)  # type: ignore[arg-type]


def _extraction(document_id: int = 1, **overrides: Any) -> ExtractionResult:
    """Construct an in-memory ExtractionResult for unit tests."""
    fields: dict[str, Any] = {
        "id": 7,
        "document_id": document_id,
        "parser_name": "pypdf",
        "parser_version": "5.0.0",
        "run_at": datetime(2026, 1, 1, tzinfo=UTC),
        "page_count": 2,
        "extracted_metadata": {"title": "Paper"},
        "pages": [{"page_number": 1, "text": "hello"}, {"page_number": 2, "text": ""}],
        "warnings": [{"code": "page_empty", "message": "empty page", "page_number": 2}],
    }
    fields.update(overrides)
    return ExtractionResult(**fields)  # type: ignore[arg-type]


@pytest.fixture
async def pg_client(pg_session: AsyncSession, tmp_path: Path) -> AsyncIterator[AsyncClient]:
    """API client wired to real services on the migrated test database."""
    storage = LocalStorageAdapter(tmp_path / "documents")
    app = _build_app(DocumentService(pg_session, storage), PaperService(pg_session, FakeProvider()))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client
    app.dependency_overrides.clear()


async def _create_paper(session: AsyncSession, external_id: str = "W1") -> Paper:
    """Insert and commit a minimal paper row."""
    paper = Paper(source="openalex", external_id=external_id, title=f"Paper {external_id}")
    session.add(paper)
    await session.commit()
    return paper


async def _create_document(session: AsyncSession, seed: str, **overrides: Any) -> Document:
    """Insert and commit a document row with optional status overrides."""
    paper = await _create_paper(session, external_id=f"W-{seed}")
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
    if "status" in overrides:
        updated = await repo.update_status(
            document.id,
            overrides["status"],
            attempts=overrides.get("attempts"),
            error_code=overrides.get("error_code"),
        )
        document = updated if updated is not None else document
    await session.commit()
    return document


async def _add_extraction(session: AsyncSession, document_id: int, run_at: datetime) -> int:
    """Insert and commit one successful extraction run; return its id."""
    repo = ExtractionResultRepository(session)
    result = await repo.add(
        ExtractionResult(
            document_id=document_id,
            parser_name="pypdf",
            parser_version="5.0.0",
            page_count=2,
            extracted_metadata={"title": "T", "author": None},
            pages=[{"page_number": 1, "text": "first"}, {"page_number": 2, "text": ""}],
            warnings=[{"code": "page_empty", "message": "empty page", "page_number": 2}],
            run_at=run_at,
        )
    )
    await session.commit()
    return result.id


class TestExtractionEndpointsUnit:
    """Routing and serialization checks against a mocked DocumentService."""

    async def test_missing_document_returns_404(self) -> None:
        service = AsyncMock(spec=DocumentService)
        service.get_document.return_value = None
        async with await _client_for(service) as client:
            assert (await client.get("/api/v1/documents/999/extraction")).status_code == 404
            assert (await client.get("/api/v1/documents/999/extractions")).status_code == 404
            assert (await client.get("/api/v1/documents/999/extractions/1")).status_code == 404

    async def test_latest_extraction_serialized(self) -> None:
        service = AsyncMock(spec=DocumentService)
        service.get_document.return_value = _document()
        service.get_latest_extraction.return_value = _extraction()
        async with await _client_for(service) as client:
            response = await client.get("/api/v1/documents/1/extraction")
        assert response.status_code == 200
        data = response.json()
        assert data["available"] is True
        assert data["extraction"]["id"] == 7
        assert data["extraction"]["pages"][1]["text"] == ""

    async def test_no_extraction_available_flag(self) -> None:
        service = AsyncMock(spec=DocumentService)
        service.get_document.return_value = _document(status=DocumentStatus.PENDING.value)
        service.get_latest_extraction.return_value = None
        async with await _client_for(service) as client:
            response = await client.get("/api/v1/documents/1/extraction")
        assert response.status_code == 200
        assert response.json() == {"available": False, "extraction": None}

    async def test_specific_extraction_missing_returns_404(self) -> None:
        service = AsyncMock(spec=DocumentService)
        service.get_document.return_value = _document()
        service.get_extraction.return_value = None
        async with await _client_for(service) as client:
            response = await client.get("/api/v1/documents/1/extractions/42")
        assert response.status_code == 404

    async def test_internal_fields_never_exposed(self) -> None:
        service = AsyncMock(spec=DocumentService)
        service.get_document.return_value = _document()
        service.get_latest_extraction.return_value = _extraction()
        async with await _client_for(service) as client:
            document_body = (await client.get("/api/v1/documents/1")).json()
            extraction_body = (await client.get("/api/v1/documents/1/extraction")).json()
        for body in (document_body, extraction_body):
            assert "processing_token" not in str(body)
            assert "internal-token" not in str(body)
            assert "lease_expires_at" not in str(body)
            assert "storage_key" not in str(body)
            assert "secret.pdf" not in str(body)
            assert "error_message" not in body


class TestLatestExtractionIntegration:
    async def test_latest_extraction_returned(
        self, pg_client: AsyncClient, pg_session: AsyncSession
    ) -> None:
        document = await _create_document(pg_session, "latest-ok")
        oldest = await _add_extraction(pg_session, document.id, datetime(2026, 1, 1, tzinfo=UTC))
        newest = await _add_extraction(pg_session, document.id, datetime(2026, 2, 1, tzinfo=UTC))
        response = await pg_client.get(f"/api/v1/documents/{document.id}/extraction")
        assert response.status_code == 200
        data = response.json()
        assert data["available"] is True
        assert data["extraction"]["id"] == newest
        assert data["extraction"]["id"] != oldest
        assert data["extraction"]["document_id"] == document.id
        assert data["extraction"]["parser_name"] == "pypdf"
        assert data["extraction"]["page_count"] == 2

    async def test_no_extraction_yet(
        self, pg_client: AsyncClient, pg_session: AsyncSession
    ) -> None:
        document = await _create_document(pg_session, "no-ext")
        response = await pg_client.get(f"/api/v1/documents/{document.id}/extraction")
        assert response.status_code == 200
        assert response.json() == {"available": False, "extraction": None}

    async def test_missing_document_returns_404(self, pg_client: AsyncClient) -> None:
        assert (await pg_client.get("/api/v1/documents/999999/extraction")).status_code == 404

    async def test_empty_pages_preserved(
        self, pg_client: AsyncClient, pg_session: AsyncSession
    ) -> None:
        document = await _create_document(pg_session, "empty-page")
        await _add_extraction(pg_session, document.id, datetime(2026, 1, 1, tzinfo=UTC))
        data = (await pg_client.get(f"/api/v1/documents/{document.id}/extraction")).json()
        pages = data["extraction"]["pages"]
        assert len(pages) == 2
        assert pages[1] == {"page_number": 2, "text": ""}

    async def test_warnings_preserved(
        self, pg_client: AsyncClient, pg_session: AsyncSession
    ) -> None:
        document = await _create_document(pg_session, "warnings")
        await _add_extraction(pg_session, document.id, datetime(2026, 1, 1, tzinfo=UTC))
        data = (await pg_client.get(f"/api/v1/documents/{document.id}/extraction")).json()
        assert data["extraction"]["warnings"] == [
            {"code": "page_empty", "message": "empty page", "page_number": 2}
        ]

    async def test_metadata_serialized(
        self, pg_client: AsyncClient, pg_session: AsyncSession
    ) -> None:
        document = await _create_document(pg_session, "metadata")
        await _add_extraction(pg_session, document.id, datetime(2026, 1, 1, tzinfo=UTC))
        data = (await pg_client.get(f"/api/v1/documents/{document.id}/extraction")).json()
        assert data["extraction"]["extracted_metadata"] == {"title": "T", "author": None}

    async def test_failed_latest_does_not_hide_success(
        self, pg_client: AsyncClient, pg_session: AsyncSession
    ) -> None:
        document = await _create_document(
            pg_session,
            "failed-after-success",
            status=DocumentStatus.FAILED.value,
            error_code="pdf_read_failed",
        )
        successful = await _add_extraction(
            pg_session, document.id, datetime(2026, 1, 1, tzinfo=UTC)
        )
        response = await pg_client.get(f"/api/v1/documents/{document.id}/extraction")
        assert response.status_code == 200
        assert response.json()["available"] is True
        assert response.json()["extraction"]["id"] == successful
        # The document response still reports the failed latest attempt.
        document_body = (await pg_client.get(f"/api/v1/documents/{document.id}")).json()
        assert document_body["status"] == "failed"
        assert document_body["error_code"] == "pdf_read_failed"

    async def test_no_internal_fields_leaked(
        self, pg_client: AsyncClient, pg_session: AsyncSession
    ) -> None:
        document = await _create_document(pg_session, "leak-check")
        extraction_id = await _add_extraction(
            pg_session, document.id, datetime(2026, 1, 1, tzinfo=UTC)
        )
        latest = await pg_client.get(f"/api/v1/documents/{document.id}/extraction")
        history = await pg_client.get(f"/api/v1/documents/{document.id}/extractions")
        specific = await pg_client.get(
            f"/api/v1/documents/{document.id}/extractions/{extraction_id}"
        )
        for response in (latest, history, specific):
            assert response.status_code == 200
            assert "storage_key" not in response.text
            assert "processing_token" not in response.text
            assert "lease_expires_at" not in response.text
            assert "error_message" not in response.text


class TestExtractionHistoryIntegration:
    async def test_history_deterministic_order(
        self, pg_client: AsyncClient, pg_session: AsyncSession
    ) -> None:
        document = await _create_document(pg_session, "history")
        first = await _add_extraction(pg_session, document.id, datetime(2026, 1, 1, tzinfo=UTC))
        second = await _add_extraction(pg_session, document.id, datetime(2026, 2, 1, tzinfo=UTC))
        third = await _add_extraction(pg_session, document.id, datetime(2026, 3, 1, tzinfo=UTC))
        response = await pg_client.get(f"/api/v1/documents/{document.id}/extractions")
        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 3
        assert [item["id"] for item in data["items"]] == [third, second, first]
        # Compact schema: run metadata only, no page content.
        assert "pages" not in data["items"][0]
        assert "warnings" not in data["items"][0]

    async def test_history_empty(self, pg_client: AsyncClient, pg_session: AsyncSession) -> None:
        document = await _create_document(pg_session, "history-empty")
        response = await pg_client.get(f"/api/v1/documents/{document.id}/extractions")
        assert response.status_code == 200
        assert response.json() == {"items": [], "total": 0}

    async def test_history_missing_document_returns_404(self, pg_client: AsyncClient) -> None:
        assert (await pg_client.get("/api/v1/documents/999999/extractions")).status_code == 404

    async def test_specific_extraction_retrievable(
        self, pg_client: AsyncClient, pg_session: AsyncSession
    ) -> None:
        document = await _create_document(pg_session, "specific")
        old_id = await _add_extraction(pg_session, document.id, datetime(2026, 1, 1, tzinfo=UTC))
        new_id = await _add_extraction(pg_session, document.id, datetime(2026, 2, 1, tzinfo=UTC))
        response = await pg_client.get(f"/api/v1/documents/{document.id}/extractions/{old_id}")
        assert response.status_code == 200
        assert response.json()["id"] == old_id
        # The newest run remains reachable too.
        newest = await pg_client.get(f"/api/v1/documents/{document.id}/extractions/{new_id}")
        assert newest.json()["id"] == new_id

    async def test_foreign_extraction_returns_404(
        self, pg_client: AsyncClient, pg_session: AsyncSession
    ) -> None:
        document = await _create_document(pg_session, "owner")
        other = await _create_document(pg_session, "intruder")
        foreign_id = await _add_extraction(pg_session, other.id, datetime(2026, 1, 1, tzinfo=UTC))
        response = await pg_client.get(f"/api/v1/documents/{document.id}/extractions/{foreign_id}")
        assert response.status_code == 404

    async def test_history_includes_runs_before_later_failure(
        self, pg_client: AsyncClient, pg_session: AsyncSession
    ) -> None:
        document = await _create_document(
            pg_session,
            "history-failed",
            status=DocumentStatus.FAILED.value,
            error_code="pdf_invalid",
        )
        run_id = await _add_extraction(pg_session, document.id, datetime(2026, 1, 1, tzinfo=UTC))
        data = (await pg_client.get(f"/api/v1/documents/{document.id}/extractions")).json()
        assert [item["id"] for item in data["items"]] == [run_id]
