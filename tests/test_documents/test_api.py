"""PostgreSQL integration tests for the Document API.

Requires the shared TEST_DATABASE_URL infrastructure from tests/conftest.py
(skipped when unset). A fake provider satisfies PaperService; storage is a
LocalStorageAdapter rooted in tmp_path so no test ever touches the real
project storage directory. Synthetic PDF bytes are used throughout.
"""

import hashlib
import io
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.api.deps import get_document_service, get_paper_service
from researchos.documents.models import Document
from researchos.documents.repository import DocumentRepository
from researchos.documents.service import DocumentService
from researchos.documents.storage import LocalStorageAdapter
from researchos.documents.storage.base import StorageError
from researchos.main import create_app
from researchos.papers.models import Paper
from researchos.papers.service import PaperService
from researchos.providers.base import PaperProvider

PDF_CONTENT = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"


class FakeProvider(PaperProvider):
    """Provider double that never calls OpenAlex."""

    async def search(
        self, query: str, page: int = 1, per_page: int = 10
    ) -> tuple[list[object], int]:
        return [], 0


async def _create_paper(session: AsyncSession, external_id: str = "W1") -> Paper:
    """Insert and commit a minimal paper row."""
    paper = Paper(source="openalex", external_id=external_id, title=f"Paper {external_id}")
    session.add(paper)
    await session.commit()
    return paper


def _build_app(paper_service: PaperService, document_service: DocumentService) -> FastAPI:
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


@pytest.fixture
async def doc_client(
    pg_session: AsyncSession, tmp_path: Path
) -> AsyncIterator[tuple[AsyncClient, LocalStorageAdapter]]:
    """API client wired to real services on the migrated test database."""
    storage = LocalStorageAdapter(tmp_path / "documents")
    app = _build_app(PaperService(pg_session, FakeProvider()), DocumentService(pg_session, storage))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, storage
    app.dependency_overrides.clear()


async def _upload(
    client: AsyncClient,
    paper_id: int,
    content: bytes = PDF_CONTENT,
    filename: str = "paper.pdf",
    content_type: str = "application/pdf",
):
    return await client.post(
        f"/api/v1/papers/{paper_id}/documents",
        files={"file": (filename, io.BytesIO(content), content_type)},
    )


