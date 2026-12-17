"""Tests for the Visual Assets API (Task 07.4-V6).

Unit tests cover routing, status codes and error mapping with mocked
services; integration tests run against the dedicated migrated PostgreSQL
test database (``pg_session``, skipped when ``TEST_DATABASE_URL`` is unset)
and verify real ownership scoping, dedupe semantics and the stored-content
endpoint. Synthetic PDF fixtures only; no external services.
"""

import hashlib
from collections.abc import AsyncGenerator
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from researchos.api.deps import (
    get_region_extraction_service,
    get_visual_extraction_service,
    get_visual_query_service,
)
from researchos.documents.models import Document, ExtractionResult
from researchos.documents.storage import LocalStorageAdapter
from researchos.documents.visuals.exceptions import (
    VisualDocumentNotFoundError,
    VisualSourceExtractionMismatchError,
)
from researchos.documents.visuals.models import (
    VisualAsset,
    VisualExtractionRun,
    VisualExtractionRunStatus,
)
from researchos.documents.visuals.query_service import VisualQueryService
from researchos.documents.visuals.region_service import RegionExtractionService
from researchos.documents.visuals.service import VisualExtractionService, VisualRunEnqueueOutcome
from researchos.main import create_app
from researchos.papers.models import Paper

from .visuals_fixtures import build_pdf, jpeg_xobject

# Internal worker fields that must NEVER appear in API responses.
_FORBIDDEN_KEYS = {
    "processing_token",
    "lease_expires_at",
    "error_message",
    "engine_params",
    "engine_params_sha256",
    "input_sha256",
    "storage_key",
}


def _run(**overrides: Any) -> VisualExtractionRun:
    values: dict[str, Any] = {
        "id": 11,
        "document_id": 3,
        "source_extraction_id": 5,
        "extractor_name": "pypdf-embedded",
        "extractor_version": "0.2.0",
        "engine_params": {"max_assets_per_run": 500},
        "engine_params_sha256": "a" * 64,
        "input_sha256": "b" * 64,
        "status": VisualExtractionRunStatus.PENDING.value,
        "attempts": 0,
        "error_code": None,
        "error_message": None,
        "processing_token": "secret-token",
        "lease_expires_at": None,
        "page_count": 2,
        "asset_count": 0,
        "completed_at": None,
        "warnings": [],
        "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "updated_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
    }
    values.update(overrides)
    run = VisualExtractionRun()
    for key, value in values.items():
        setattr(run, key, value)
    return run


def _build_app(extraction_service: Any, region_service: Any, query_service: Any) -> FastAPI:
    """Wire a test app with overridden visual service dependencies."""
    app = create_app()

    async def override_extraction() -> AsyncGenerator[Any, None]:
        yield extraction_service

    async def override_region() -> AsyncGenerator[Any, None]:
        yield region_service

    async def override_query() -> AsyncGenerator[Any, None]:
        yield query_service

    app.dependency_overrides[get_visual_extraction_service] = override_extraction
    app.dependency_overrides[get_region_extraction_service] = override_region
    app.dependency_overrides[get_visual_query_service] = override_query
    return app


async def _client_for(
    extraction_service: Any, region_service: Any, query_service: Any
) -> AsyncClient:
    app = _build_app(extraction_service, region_service, query_service)
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


