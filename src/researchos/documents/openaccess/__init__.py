"""Open Access PDF acquisition for documents (Task 07.2).

This module completes the search → acquisition pipeline: it discovers
Open Access PDF locations from the stored provider metadata
(``Paper.raw_metadata``), validates every external URL against SSRF risks
and streams the PDF into the existing document ingestion pipeline
(:class:`~researchos.documents.service.DocumentService`), which enforces the
50 MiB limit, PDF signature validation, SHA-256 checksums, content-addressed
storage and deduplication.

Boundary rules:

- arbitrary client-provided URLs are never fetched: the requested URL must
  exactly match a candidate discovered from the paper's own stored metadata;
- paywalled content is never circumvented: only public ``pdf_url`` values
  published by the provider are used;
- no repository access happens outside the service layer, and no internal
  storage path is ever persisted or exposed (only the safe public source
  URL, with query/fragment stripped).
"""

from .discovery import OACandidate, discover_oa_candidates
from .exceptions import (
    OADownloadError,
    OAError,
    OAUrlNotAllowedError,
    UnsafeUrlError,
)
from .service import OpenAccessService

__all__ = [
    "OADownloadError",
    "OAError",
    "OAUrlNotAllowedError",
    "OACandidate",
    "OpenAccessService",
    "UnsafeUrlError",
    "discover_oa_candidates",
]
