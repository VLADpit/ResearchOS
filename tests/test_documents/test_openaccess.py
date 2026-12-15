"""Tests for the Open Access PDF acquisition module (Task 07.2).

Covers, without any real network access:

- candidate discovery from stored OpenAlex metadata (OA PDF present, several
  locations, no PDF, closed-only locations, malformed metadata);
- the SSRF safety validator (schemes, credentials, literal IPs, DNS answers,
  redirect targets, sanitization);
- the streaming downloader (success, redirects — including redirects to
  forbidden IPs and rebinding-style resolver flips — oversized payloads,
  non-PDF bodies, network errors);
- PostgreSQL integration of discovery/fetch/reprocess API endpoints with a
  LocalStorageAdapter in ``tmp_path`` and a ``MockTransport`` downloader.
"""

import io
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.api.deps import (
    get_document_service,
    get_openaccess_service,
    get_paper_service,
)
from researchos.documents.openaccess import (
    OADownloadError,
    OpenAccessService,
    UnsafeUrlError,
    discover_oa_candidates,
)
from researchos.documents.openaccess.downloader import PdfDownloader
from researchos.documents.openaccess.safety import (
    sanitize_source_url,
    validate_url_safe,
)
from researchos.documents.service import (
    DocumentService,
    FileTooLargeError,
    UnsupportedFileTypeError,
)
from researchos.documents.storage import LocalStorageAdapter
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


def _public_resolver(host: str) -> Any:
    """Resolver double answering every hostname with one public IP."""

    async def resolve(name: str) -> tuple[str, ...]:
        return ("93.184.216.34",)

    return resolve