class TestEnqueueEndpointUnit:
    """Routing, status codes and error mapping of the two POST endpoints."""

    async def test_new_run_returns_202_with_created_flag(self) -> None:
        extraction_service = AsyncMock()
        extraction_service.enqueue_extraction.return_value = VisualRunEnqueueOutcome(
            run_id=11, created=True
        )
        query_service = AsyncMock()
        query_service.get_run_for_document.return_value = _run()
        async with await _client_for(extraction_service, AsyncMock(), query_service) as client:
            response = await client.post(
                "/api/v1/documents/3/extractions/5/visual-runs/embedded-raster"
            )
        assert response.status_code == 202
        body = response.json()
        assert body["created"] is True
        assert body["run"]["id"] == 11
        extraction_service.enqueue_extraction.assert_awaited_once_with(3, 5)

    async def test_reused_active_run_returns_200(self) -> None:
        extraction_service = AsyncMock()
        extraction_service.enqueue_extraction.return_value = VisualRunEnqueueOutcome(
            run_id=11, created=False
        )
        query_service = AsyncMock()
        query_service.get_run_for_document.return_value = _run()
        async with await _client_for(extraction_service, AsyncMock(), query_service) as client:
            response = await client.post(
                "/api/v1/documents/3/extractions/5/visual-runs/embedded-raster"
            )
        assert response.status_code == 200
        assert response.json()["created"] is False

    async def test_region_enqueue_routes_to_region_service(self) -> None:
        region_service = AsyncMock()
        region_service.enqueue_region_extraction.return_value = VisualRunEnqueueOutcome(
            run_id=12, created=True
        )
        query_service = AsyncMock()
        query_service.get_run_for_document.return_value = _run(
            id=12, extractor_name="pdfplumber-regions", extractor_version="0.3.0"
        )
        async with await _client_for(AsyncMock(), region_service, query_service) as client:
            response = await client.post(
                "/api/v1/documents/3/extractions/5/visual-runs/rendered-region"
            )
        assert response.status_code == 202
        assert response.json()["run"]["extractor_name"] == "pdfplumber-regions"
        region_service.enqueue_region_extraction.assert_awaited_once_with(3, 5)

    @pytest.mark.parametrize(
        ("exc", "expected_status"),
        [
            (VisualDocumentNotFoundError("no doc"), 404),
            (VisualSourceExtractionMismatchError("foreign"), 404),
        ],
    )
    async def test_post_error_mapping(self, exc: Exception, expected_status: int) -> None:
        extraction_service = AsyncMock()
        extraction_service.enqueue_extraction.side_effect = exc
        async with await _client_for(extraction_service, AsyncMock(), AsyncMock()) as client:
            response = await client.post(
                "/api/v1/documents/3/extractions/5/visual-runs/embedded-raster"
            )
        assert response.status_code == expected_status


class TestRetrievalEndpointUnit:
    """Routing and error mapping of the GET routes."""

    async def test_get_run_not_found_returns_404(self) -> None:
        query_service = AsyncMock()
        query_service.get_run_for_document.return_value = None
        async with await _client_for(AsyncMock(), AsyncMock(), query_service) as client:
            response = await client.get("/api/v1/documents/3/visual-runs/999")
        assert response.status_code == 404

    async def test_get_run_exposes_safe_fields_only(self) -> None:
        query_service = AsyncMock()
        query_service.get_run_for_document.return_value = _run(
            status=VisualExtractionRunStatus.FAILED.value,
            error_code="pdf_encrypted",
            error_message="internal parser detail must not leak",
        )
        async with await _client_for(AsyncMock(), AsyncMock(), query_service) as client:
            response = await client.get("/api/v1/documents/3/visual-runs/11")
        assert response.status_code == 200
        body = response.json()
        assert body["error_code"] == "pdf_encrypted"
        assert not _FORBIDDEN_KEYS.intersection(body)

    async def test_list_runs_returns_summaries_newest_first(self) -> None:
        query_service = AsyncMock()
        query_service.list_runs_for_document.return_value = [_run(id=12), _run(id=11)]
        async with await _client_for(AsyncMock(), AsyncMock(), query_service) as client:
            response = await client.get("/api/v1/documents/3/visual-runs")
        assert response.status_code == 200
        body = response.json()
        assert body["total"] == 2
        assert [item["id"] for item in body["items"]] == [12, 11]
        query_service.list_runs_for_document.assert_awaited_once_with(3)

    async def test_list_runs_unknown_document_returns_404(self) -> None:
        query_service = AsyncMock()
        query_service.list_runs_for_document.side_effect = VisualDocumentNotFoundError("gone")
        async with await _client_for(AsyncMock(), AsyncMock(), query_service) as client:
            response = await client.get("/api/v1/documents/999/visual-runs")
        assert response.status_code == 404

    async def test_assets_pagination_validation(self) -> None:
        query_service = AsyncMock()
        async with await _client_for(AsyncMock(), AsyncMock(), query_service) as client:
            assert (
                await client.get("/api/v1/documents/3/visual-runs/11/assets?page=0")
            ).status_code == 422
            assert (
                await client.get("/api/v1/documents/3/visual-runs/11/assets?per_page=101")
            ).status_code == 422

    async def test_assets_not_found_returns_404(self) -> None:
        query_service = AsyncMock()
        query_service.get_assets_page_for_run.return_value = None
        async with await _client_for(AsyncMock(), AsyncMock(), query_service) as client:
            response = await client.get("/api/v1/documents/3/visual-runs/999/assets")
        assert response.status_code == 404

    async def test_get_asset_not_found_returns_404(self) -> None:
        query_service = AsyncMock()
        query_service.get_asset_for_document.return_value = None
        async with await _client_for(AsyncMock(), AsyncMock(), query_service) as client:
            response = await client.get("/api/v1/documents/3/visual-assets/77")
        assert response.status_code == 404

    async def test_content_missing_object_returns_404(self) -> None:
        query_service = AsyncMock()
        query_service.get_asset_for_document.return_value = _asset()
        query_service.read_asset_content.return_value = None
        async with await _client_for(AsyncMock(), AsyncMock(), query_service) as client:
            response = await client.get("/api/v1/documents/3/visual-assets/7/content")
        assert response.status_code == 404

    async def test_content_serves_stored_bytes(self) -> None:
        query_service = AsyncMock()
        query_service.get_asset_for_document.return_value = _asset()
        query_service.read_asset_content.return_value = b"\x89PNG-bytes"
        async with await _client_for(AsyncMock(), AsyncMock(), query_service) as client:
            response = await client.get("/api/v1/documents/3/visual-assets/7/content")
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/png"
        assert response.content == b"\x89PNG-bytes"


