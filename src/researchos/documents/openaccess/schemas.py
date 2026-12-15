"""Public API schemas of the Open Access acquisition endpoints.

Deliberately separate from internal DTOs: the discovery response exposes
only safe, display-level candidate data (public URLs and the provider's OA
flags) and never internal storage details or raw provider metadata.
"""

from pydantic import BaseModel, Field

from .discovery import OACandidate


class OACandidateResponse(BaseModel):
    """One fetchable Open Access PDF candidate.

    ``url`` is the direct PDF location published by the provider; it is
    display-only untrusted data that the fetch endpoint revalidates against
    the paper's own stored metadata before any request.
    """

    url: str
    source_type: str
    landing_page_url: str | None = None
    is_oa: bool | None = None

    @classmethod
    def from_candidate(cls, candidate: OACandidate) -> "OACandidateResponse":
        """Build the public response from an internal discovery candidate."""
        return cls(
            url=candidate.url,
            source_type=candidate.source_type,
            landing_page_url=candidate.landing_page_url,
            is_oa=candidate.is_oa,
        )


class OpenAccessDiscoveryResponse(BaseModel):
    """Open Access PDF availability of one paper.

    ``available`` is ``true`` exactly when ``candidates`` is non-empty.
    ``closed_only`` marks papers whose stored metadata carries locations but
    none of them offers a PDF (the UI can warn that only closed links exist).
    ``reason`` is a stable machine-readable code explaining an empty result
    (``no_locations`` / ``locations_without_pdf``), never raw provider data.
    """

    available: bool
    candidates: list[OACandidateResponse] = Field(default_factory=list)
    closed_only: bool = False
    reason: str | None = None


class OpenAccessFetchRequest(BaseModel):
    """Body of the Open Access fetch request.

    ``url`` must exactly match one of the candidates discovered from the
    paper's own stored metadata; arbitrary client-provided URLs are
    rejected with HTTP 422 before any network activity.
    """

    url: str = Field(min_length=1, max_length=2048)