class TestUploadEndpoint:
    async def test_upload_success(self, doc_client, pg_session: AsyncSession) -> None:
        client, storage = doc_client
        paper = await _create_paper(pg_session)
        response = await _upload(client, paper.id)

        assert response.status_code == 201
        data = response.json()
        assert data["status"] == "pending"
        assert data["paper_id"] == paper.id
        assert data["mime_type"] == "application/pdf"
        assert data["original_filename"] == "paper.pdf"
        assert data["file_size_bytes"] == len(PDF_CONTENT)
        assert storage.exists(data["sha256_checksum"])

    async def test_upload_octet_stream_accepted(self, doc_client, pg_session: AsyncSession) -> None:
        client, _ = doc_client
        paper = await _create_paper(pg_session)
        response = await _upload(client, paper.id, content_type="application/octet-stream")
        assert response.status_code == 201
        assert response.json()["mime_type"] == "application/pdf"

    async def test_upload_missing_paper_returns_404(self, doc_client) -> None:
        client, _ = doc_client
        response = await _upload(client, 999999)
        assert response.status_code == 404

    async def test_upload_duplicate_returns_409(self, doc_client, pg_session: AsyncSession) -> None:
        client, _ = doc_client
        paper = await _create_paper(pg_session)
        assert (await _upload(client, paper.id)).status_code == 201
        duplicate = await _upload(client, paper.id, filename="copy.pdf")
        assert duplicate.status_code == 409

    async def test_upload_same_pdf_different_paper_succeeds(
        self, doc_client, pg_session: AsyncSession
    ) -> None:
        client, storage = doc_client
        paper_one = await _create_paper(pg_session, "W1")
        paper_two = await _create_paper(pg_session, "W2")
        assert (await _upload(client, paper_one.id)).status_code == 201
        assert (await _upload(client, paper_two.id)).status_code == 201
        assert len(list(storage.root.rglob("*.pdf"))) == 1

    async def test_upload_too_large_returns_413(self, doc_client, pg_session: AsyncSession) -> None:
        client, _ = doc_client
        paper = await _create_paper(pg_session)
        oversized = b"x" * (50 * 1024 * 1024 + 1)
        response = await _upload(client, paper.id, content=oversized)
        assert response.status_code == 413

    async def test_upload_bad_signature_returns_415(
        self, doc_client, pg_session: AsyncSession
    ) -> None:
        client, _ = doc_client
        paper = await _create_paper(pg_session)
        response = await _upload(client, paper.id, content=b"not a PDF at all")
        assert response.status_code == 415

    async def test_upload_empty_file_returns_422(
        self, doc_client, pg_session: AsyncSession
    ) -> None:
        client, _ = doc_client
        paper = await _create_paper(pg_session)
        response = await _upload(client, paper.id, content=b"")
        assert response.status_code == 422

    async def test_upload_response_leaks_no_storage_details(
        self, doc_client, pg_session: AsyncSession
    ) -> None:
        client, _ = doc_client
        paper = await _create_paper(pg_session)
        response = await _upload(client, paper.id)
        assert response.status_code == 201
        assert "storage_key" not in response.text
        assert "sha256/" not in response.text
        assert "error_message" not in response.json()

    async def test_upload_storage_error_returns_503(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        paper = await _create_paper(pg_session)

        class FailingStorage(LocalStorageAdapter):
            def save(self, checksum: str, content: object) -> str:
                raise StorageError("disk unavailable")

        app = _build_app(
            PaperService(pg_session, FakeProvider()),
            DocumentService(pg_session, FailingStorage(tmp_path / "documents")),
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await _upload(client, paper.id)
        assert response.status_code == 503
        app.dependency_overrides.clear()


class TestUploadTransactionBoundary:
    """Regression tests for the upload transaction boundary (autobegin).

    Historically the router ran a paper-existence SELECT through
    ``PaperService`` before ``DocumentService.upload()`` opened its own
    ``session.begin()`` on the same shared request session; against a real
    PostgreSQL session that raised ``InvalidRequestError``. The existence
    check now lives inside the service's own first (read) transaction, so
    the real HTTP path (a SELECT before the write) is transaction-safe.
    """

    async def test_upload_after_select_on_shared_session_succeeds(
        self, doc_client, pg_session: AsyncSession
    ) -> None:
        client, _ = doc_client
        paper = await _create_paper(pg_session)
        paper_id = paper.id  # snapshot before rollback expires the ORM object
        # Reproduce the historical sequence: a plain SELECT autobegins a
        # transaction on the shared session. Ending it the way the
        # per-request session lifecycle does must leave upload unaffected.
        assert await pg_session.scalar(select(Paper.id).where(Paper.id == paper_id)) is not None
        assert pg_session.in_transaction()
        await pg_session.rollback()

        response = await _upload(client, paper_id)

        # A successful upload commits both transactions and leaves none open.
        assert response.status_code == 201
        assert not pg_session.in_transaction()

    async def test_missing_paper_returns_404_and_writes_nothing(
        self, doc_client, pg_session: AsyncSession
    ) -> None:
        client, storage = doc_client
        response = await _upload(client, 999999)

        assert response.status_code == 404
        assert response.json()["detail"] == "Paper not found."
        # The read transaction of the existence check committed and closed.
        assert not pg_session.in_transaction()
        count = await pg_session.scalar(select(func.count()).select_from(Document))
        assert count == 0
        # The existence check precedes the storage write: no orphan object.
        assert list(storage.root.rglob("*.pdf")) == []

    async def test_repeated_upload_returns_409_and_keeps_one_row(
        self, doc_client, pg_session: AsyncSession
    ) -> None:
        client, _ = doc_client
        paper = await _create_paper(pg_session)
        assert (await _upload(client, paper.id)).status_code == 201

        duplicate = await _upload(client, paper.id, filename="copy.pdf")

        assert duplicate.status_code == 409
        # The conflicting write transaction rolled back and closed.
        assert not pg_session.in_transaction()
        count = await pg_session.scalar(select(func.count()).select_from(Document))
        assert count == 1

    async def test_failure_inside_write_transaction_rolls_back(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        paper = await _create_paper(pg_session)
        storage = LocalStorageAdapter(tmp_path / "documents")
        document_service = DocumentService(pg_session, storage)

        class FailingStatusRepository(DocumentRepository):
            """Fails after the insert so the write transaction must roll back."""

            async def update_status(self, document_id: int, status: object) -> None:
                raise RuntimeError("simulated failure inside write transaction")

        document_service._repository = FailingStatusRepository(pg_session)
        app = _build_app(PaperService(pg_session, FakeProvider()), document_service)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            with pytest.raises(RuntimeError, match="simulated failure"):
                await _upload(client, paper.id)

        # The insert was rolled back with the failed transaction and the
        # session stays usable; the already stored object is kept for reuse.
        assert not pg_session.in_transaction()
        count = await pg_session.scalar(select(func.count()).select_from(Document))
        assert count == 0
        assert await pg_session.scalar(select(1)) == 1
        checksum = hashlib.sha256(PDF_CONTENT).hexdigest()
        assert storage.exists(checksum)
        app.dependency_overrides.clear()


class TestListEndpoint:
    async def test_empty_list(self, doc_client, pg_session: AsyncSession) -> None:
        client, _ = doc_client
        paper = await _create_paper(pg_session)
        response = await client.get(f"/api/v1/papers/{paper.id}/documents")
        assert response.status_code == 200
        assert response.json() == {"items": [], "total": 0, "page": 1, "per_page": 20}

    async def test_list_documents(self, doc_client, pg_session: AsyncSession) -> None:
        client, _ = doc_client
        paper = await _create_paper(pg_session)
        await _upload(client, paper.id, content=PDF_CONTENT)
        await _upload(client, paper.id, content=PDF_CONTENT + b"\n%% extra\n")
        response = await client.get(f"/api/v1/papers/{paper.id}/documents")
        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 2
        assert len(data["items"]) == 2

    async def test_pagination(self, doc_client, pg_session: AsyncSession) -> None:
        client, _ = doc_client
        paper = await _create_paper(pg_session)
        for index in range(3):
            await _upload(client, paper.id, content=PDF_CONTENT + bytes([index]))
        first = await client.get(f"/api/v1/papers/{paper.id}/documents?page=1&per_page=2")
        second = await client.get(f"/api/v1/papers/{paper.id}/documents?page=2&per_page=2")
        assert first.json()["total"] == 3
        assert len(first.json()["items"]) == 2
        assert len(second.json()["items"]) == 1

    async def test_invalid_pagination_returns_422(
        self, doc_client, pg_session: AsyncSession
    ) -> None:
        client, _ = doc_client
        paper = await _create_paper(pg_session)
        assert (await client.get(f"/api/v1/papers/{paper.id}/documents?page=0")).status_code == 422
        assert (
            await client.get(f"/api/v1/papers/{paper.id}/documents?per_page=0")
        ).status_code == 422
        assert (
            await client.get(f"/api/v1/papers/{paper.id}/documents?per_page=101")
        ).status_code == 422

    async def test_list_missing_paper_returns_404(self, doc_client) -> None:
        client, _ = doc_client
        response = await client.get("/api/v1/papers/999999/documents")
        assert response.status_code == 404


class TestGetEndpoint:
    async def test_get_document(self, doc_client, pg_session: AsyncSession) -> None:
        client, _ = doc_client
        paper = await _create_paper(pg_session)
        created = await _upload(client, paper.id)
        document_id = created.json()["id"]
        response = await client.get(f"/api/v1/documents/{document_id}")
        assert response.status_code == 200
        data = response.json()
        assert data["id"] == document_id
        assert data["status"] == "pending"
        assert "storage_key" not in response.text

    async def test_get_missing_document_returns_404(self, doc_client) -> None:
        client, _ = doc_client
        response = await client.get("/api/v1/documents/999999")
        assert response.status_code == 404