def _asset(**overrides: Any) -> VisualAsset:
    values: dict[str, Any] = {
        "id": 7,
        "run_id": 11,
        "page_number": 1,
        "ordinal": 0,
        "method": "embedded_raster",
        "asset_type": "unknown",
        "type_source": "default",
        "type_confidence": None,
        "bbox": None,
        "page_rotation": None,
        "pixel_width": 16,
        "pixel_height": 16,
        "mime_type": "image/png",
        "file_size_bytes": 123,
        "content_sha256": "a" * 64,
        "storage_key": "sha256/aa/" + "a" * 64 + ".png",
        "source_xref": 3,
        "ambiguity_flags": [],
        "warnings": [],
        "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
    }
    values.update(overrides)
    asset = VisualAsset()
    for key, value in values.items():
        setattr(asset, key, value)
    return asset


async def _create_anchor(
    pg_session: AsyncSession, pdf_bytes: bytes, storage: LocalStorageAdapter, external_id: str
) -> tuple[Document, ExtractionResult]:
    """Persist the PDF into storage and build the paper->document->extraction chain."""
    checksum = hashlib.sha256(pdf_bytes).hexdigest()
    storage.save(checksum, BytesIO(pdf_bytes))
    paper = Paper(source="openalex", external_id=external_id, title=f"Paper {external_id}")
    pg_session.add(paper)
    await pg_session.commit()
    document = Document(
        paper_id=paper.id,
        original_filename="paper.pdf",
        mime_type="application/pdf",
        file_size_bytes=len(pdf_bytes),
        sha256_checksum=checksum,
        storage_key=f"sha256/{checksum[:2]}/{checksum}.pdf",
    )
    pg_session.add(document)
    await pg_session.commit()
    result = ExtractionResult(
        document_id=document.id,
        parser_name="pypdf",
        parser_version="7.3.1",
        page_count=1,
        extracted_metadata={},
        pages=[{"page_number": 1, "text": "Hello"}],
        warnings=[],
    )
    pg_session.add(result)
    await pg_session.commit()
    return document, result


def _raster_pdf() -> bytes:
    return build_pdf([jpeg_xobject("Im0", 16, 16)], [["Im0"]])


