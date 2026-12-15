"""HTTP routes of the Open Access PDF acquisition API (Task 07.2).

Handlers stay thin: they validate HTTP input, delegate discovery and the
safe download to :class:`~researchos.documents.openaccess.service.
OpenAccessService` and serialize results into the public schemas. Domain
exceptions are mapped centrally in ``researchos.api.errors``.
"""

from fastapi import APIRouter, Depends, status

from researchos.api.deps import get_openaccess_service
from researchos.documents.schemas import DocumentResponse

from .schemas import OACandidateResponse, OpenAccessDiscoveryResponse, OpenAccessFetchRequest
from .service import OpenAccessService

# Routes mounted under the /papers prefix in ``main.py``.
openaccess_router = APIRouter()


@openaccess_router.get("/{paper_id}/open-access", response_model=OpenAccessDiscoveryResponse)
async def discover_open_access(
    paper_id: int,
    openaccess_service: OpenAccessService = Depends(get_openaccess_service),  # noqa: B008
) -> OpenAccessDiscoveryResponse:
    """Return the Open Access PDF locations published for one paper.

    404 when the paper does not exist. The response never triggers a
    download: discovery only reads the paper's stored provider metadata.
    ``closed_only`` distinguishes "locations exist but none offers a PDF"
    from "no location metadata at all".
    """
    candidates, closed_only = await openaccess_service.discover_with_context(paper_id)
    if candidates:
        reason = None
    elif closed_only:
        reason = "locations_without_pdf"
    else:
        reason = "no_locations"
    return OpenAccessDiscoveryResponse(
        available=bool(candidates),
        candidates=[OACandidateResponse.from_candidate(c) for c in candidates],
        closed_only=closed_only,
        reason=reason,
    )


@openaccess_router.post(
    "/{paper_id}/documents/open-access",
    response_model=DocumentResponse,
    status_code=status.HTTP_201_CREATED,
)
async def fetch_open_access_document(
    paper_id: int,
    body: OpenAccessFetchRequest,
    openaccess_service: OpenAccessService = Depends(get_openaccess_service),  # noqa: B008
) -> DocumentResponse:
    """Download one discovered Open Access PDF and attach it to the paper.

    The URL must exactly match a candidate from the paper's own stored
    metadata (422 otherwise); it is then revalidated against the SSRF safety
    policy, streamed with the 50 MiB cap and ingested through the regular
    document pipeline (signature, checksum, dedupe). 404 when the paper does
    not exist, 409 when an identical file is already attached, 502 when the
    remote source fails.
    """
    document = await openaccess_service.fetch(paper_id, body.url)
    return DocumentResponse.model_validate(document)