def _mock_client(handler: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _pdf_handler(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, content=PDF_CONTENT)


# ---------------------------------------------------------------------------
# Discovery (pure unit tests over stored raw_metadata)
# ---------------------------------------------------------------------------


class TestDiscovery:
    def test_best_oa_location_first_and_deduped(self) -> None:
        raw = {
            "best_oa_location": {
                "pdf_url": "https://oa.example.org/best.pdf",
                "landing_page_url": "https://oa.example.org/",
                "is_oa": True,
            },
            "locations": [
                {
                    "pdf_url": "https://oa.example.org/best.pdf",
                    "landing_page_url": "https://oa.example.org/",
                    "is_oa": True,
                },
                {
                    "pdf_url": "https://arxiv.org/pdf/1234.pdf",
                    "landing_page_url": "https://arxiv.org/abs/1234",
                    "is_oa": True,
                },
            ],
        }
        candidates = discover_oa_candidates(raw)
        assert [c.url for c in candidates] == [
            "https://oa.example.org/best.pdf",
            "https://arxiv.org/pdf/1234.pdf",
        ]
        assert candidates[0].source_type == "best_oa_location"
        assert candidates[1].source_type == "location"

    def test_locations_without_best_oa_location(self) -> None:
        raw = {
            "locations": [
                {"pdf_url": "https://a.example.org/one.pdf"},
                {"pdf_url": "https://b.example.org/two.pdf"},
            ]
        }
        assert len(discover_oa_candidates(raw)) == 2

    def test_no_pdf_url_yields_empty(self) -> None:
        raw = {
            "best_oa_location": {"landing_page_url": "https://pub.example.org/article"},
            "locations": [{"landing_page_url": "https://pub.example.org/article"}],
        }
        assert discover_oa_candidates(raw) == ()

    def test_malformed_metadata_never_raises(self) -> None:
        for raw in [
            {},
            {"locations": "not-a-list"},
            {"locations": [None, 42, {"pdf_url": 7}, {"pdf_url": "ftp://x/y.pdf"}]},
            {"best_oa_location": None},
        ]:
            assert discover_oa_candidates(raw) == ()


# ---------------------------------------------------------------------------
# Safety validator (pure unit tests, injected resolver)
# ---------------------------------------------------------------------------


class TestSafety:
    async def test_http_and_https_allowed(self) -> None:
        resolver = _public_resolver("x")
        assert await validate_url_safe("https://oa.example.org/a.pdf", resolver=resolver)
        assert await validate_url_safe("http://oa.example.org/a.pdf", resolver=resolver)

    @pytest.mark.parametrize(
        "url",
        [
            "ftp://files.example.org/paper.pdf",
            "file:///etc/passwd",
            "https://user:pass@example.org/a.pdf",
            "http://127.0.0.1/a.pdf",
            "http://169.254.169.254/latest/meta-data",
            "http://10.0.0.5/a.pdf",
            "http://192.168.1.1/a.pdf",
            "http://[::1]/a.pdf",
        ],
    )
    async def test_unsafe_urls_rejected(self, url: str) -> None:
        with pytest.raises(UnsafeUrlError):
            await validate_url_safe(url, resolver=_public_resolver("x"))

    async def test_hostname_resolving_to_private_ip_rejected(self) -> None:
        async def mixed(name: str) -> tuple[str, ...]:
            return ("93.184.216.34", "10.0.0.5")

        with pytest.raises(UnsafeUrlError):
            await validate_url_safe("https://evil.example.org/a.pdf", resolver=mixed)

    def test_sanitize_strips_query_and_fragment(self) -> None:
        sanitized = sanitize_source_url("https://oa.example.org/a.pdf?token=SECRET#frag")
        assert sanitized == "https://oa.example.org/a.pdf"
        assert "SECRET" not in sanitized

    def test_sanitize_truncates(self) -> None:
        long_url = "https://oa.example.org/" + "x" * 5000
        assert len(sanitize_source_url(long_url, max_length=100)) == 100


# ---------------------------------------------------------------------------
# Downloader (httpx MockTransport; never real network)
# ---------------------------------------------------------------------------


class TestDownloader:
    async def test_successful_download(self) -> None:
        downloader = PdfDownloader(
            resolver=_public_resolver("x"),
            client_factory=lambda: _mock_client(_pdf_handler),
        )
        content = await downloader.download("https://oa.example.org/paper.pdf")
        assert content == PDF_CONTENT

    async def test_redirect_then_success(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/paper":
                return httpx.Response(302, headers={"Location": "/final.pdf"})
            return httpx.Response(200, content=PDF_CONTENT)

        downloader = PdfDownloader(
            resolver=_public_resolver("x"), client_factory=lambda: _mock_client(handler)
        )
        content = await downloader.download("https://short.example.org/paper")
        assert content == PDF_CONTENT

    async def test_redirect_to_forbidden_ip_rejected(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "oa.example.org":
                return httpx.Response(302, headers={"Location": "http://169.254.169.254/x"})
            return httpx.Response(200, content=PDF_CONTENT)

        downloader = PdfDownloader(
            resolver=_public_resolver("x"), client_factory=lambda: _mock_client(handler)
        )
        with pytest.raises(UnsafeUrlError):
            await downloader.download("https://oa.example.org/paper.pdf")

    async def test_rebinding_between_hops_rejected(self) -> None:
        calls = {"n": 0}

        async def flipping(name: str) -> tuple[str, ...]:
            calls["n"] += 1
            if calls["n"] == 1:
                return ("93.184.216.34",)
            return ("10.0.0.5",)

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "oa.example.org":
                return httpx.Response(302, headers={"Location": "https://cdn.example.org/x.pdf"})
            return httpx.Response(200, content=PDF_CONTENT)

        downloader = PdfDownloader(resolver=flipping, client_factory=lambda: _mock_client(handler))
        with pytest.raises(UnsafeUrlError):
            await downloader.download("https://oa.example.org/paper.pdf")

    async def test_declared_oversize_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("researchos.documents.openaccess.downloader.MAX_DOWNLOAD_BYTES", 100)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, headers={"Content-Length": "1000"}, content=PDF_CONTENT)

        downloader = PdfDownloader(
            resolver=_public_resolver("x"), client_factory=lambda: _mock_client(handler)
        )
        with pytest.raises(FileTooLargeError):
            await downloader.download("https://oa.example.org/paper.pdf")

    async def test_streamed_oversize_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("researchos.documents.openaccess.downloader.MAX_DOWNLOAD_BYTES", 16)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=b"%PDF-" + b"x" * 100)

        downloader = PdfDownloader(
            resolver=_public_resolver("x"), client_factory=lambda: _mock_client(handler)
        )
        with pytest.raises(FileTooLargeError):
            await downloader.download("https://oa.example.org/paper.pdf")

    async def test_non_pdf_body_rejected(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=b"<html>not a pdf</html>")

        downloader = PdfDownloader(
            resolver=_public_resolver("x"), client_factory=lambda: _mock_client(handler)
        )
        with pytest.raises(UnsupportedFileTypeError):
            await downloader.download("https://oa.example.org/paper.pdf")

    async def test_error_status_maps_to_download_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500)

        downloader = PdfDownloader(
            resolver=_public_resolver("x"), client_factory=lambda: _mock_client(handler)
        )
        with pytest.raises(OADownloadError):
            await downloader.download("https://oa.example.org/paper.pdf")

    async def test_redirect_limit(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(302, headers={"Location": "https://oa.example.org/loop"})

        downloader = PdfDownloader(
            resolver=_public_resolver("x"), client_factory=lambda: _mock_client(handler)
        )
        with pytest.raises(OADownloadError):
            await downloader.download("https://oa.example.org/paper.pdf")

    async def test_network_error_maps_to_download_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("boom", request=request)

        downloader = PdfDownloader(
            resolver=_public_resolver("x"), client_factory=lambda: _mock_client(handler)
        )
        with pytest.raises(OADownloadError):
            await downloader.download("https://oa.example.org/paper.pdf")


# ---------------------------------------------------------------------------
# Service + API integration (PostgreSQL test database)
# ---------------------------------------------------------------------------


def _oa_raw_metadata() -> dict[str, Any]:
    return {
        "best_oa_location": {
            "pdf_url": "https://oa.example.org/best.pdf?token=SECRET",
            "landing_page_url": "https://oa.example.org/",
            "is_oa": True,
        },
        "locations": [
            {"pdf_url": "https://oa.example.org/best.pdf?token=SECRET", "is_oa": True},
            {
                "pdf_url": "https://arxiv.org/pdf/1234.pdf",
                "landing_page_url": "https://arxiv.org/abs/1234",
                "is_oa": True,
            },
        ],
    }


async def _create_paper(session: AsyncSession, raw_metadata: dict[str, Any]) -> Paper:
    paper = Paper(
        source="openalex",
        external_id="W-OA-1",
        title="OA paper",
        raw_metadata=raw_metadata,
    )
    session.add(paper)
    await session.commit()
    return paper


async def _upload_document(client: AsyncClient, paper: Paper) -> int:
    """Upload a synthetic PDF via the API; return the new document id."""
    upload = await client.post(
        f"/api/v1/papers/{paper.id}/documents",
        files={"file": ("paper.pdf", io.BytesIO(PDF_CONTENT), "application/pdf")},
    )
    return upload.json()["id"]


@pytest.fixture
async def oa_client(
    pg_session: AsyncSession, tmp_path: Path
) -> AsyncIterator[tuple[AsyncClient, LocalStorageAdapter]]:
    """API client with real services; the downloader uses MockTransport."""
    storage = LocalStorageAdapter(tmp_path / "documents")

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/denied":
            return httpx.Response(500)
        if path == "/notpdf":
            return httpx.Response(200, content=b"<html>no</html>")
        return httpx.Response(200, content=PDF_CONTENT)

    downloader = PdfDownloader(
        resolver=_public_resolver("x"),
        client_factory=lambda: _mock_client(handler),
    )
    oa_service = OpenAccessService(
        pg_session, storage, resolver=_public_resolver("x"), downloader=downloader
    )

    app = create_app()
    app.state.provider = FakeProvider()

    async def override_paper_service() -> AsyncIterator[PaperService]:
        yield PaperService(pg_session, FakeProvider())

    async def override_document_service() -> AsyncIterator[DocumentService]:
        yield DocumentService(pg_session, storage)

    async def override_oa_service() -> AsyncIterator[OpenAccessService]:
        yield oa_service

    app.dependency_overrides[get_paper_service] = override_paper_service
    app.dependency_overrides[get_document_service] = override_document_service
    app.dependency_overrides[get_openaccess_service] = override_oa_service

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, storage
    app.dependency_overrides.clear()


class TestOpenAccessApi:
    async def test_discovery_returns_candidates(self, oa_client, pg_session: AsyncSession) -> None:
        client, _ = oa_client
        paper = await _create_paper(pg_session, _oa_raw_metadata())
        response = await client.get(f"/api/v1/papers/{paper.id}/open-access")
        assert response.status_code == 200
        data = response.json()
        assert data["available"] is True
        assert data["closed_only"] is False
        assert data["reason"] is None
        assert [c["url"] for c in data["candidates"]] == [
            "https://oa.example.org/best.pdf?token=SECRET",
            "https://arxiv.org/pdf/1234.pdf",
        ]

    async def test_discovery_closed_only(self, oa_client, pg_session: AsyncSession) -> None:
        client, _ = oa_client
        paper = await _create_paper(
            pg_session,
            {"locations": [{"landing_page_url": "https://pub.example.org/article"}]},
        )
        data = (await client.get(f"/api/v1/papers/{paper.id}/open-access")).json()
        assert data["available"] is False
        assert data["closed_only"] is True
        assert data["reason"] == "locations_without_pdf"

    async def test_discovery_no_locations(self, oa_client, pg_session: AsyncSession) -> None:
        client, _ = oa_client
        paper = await _create_paper(pg_session, {})
        data = (await client.get(f"/api/v1/papers/{paper.id}/open-access")).json()
        assert data["available"] is False
        assert data["reason"] == "no_locations"

    async def test_discovery_missing_paper_404(self, oa_client) -> None:
        client, _ = oa_client
        response = await client.get("/api/v1/papers/999999/open-access")
        assert response.status_code == 404

    async def test_fetch_success_records_origin_and_sanitized_url(
        self, oa_client, pg_session: AsyncSession
    ) -> None:
        client, storage = oa_client
        paper = await _create_paper(pg_session, _oa_raw_metadata())
        response = await client.post(
            f"/api/v1/papers/{paper.id}/documents/open-access",
            json={"url": "https://oa.example.org/best.pdf?token=SECRET"},
        )
        assert response.status_code == 201
        data = response.json()
        assert data["status"] == "pending"
        assert data["origin"] == "open_access"
        assert data["source_url"] == "https://oa.example.org/best.pdf"
        assert "SECRET" not in data["source_url"]
        assert storage.exists(data["sha256_checksum"])

    async def test_fetch_duplicate_returns_409(self, oa_client, pg_session: AsyncSession) -> None:
        client, _ = oa_client
        paper = await _create_paper(pg_session, _oa_raw_metadata())
        body = {"url": "https://arxiv.org/pdf/1234.pdf"}
        first = await client.post(f"/api/v1/papers/{paper.id}/documents/open-access", json=body)
        assert first.status_code == 201
        second = await client.post(f"/api/v1/papers/{paper.id}/documents/open-access", json=body)
        assert second.status_code == 409

    async def test_fetch_arbitrary_url_rejected(self, oa_client, pg_session: AsyncSession) -> None:
        client, _ = oa_client
        paper = await _create_paper(pg_session, _oa_raw_metadata())
        response = await client.post(
            f"/api/v1/papers/{paper.id}/documents/open-access",
            json={"url": "https://evil.example.org/payload.pdf"},
        )
        assert response.status_code == 422

    async def test_fetch_unsafe_candidate_url_rejected(
        self, oa_client, pg_session: AsyncSession
    ) -> None:
        client, _ = oa_client
        paper = await _create_paper(
            pg_session,
            {"locations": [{"pdf_url": "http://127.0.0.1/internal.pdf"}]},
        )
        response = await client.post(
            f"/api/v1/papers/{paper.id}/documents/open-access",
            json={"url": "http://127.0.0.1/internal.pdf"},
        )
        assert response.status_code == 400

    async def test_fetch_source_error_maps_to_502(
        self, oa_client, pg_session: AsyncSession
    ) -> None:
        client, _ = oa_client
        paper = await _create_paper(
            pg_session,
            {"locations": [{"pdf_url": "https://oa.example.org/denied"}]},
        )
        response = await client.post(
            f"/api/v1/papers/{paper.id}/documents/open-access",
            json={"url": "https://oa.example.org/denied"},
        )
        assert response.status_code == 502

    async def test_fetch_non_pdf_maps_to_415(self, oa_client, pg_session: AsyncSession) -> None:
        client, _ = oa_client
        paper = await _create_paper(
            pg_session,
            {"locations": [{"pdf_url": "https://oa.example.org/notpdf"}]},
        )
        response = await client.post(
            f"/api/v1/papers/{paper.id}/documents/open-access",
            json={"url": "https://oa.example.org/notpdf"},
        )
        assert response.status_code == 415

    async def test_reprocess_failed_document(self, oa_client, pg_session: AsyncSession) -> None:
        client, _ = oa_client
        paper = await _create_paper(pg_session, {})
        document_id = await _upload_document(client, paper)
        from researchos.documents.models import DocumentStatus
        from researchos.documents.repository import DocumentRepository

        async with pg_session.begin():
            await DocumentRepository(pg_session).update_status(
                document_id, DocumentStatus.FAILED, error_code="pdf_invalid"
            )
        response = await client.post(f"/api/v1/documents/{document_id}/reprocess")
        assert response.status_code == 202
        data = response.json()
        assert data["status"] == "pending"
        assert data["processing_stage"] == "queued"

    async def test_reprocess_conflict_and_missing(
        self, oa_client, pg_session: AsyncSession
    ) -> None:
        client, _ = oa_client
        paper = await _create_paper(pg_session, {})
        document_id = await _upload_document(client, paper)
        # A pending document cannot be reprocessed.
        assert (await client.post(f"/api/v1/documents/{document_id}/reprocess")).status_code == 409
        assert (await client.post("/api/v1/documents/999999/reprocess")).status_code == 404
