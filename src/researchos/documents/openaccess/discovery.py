"""Discovery of Open Access PDF candidates from stored provider metadata.

The discovery works purely on the persisted ``Paper.raw_metadata`` JSON: it
reads the OpenAlex ``locations[]`` / ``best_oa_location`` entries and keeps
only entries carrying an ``http(s)`` ``pdf_url``. No network call happens
here and no scraping of publisher pages is performed. Provider-specific
knowledge is intentionally minimal: only the generic location shape shared
by OpenAlex OA fields is read, and malformed entries are skipped instead of
failing the whole record (the metadata is untrusted input).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

_BEST_SOURCE_TYPE = "best_oa_location"
_LOCATION_SOURCE_TYPE = "location"
_ALLOWED_SCHEMES = frozenset({"http", "https"})


@dataclass(frozen=True, slots=True)
class OACandidate:
    """One fetchable Open Access PDF location.

    Attributes:
        url: The direct ``pdf_url`` value (untrusted; revalidated by the
            safety layer before any request).
        source_type: ``best_oa_location`` or ``location`` — which metadata
            entry produced the candidate.
        landing_page_url: Optional public landing page of the location, kept
            for display only.
        is_oa: The provider's Open Access flag for the location when present.
    """

    url: str
    source_type: str
    landing_page_url: str | None
    is_oa: bool | None


def _as_http_url(value: Any) -> str | None:
    """Return *value* when it is a non-empty http(s) URL string, else ``None``."""
    if not isinstance(value, str) or not value.strip():
        return None
    candidate = value.strip()
    try:
        parts = urlsplit(candidate)
    except ValueError:
        return None
    if parts.scheme not in _ALLOWED_SCHEMES or not parts.hostname:
        return None
    return candidate


def _entry_fields(entry: Any) -> tuple[str | None, str | None, bool | None]:
    """Extract ``(pdf_url, landing_page_url, is_oa)`` from one location entry."""
    if not isinstance(entry, Mapping):
        return None, None, None
    pdf_url = _as_http_url(entry.get("pdf_url"))
    landing = entry.get("landing_page_url")
    landing_url = _as_http_url(landing) if isinstance(landing, str) else None
    is_oa_value = entry.get("is_oa")
    is_oa = is_oa_value if isinstance(is_oa_value, bool) else None
    return pdf_url, landing_url, is_oa


def discover_oa_candidates(raw_metadata: Mapping[str, Any]) -> tuple[OACandidate, ...]:
    """Return the fetchable Open Access PDF candidates of one provider record.

    Order and dedupe rules (deterministic contract):

    - the ``best_oa_location`` entry is considered first;
    - then ``locations[]`` in stored order;
    - candidates are deduplicated by exact URL (first occurrence wins);
    - entries without a usable ``pdf_url`` never produce candidates.

    Malformed metadata (missing keys, wrong types) yields an empty result
    rather than an error: stored provider records are untrusted input.
    """
    if not isinstance(raw_metadata, Mapping):
        return ()

    candidates: list[OACandidate] = []
    seen_urls: set[str] = set()

    def _append(entry: Any, source_type: str) -> None:
        pdf_url, landing_url, is_oa = _entry_fields(entry)
        if pdf_url is None or pdf_url in seen_urls:
            return
        seen_urls.add(pdf_url)
        candidates.append(
            OACandidate(
                url=pdf_url,
                source_type=source_type,
                landing_page_url=landing_url,
                is_oa=is_oa,
            )
        )

    _append(raw_metadata.get("best_oa_location"), _BEST_SOURCE_TYPE)
    locations = raw_metadata.get("locations")
    if isinstance(locations, list):
        for entry in locations:
            _append(entry, _LOCATION_SOURCE_TYPE)
    return tuple(candidates)


def has_any_location(raw_metadata: Mapping[str, Any]) -> bool:
    """Whether the stored metadata carries any ``locations[]`` entries.

    Used to distinguish "the provider published no locations at all" from
    "locations exist but none offers a PDF" (closed-links-only papers).
    """
    locations = raw_metadata.get("locations") if isinstance(raw_metadata, Mapping) else None
    return isinstance(locations, list) and bool(locations)
