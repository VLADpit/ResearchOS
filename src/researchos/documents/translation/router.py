"""HTTP routes of the EN→RU translation API (design contract §12).

Handlers stay thin: they validate HTTP input, delegate every database access
and scope check to :class:`TranslationService` and serialize ORM results into
the public schemas of ``translation.schemas``. No SQL, provider HTTP call or
business logic lives here: enqueue only snapshots the provider generation
identity (the worker performs all provider calls), and every run/extraction
lookup is scoped to ``(document_id, ...)`` inside the service so ownership
never leaks through the API.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from researchos.api.deps import (
    get_translation_enqueue_service,
    get_translation_service,
)

from .glossary import GlossaryEntryDTO
from .schemas import (
    TranslatedSegmentListResponse,
    TranslatedSegmentResponse,
    TranslateRequest,
    TranslateResponse,
    TranslationRunListResponse,
    TranslationRunResponse,
)
from .service import TranslationService

# Translation routes mounted under the /documents prefix in ``main.py``.
translation_router = APIRouter()

_TRANSLATION_RUN_NOT_FOUND_DETAIL = "Translation run not found."


@translation_router.post(
    "/{document_id}/structured-extractions/{extraction_id}/translate",
    response_model=TranslateResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def translate_structured_extraction(
    document_id: int,
    extraction_id: int,
    response: Response,
    body: TranslateRequest | None = None,
    translation_service: TranslationService = Depends(  # noqa: B008
        get_translation_enqueue_service
    ),
) -> TranslateResponse:
    """Enqueue one translation run over one structured artifact (§8.2, §12).

    Accepts an optional JSON body with the glossary snapshot (§6.1). The
    artifact must exist and belong to *document_id* (verified inside the
    service's own transaction); the route depends on ``Document.status`` not
    at all. Returns HTTP 202 with ``created=true`` for a new run and HTTP 200
    with ``created=false`` when an identical active run already exists. The
    translation itself is never executed inside this request: the persistent
    worker claims the run.
    """
    glossary = tuple(
        GlossaryEntryDTO(
            source_term=entry.source_term,
            target_term=entry.target_term,
            description=entry.description,
            case_sensitive=entry.case_sensitive,
        )
        for entry in (body.glossary if body is not None else [])
    )
    result = await translation_service.enqueue_translation(
        document_id, extraction_id, glossary=glossary
    )
    run = await translation_service.get_run_for_document(document_id, result.run_id)
    if run is None:
        # Unreachable under the RESTRICT foreign key: the run was just
        # created or reused by the same document scope. Fail loudly instead
        # of serializing a phantom run.
        raise RuntimeError(
            f"translation run {result.run_id} is not retrievable right after enqueue"
        )
    response.status_code = status.HTTP_202_ACCEPTED if result.created else status.HTTP_200_OK
    return TranslateResponse(
        run=TranslationRunResponse.model_validate(run),
        created=result.created,
    )


@translation_router.get(
    "/{document_id}/structured-extractions/{extraction_id}/translations",
    response_model=TranslationRunListResponse,
)
async def list_translations(
    document_id: int,
    extraction_id: int,
    translation_service: TranslationService = Depends(get_translation_service),  # noqa: B008
) -> TranslationRunListResponse:
    """List the translation runs of one structured artifact, newest first.

    404 when the artifact does not exist or belongs to a different document
    (the service verifies the ``(document_id, extraction_id)`` scope). Only
    compact run summaries are returned — translated segment content is never
    included in the listing.
    """
    runs = await translation_service.list_runs_for_extraction(document_id, extraction_id)
    return TranslationRunListResponse(
        items=[TranslationRunResponse.model_validate(run) for run in runs],
        total=len(runs),
    )


@translation_router.get(
    "/{document_id}/translations/{run_id}",
    response_model=TranslationRunResponse,
)
async def get_translation_run(
    document_id: int,
    run_id: int,
    translation_service: TranslationService = Depends(get_translation_service),  # noqa: B008
) -> TranslationRunResponse:
    """Return one translation run scoped to the document.

    404 when the run does not exist or belongs to a different document (the
    service verifies the run → artifact → extraction → document chain). The
    response exposes only safe fields: no processing token, lease or raw
    error text.
    """
    run = await translation_service.get_run_for_document(document_id, run_id)
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=_TRANSLATION_RUN_NOT_FOUND_DETAIL,
        )
    return TranslationRunResponse.model_validate(run)


@translation_router.get(
    "/{document_id}/translations/{run_id}/segments",
    response_model=TranslatedSegmentListResponse,
)
async def list_translation_segments(
    document_id: int,
    run_id: int,
    translation_service: TranslationService = Depends(get_translation_service),  # noqa: B008
    page: Annotated[int, Query(ge=1, description="1-based page number.")] = 1,
    per_page: Annotated[int, Query(ge=1, le=100, description="Results per page (1..100).")] = 20,
) -> TranslatedSegmentListResponse:
    """Return one page of a run's translated segments.

    404 when the run does not exist or belongs to a different document.
    Segments arrive in the deterministic total order of §4.3
    (``section_position`` then ``paragraph_index`` ascending) and carry the
    source snapshot, provenance spans, warnings and preservation flags.
    """
    page_result = await translation_service.get_segments_page_for_document(
        document_id, run_id, page=page, per_page=per_page
    )
    if page_result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=_TRANSLATION_RUN_NOT_FOUND_DETAIL,
        )
    items, total = page_result
    return TranslatedSegmentListResponse(
        items=[TranslatedSegmentResponse.model_validate(item) for item in items],
        total=total,
        page=page,
        per_page=per_page,
    )
