"""OpenAlex paper discovery provider.

Implements :class:`~researchos.providers.base.PaperProvider` against the
OpenAlex API (https://docs.openalex.org/).

All provider-specific response shapes are validated in
:mod:`researchos.providers.schemas` and converted to internal DTOs here.
The provider never calls the repository directly; persistence is owned by
the service layer.

Authentication uses ``Authorization: Bearer {OPENALEX_API_KEY}`` when a key
is configured.  The key is never logged, included in exceptions, or returned
in API responses.
"""

from __future__ import annotations

import asyncio
import email.utils
import logging
import time
from datetime import date
from typing import Any

import httpx
from pydantic import ValidationError

from researchos.core.config import get_settings
from researchos.papers.dto import InternalPaperDTO
from researchos.providers.base import PaperProvider
from researchos.providers.schemas import OpenAlexWork

logger = logging.getLogger(__name__)

BASE_URL = "https://api.openalex.org"
WORKS_ENDPOINT = f"{BASE_URL}/works"

_MAX_RETRIES = 3
_BASE_BACKOFF_SECONDS = 0.5
_MAX_RETRY_WAIT_SECONDS = 60.0


class ProviderError(Exception):
    """Base class for provider errors with an HTTP status mapping."""

    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code


class ProviderClientError(ProviderError):
    """Upstream 400 Bad Request → ResearchOS 502 Bad Gateway."""


class ProviderAuthError(ProviderError):
    """Upstream 401/403 → ResearchOS 502 Bad Gateway."""


class ProviderRateLimitError(ProviderError):
    """Upstream 429 → ResearchOS 503 Service Unavailable."""

    def __init__(
        self, message: str, status_code: int = 503, retry_after: float | None = None
    ) -> None:
        super().__init__(message, status_code)
        self.retry_after = retry_after


class ProviderServerError(ProviderError):
    """Upstream 5xx → ResearchOS 502 Bad Gateway."""


class ProviderUnavailableError(ProviderError):
    """Network/timeout errors → ResearchOS 503 Service Unavailable."""


def _map_openalex_error(status_code: int, detail: str) -> ProviderError:
    """Map an OpenAlex HTTP status code to a ResearchOS provider error.

    Permanent client errors (400, 401, 403) are not retried.  Transient
    errors (429, 5xx) are retried with bounded backoff.
    """
    if status_code == 400:
        return ProviderClientError(detail)
    if status_code in (401, 403):
        return ProviderAuthError(detail)
    if status_code == 429:
        return ProviderRateLimitError(detail)
    if 500 <= status_code < 600:
        return ProviderServerError(detail)
    return ProviderClientError(detail)


def _reconstruct_abstract(
    inverted_index: dict[str, list[int]] | None,
) -> str | None:
    """Reconstruct plain-text abstract from OpenAlex ``abstract_inverted_index``.

    OpenAlex stores abstracts as a mapping of word → list of positions.
    Words are placed at their positions and joined.
    """
    if not inverted_index:
        return None

    position_to_words: dict[int, list[str]] = {}
    for word, positions in inverted_index.items():
        for position in positions:
            position_to_words.setdefault(position, []).append(word)

    if not position_to_words:
        return None

    ordered_words: list[str] = []
    for position in sorted(position_to_words):
        ordered_words.extend(position_to_words[position])

    return " ".join(ordered_words)


def _normalize_authors(
    authorships: list[Any],
) -> list[dict[str, Any]]:
    """Normalize OpenAlex authorship records into author dicts."""
    authors: list[dict[str, Any]] = []
    for authorship in authorships:
        if isinstance(authorship, dict):
            author_info = authorship.get("author", {})
        else:
            author_info = getattr(authorship, "author", {}) or {}
        name = author_info.get("display_name") if isinstance(author_info, dict) else None
        openalex_id = author_info.get("id") if isinstance(author_info, dict) else None
        external_id = None
        if isinstance(openalex_id, str) and openalex_id.startswith("https://openalex.org/"):
            external_id = openalex_id.rsplit("/", 1)[-1]
        authors.append({"name": name, "external_id": external_id})
    return authors


def _normalize_doi(doi: str | None) -> str | None:
    """Normalize a DOI, stripping the https://doi.org/ prefix if present."""
    if not doi:
        return None
    if doi.startswith("https://doi.org/"):
        return doi[len("https://doi.org/") :]
    return doi


