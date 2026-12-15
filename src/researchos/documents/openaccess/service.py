"""Application service coordinating Open Access PDF discovery and fetching.

The service is FastAPI-free like the rest of the documents domain: it owns
its short read transactions, reuses the existing ingestion pipeline for
persistence and maps nothing to HTTP itself.

Fetch sequence (one explicit user action, never automatic):

1. discover candidates from the paper's stored ``raw_metadata`` (short read
   transaction; the paper must exist);
2. reject the requested URL unless it exactly matches a discovered
   candidate — arbitrary client URLs are never fetched;
3. validate the URL against the SSRF safety policy (scheme, DNS/IP);
4. stream-download the PDF with the 50 MiB cap and signature check;
5. persist through :meth:`DocumentService.upload` — which re-validates the
   payload, computes the SHA-256, stores it content-addressed and rejects
   duplicates of files already attached to the same paper — recording the
   ``open_access`` origin and the sanitized public source URL.

No database transaction is open while the download runs.
"""

import io
from urllib.parse import urlsplit

from sqlalchemy.ext.asyncio import AsyncSession

from researchos.documents.models import Document, DocumentOrigin
from researchos.documents.service import DocumentService, PaperNotFoundError
from researchos.documents.storage import StorageAdapter
from researchos.papers.models import Paper

from .discovery import OACandidate, discover_oa_candidates, has_any_location
from .downloader import PdfDownloader
from .exceptions import OAUrlNotAllowedError
from .safety import HostResolver, sanitize_source_url, validate_url_safe

_DEFAULT_FETCH_FILENAME = "open-access.pdf"
_MAX_FILENAME_LENGTH = 255


class OpenAccessService:
    """Coordinates OA candidate discovery, safe download and ingestion."""

    def __init__(
        self,
        session: AsyncSession,
        storage: StorageAdapter,
        *,
        resolver: HostResolver | None = None,
        downloader: PdfDownloader | None = None,
    ) -> None:
        self._session = session
        self._resolver = resolver
        self._document_service = DocumentService(session, storage)
        self._downloader = (
            downloader if downloader is not None else PdfDownloader(resolver=resolver)
        )

    async def discover(self, paper_id: int) -> tuple[OACandidate, ...]:
        """Return the OA PDF candidates of one paper.

        Raises:
            PaperNotFoundError: the paper does not exist locally. Read-only;
                runs in its own short transaction.
        """
        async with self._session.begin():
            paper = await self._session.get(Paper, paper_id)
        if paper is None:
            raise PaperNotFoundError(f"paper {paper_id} does not exist")
        return discover_oa_candidates(paper.raw_metadata)

    async def discover_with_context(self, paper_id: int) -> tuple[tuple[OACandidate, ...], bool]:
        """Return ``(candidates, closed_only)`` for the discovery response.

        ``closed_only`` is ``True`` when the stored metadata carries location
        entries but none of them offers a PDF URL — the honest "this paper is
        only reachable through closed links" signal for the UI.
        """
        candidates = await self.discover(paper_id)
        async with self._session.begin():
            paper = await self._session.get(Paper, paper_id)
        if paper is None:  # pragma: no cover - discover() already raised
            raise PaperNotFoundError(f"paper {paper_id} does not exist")
        closed_only = not candidates and has_any_location(paper.raw_metadata)
        return candidates, closed_only

    async def fetch(self, paper_id: int, url: str) -> Document:
        """Download one discovered Open Access PDF and attach it to the paper.

        Raises:
            PaperNotFoundError: the paper does not exist locally.
            OAUrlNotAllowedError: *url* is not among the paper's discovered
                candidates (arbitrary URL protection).
            UnsafeUrlError: the URL fails the SSRF safety policy.
            OADownloadError / FileTooLargeError / UnsupportedFileTypeError:
                download or payload problems.
            DuplicateDocumentError: an identical file is already attached.
        """
        candidates = await self.discover(paper_id)
        if url not in {candidate.url for candidate in candidates}:
            raise OAUrlNotAllowedError(
                "requested URL is not a discovered Open Access location of this paper"
            )
        await validate_url_safe(url, resolver=self._resolver)
        content = await self._downloader.download(url)
        filename = self._filename_from_url(url)
        return await self._document_service.upload(
            paper_id=paper_id,
            original_filename=filename,
            mime_type="application/pdf",
            content=io.BytesIO(content),
            origin=DocumentOrigin.OPEN_ACCESS,
            source_url=sanitize_source_url(url),
        )

    @staticmethod
    def _filename_from_url(url: str) -> str:
        """Derive a sanitized display filename from the PDF URL path."""
        try:
            path = urlsplit(url).path
        except ValueError:
            return _DEFAULT_FETCH_FILENAME
        name = path.rsplit("/", 1)[-1].strip()
        if not name:
            return _DEFAULT_FETCH_FILENAME
        if len(name) > _MAX_FILENAME_LENGTH:
            name = name[-_MAX_FILENAME_LENGTH:]
        return name