class TestVisualAPIIntegration:
    """Real routing + ownership scoping against the migrated test database."""

    @pytest.fixture
    async def pg_visuals(
        self, pg_session: AsyncSession, tmp_path: Path, migrated_test_database: str
    ) -> AsyncGenerator[
        tuple[AsyncClient, AsyncSession, Document, ExtractionResult, LocalStorageAdapter], None
    ]:
        storage = LocalStorageAdapter(tmp_path / "store")
        document, extraction = await _create_anchor(pg_session, _raster_pdf(), storage, "API1")
        # Production binds exactly one session per request (``get_session``),
        # so a read inside one request never leaves an open transaction for
        # the next request. Mirror that here: reusing a single pg_session
        # across requests would leave the query service's autobegin read
        # transaction open and make the next ``session.begin()`` fail.
        engine = create_async_engine(migrated_test_database, poolclass=NullPool)
        session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

        async def override_extraction() -> AsyncGenerator[Any, None]:
            async with session_factory() as session:
                yield VisualExtractionService(session, storage)

        async def override_region() -> AsyncGenerator[Any, None]:
            async with session_factory() as session:
                yield RegionExtractionService(session, storage)

        async def override_query() -> AsyncGenerator[Any, None]:
            async with session_factory() as session:
                yield VisualQueryService(session, storage)

        app = create_app()
        app.dependency_overrides[get_visual_extraction_service] = override_extraction
        app.dependency_overrides[get_region_extraction_service] = override_region
        app.dependency_overrides[get_visual_query_service] = override_query
        try:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                yield client, pg_session, document, extraction, storage
        finally:
            app.dependency_overrides.clear()
            await engine.dispose()

    async def test_post_enqueue_creates_pending_run(self, pg_visuals: Any) -> None:
        client, _session, document, extraction, _storage = pg_visuals
        response = await client.post(
            f"/api/v1/documents/{document.id}/extractions/{extraction.id}/visual-runs/embedded-raster"
        )
        assert response.status_code == 202
        body = response.json()
        assert body["created"] is True
        assert body["run"]["status"] == "pending"
        assert body["run"]["extractor_name"] == "pypdf-embedded"
        assert not _FORBIDDEN_KEYS.intersection(body["run"])

    async def test_post_enqueue_reuses_active_run(self, pg_visuals: Any) -> None:
        client, _session, document, extraction, _storage = pg_visuals
        url = f"/api/v1/documents/{document.id}/extractions/{extraction.id}/visual-runs/embedded-raster"
        first = await client.post(url)
        second = await client.post(url)
        assert first.status_code == 202
        assert second.status_code == 200
        assert second.json()["created"] is False
        assert second.json()["run"]["id"] == first.json()["run"]["id"]

    async def test_two_kinds_never_share_dedupe(self, pg_visuals: Any) -> None:
        client, _session, document, extraction, _storage = pg_visuals
        first = await client.post(
            f"/api/v1/documents/{document.id}/extractions/{extraction.id}/visual-runs/embedded-raster"
        )
        second = await client.post(
            f"/api/v1/documents/{document.id}/extractions/{extraction.id}/visual-runs/rendered-region"
        )
        assert first.status_code == 202
        assert second.status_code == 202
        assert first.json()["run"]["id"] != second.json()["run"]["id"]
        assert second.json()["run"]["extractor_name"] == "pdfplumber-regions"

    async def test_enqueue_foreign_extraction_is_404(self, pg_visuals: Any) -> None:
        client, session, document, _extraction, storage = pg_visuals
        _other_doc, other_extraction = await _create_anchor(session, _raster_pdf(), storage, "API2")
        response = await client.post(
            f"/api/v1/documents/{document.id}/extractions/{other_extraction.id}/visual-runs/embedded-raster"
        )
        assert response.status_code == 404

    async def test_get_run_and_assets_are_document_scoped(self, pg_visuals: Any) -> None:
        client, session, document, extraction, storage = pg_visuals
        # A second document must not see the first document's runs/assets.
        other_doc, _other_extraction = await _create_anchor(session, _raster_pdf(), storage, "API3")
        enqueue = await VisualExtractionService(session, storage).run_extraction(
            document.id, extraction.id
        )
        foreign_run = await client.get(
            f"/api/v1/documents/{other_doc.id}/visual-runs/{enqueue.run_id}"
        )
        assert foreign_run.status_code == 404
        foreign_assets = await client.get(
            f"/api/v1/documents/{other_doc.id}/visual-runs/{enqueue.run_id}/assets"
        )
        assert foreign_assets.status_code == 404

    async def test_assets_listing_and_content_flow(self, pg_visuals: Any) -> None:
        client, session, document, extraction, storage = pg_visuals
        enqueue = await VisualExtractionService(session, storage).run_extraction(
            document.id, extraction.id
        )
        listed = await client.get(
            f"/api/v1/documents/{document.id}/visual-runs/{enqueue.run_id}/assets?page=1&per_page=20"
        )
        assert listed.status_code == 200
        body = listed.json()
        assert body["total"] == 1
        item = body["items"][0]
        assert item["method"] == "embedded_raster"
        assert item["bbox"] is None  # placement unknown: never fabricated
        assert "storage_key" not in item

        asset_id = item["id"]
        metadata = await client.get(f"/api/v1/documents/{document.id}/visual-assets/{asset_id}")
        assert metadata.status_code == 200
        assert "storage_key" not in metadata.json()

        content = await client.get(
            f"/api/v1/documents/{document.id}/visual-assets/{asset_id}/content"
        )
        assert content.status_code == 200
        assert content.headers["content-type"] == "image/png"
        assert hashlib.sha256(content.content).hexdigest() == item["content_sha256"]