class OpenAlexProvider(PaperProvider):
    """OpenAlex implementation of :class:`PaperProvider`."""

    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        api_key: str | None = None,
        base_url: str = BASE_URL,
    ) -> None:
        settings = get_settings()
        self._api_key = api_key if api_key is not None else settings.openalex_api_key
        self._base_url = base_url
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(30.0),
        )

    @property
    def _headers(self) -> dict[str, str]:
        headers: dict[str, str] = {"Accept": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    async def search(
        self,
        query: str,
        page: int = 1,
        per_page: int = 10,
    ) -> tuple[list[InternalPaperDTO], int]:
        """Search OpenAlex and return normalized DTOs plus total count."""
        params: dict[str, Any] = {
            "search": query,
            "page": page,
            "per-page": per_page,
        }

        last_error: ProviderError | None = None
        for attempt in range(1, _MAX_RETRIES + 1):
            try:
                response = await self._client.get(
                    "/works",
                    params=params,
                    headers=self._headers,
                )
            except httpx.RequestError as exc:
                last_error = ProviderUnavailableError(f"OpenAlex request failed: {exc}")
                if attempt < _MAX_RETRIES:
                    await asyncio.sleep(_BASE_BACKOFF_SECONDS * 2 ** (attempt - 1))
                    continue
                raise last_error from exc

            if response.status_code == 200:
                return self._parse_response(response)

            detail = response.text or f"HTTP {response.status_code}"
            error = _map_openalex_error(response.status_code, detail)
            last_error = error

            if isinstance(error, (ProviderRateLimitError, ProviderServerError)):
                retry_after = self._parse_retry_after(response)
                if isinstance(error, ProviderRateLimitError):
                    error.retry_after = retry_after
                if attempt < _MAX_RETRIES:
                    delay = retry_after or (_BASE_BACKOFF_SECONDS * 2 ** (attempt - 1))
                    logger.warning(
                        "OpenAlex returned %s; retrying in %ss (attempt %d/%d)",
                        response.status_code,
                        delay,
                        attempt,
                        _MAX_RETRIES,
                    )
                    await asyncio.sleep(delay)
                    continue
            raise error

        if last_error is not None:
            raise last_error
        raise ProviderClientError("OpenAlex search failed without a response")

    def _parse_retry_after(self, response: httpx.Response) -> float | None:
        """Parse the Retry-After header value in seconds.

        Supports both delta-seconds (``Retry-After: 120``) and HTTP-date
        (``Retry-After: Wed, 21 Oct 2015 07:28:00 GMT``) formats.  The
        returned delay is capped at :data:`_MAX_RETRY_WAIT_SECONDS`.
        """
        raw = response.headers.get("Retry-After")
        if raw is None:
            return None

        # Try delta-seconds first.
        try:
            seconds = float(raw)
        except (TypeError, ValueError):
            seconds = None

        if seconds is not None:
            return min(max(seconds, 0.0), _MAX_RETRY_WAIT_SECONDS)

        # Try HTTP-date format.
        try:
            retry_date = email.utils.parsedate_to_datetime(raw)
        except (TypeError, ValueError):
            return None

        if retry_date is None:
            return None

        delay = retry_date.timestamp() - time.time()
        return min(max(delay, 0.0), _MAX_RETRY_WAIT_SECONDS)

    def _parse_response(self, response: httpx.Response) -> tuple[list[InternalPaperDTO], int]:
        """Validate and normalize a successful OpenAlex response."""
        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderClientError("OpenAlex returned invalid JSON") from exc

        meta = payload.get("meta", {})
        if not isinstance(meta, dict):
            meta = {}
        total_raw = meta.get("count", 0)
        try:
            total = int(total_raw)
        except (TypeError, ValueError):
            total = 0

        results = payload.get("results", [])
        if not isinstance(results, list):
            results = []

        dtos: list[InternalPaperDTO] = []
        for raw_work in results:
            try:
                work = OpenAlexWork.model_validate(raw_work)
            except ValidationError:
                logger.warning("Skipping malformed OpenAlex work record")
                continue
            if not isinstance(raw_work, dict):
                logger.warning("Skipping non-dict OpenAlex work record")
                continue
            dtos.append(self._normalize_work(work, raw_work))

        return dtos, int(total)

    def _normalize_work(
        self,
        work: OpenAlexWork,
        raw_record: dict[str, Any],
    ) -> InternalPaperDTO:
        """Convert a validated OpenAlex work into an internal DTO."""
        external_id = work.id
        if isinstance(external_id, str) and external_id.startswith("https://openalex.org/"):
            external_id = external_id.rsplit("/", 1)[-1]

        abstract = _reconstruct_abstract(work.abstract_inverted_index)
        authors = _normalize_authors(work.authorships)
        doi = _normalize_doi(work.doi)

        return InternalPaperDTO(
            source="openalex",
            external_id=external_id,
            title=work.title or "",
            doi=doi,
            publication_year=work.publication_year,
            publication_date=(
                self._parse_date(work.publication_date) if work.publication_date else None
            ),
            abstract=abstract,
            authors=authors,
            raw_metadata=dict(raw_record),
        )

    @staticmethod
    def _parse_date(value: str) -> date | None:
        try:
            return date.fromisoformat(value[:10])
        except (ValueError, TypeError):
            return None

    async def aclose(self) -> None:
        """Close the underlying HTTP client if this provider owns it."""
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> "OpenAlexProvider":
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()
