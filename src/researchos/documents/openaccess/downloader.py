"""Streaming download of Open Access PDFs with bounded size and validation.

The downloader never trusts the network: every hop (initial URL and each
redirect target) is revalidated by :mod:`~researchos.documents.openaccess.safety`
before the request is issued, redirects are followed manually (no client
level auto-follow), the response body is streamed in bounded chunks with a
hard 50 MiB cap, and the finished payload must carry a ``%PDF-`` signature.
The SHA-256 checksum and physical storage integrity are then enforced by the
existing ingestion pipeline (:class:`DocumentService.upload` and the storage
adapter), so this module never persists anything itself.

Error semantics are deliberately distinct:

- :class:`~researchos.documents.openaccess.exceptions.UnsafeUrlError`:
  policy violation (scheme, IP, redirect target);
- :class:`~researchos.documents.openaccess.exceptions.OADownloadError`:
  network failure, unexpected HTTP status or redirect-chain overflow;
- ``FileTooLargeError`` / ``UnsupportedFileTypeError`` from the documents
  service: payload exceeds the size limit or is not a PDF.
"""

from collections.abc import Callable

import httpx

from researchos.documents.service import FileTooLargeError, UnsupportedFileTypeError

from .exceptions import OADownloadError
from .safety import HostResolver, resolve_redirect, validate_url_safe

# Mirrors the document ingestion limit (DocumentService._MAX_FILE_SIZE_BYTES).
MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024
_CHUNK_SIZE = 64 * 1024
_MAX_REDIRECTS = 5
_REQUEST_TIMEOUT_SECONDS = 30.0
_SIGNATURE_SCAN_BYTES = 1024
_PDF_SIGNATURE = b"%PDF-"
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_USER_AGENT = "ResearchOS/0.1 (open-access-pdf-acquisition)"


class PdfDownloader:
    """Streams one external PDF into memory with strict bounds.

    The HTTP client is injectable for tests; by default one client is
    created per download and closed afterwards. Redirects are **not**
    followed by the client — each hop is validated and requested manually.
    """

    def __init__(
        self,
        *,
        resolver: HostResolver | None = None,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        self._resolver = resolver
        self._client_factory = client_factory

    async def download(self, url: str) -> bytes:
        """Download and validate the PDF at *url*; return its full bytes.

        Raises:
            UnsafeUrlError: a URL or redirect target fails the safety policy.
            OADownloadError: network failure, unexpected status or too many
                redirects. The URL is never embedded in the message beyond
                the bare status information (query strings may carry tokens).
            FileTooLargeError: the payload exceeds 50 MiB (enforced while
                streaming, never after).
            UnsupportedFileTypeError: no ``%PDF-`` signature in the first
                1024 bytes.
        """
        client = self._make_client()
        owns_client = self._client_factory is None
        try:
            return await self._download_with_client(client, url)
        finally:
            if owns_client:
                await client.aclose()

    async def _download_with_client(self, client: httpx.AsyncClient, url: str) -> bytes:
        current = url
        for _hop in range(_MAX_REDIRECTS + 1):
            await validate_url_safe(current, resolver=self._resolver)
            try:
                response = await client.get(current)
            except httpx.RequestError as exc:
                # The exception text may embed the URL; never propagate it.
                raise OADownloadError("Open Access PDF download failed (network error)") from exc

            if response.status_code in _REDIRECT_STATUSES:
                location = response.headers.get("Location")
                if not location:
                    raise OADownloadError(
                        "Open Access PDF download hit a redirect without a target"
                    )
                current = resolve_redirect(current, location)
                continue

            if response.status_code != 200:
                raise OADownloadError(
                    f"Open Access PDF source returned HTTP {response.status_code}"
                )
            return await self._read_body(response)

        raise OADownloadError("Open Access PDF download exceeded the redirect limit")

    async def _read_body(self, response: httpx.Response) -> bytes:
        declared = response.headers.get("Content-Length")
        if declared is not None:
            try:
                declared_size = int(declared)
            except ValueError:
                declared_size = -1
            if declared_size > MAX_DOWNLOAD_BYTES:
                raise FileTooLargeError(f"remote PDF exceeds the {MAX_DOWNLOAD_BYTES} byte limit")

        chunks: list[bytes] = []
        total = 0
        async for chunk in response.aiter_bytes(_CHUNK_SIZE):
            total += len(chunk)
            if total > MAX_DOWNLOAD_BYTES:
                raise FileTooLargeError(f"remote PDF exceeds the {MAX_DOWNLOAD_BYTES} byte limit")
            chunks.append(chunk)

        content = b"".join(chunks)
        if not content:
            raise OADownloadError("Open Access PDF source returned an empty body")
        if _PDF_SIGNATURE not in content[:_SIGNATURE_SCAN_BYTES]:
            raise UnsupportedFileTypeError("downloaded content does not contain a PDF signature")
        return content

    def _make_client(self) -> httpx.AsyncClient:
        if self._client_factory is not None:
            return self._client_factory()
        return httpx.AsyncClient(
            timeout=httpx.Timeout(_REQUEST_TIMEOUT_SECONDS),
            follow_redirects=False,
            headers={"User-Agent": _USER_AGENT, "Accept": "application/pdf,*/*"},
        )
