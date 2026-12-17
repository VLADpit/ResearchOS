"""HTTP routes of the Visual Assets API (Task 07.4-V6, design §9/§17).

Handlers stay thin: they validate HTTP input, delegate every database access
and scope check to the services and serialize ORM results into the public
schemas of ``visuals.schemas``. Enqueue only creates/reuses a ``pending``
run — the extraction itself is never executed inside the request; the
persistent :class:`~researchos.documents.visuals.worker.
VisualExtractionWorker` claims and processes it. Every run/asset lookup is
scoped to ``(document_id, ...)`` inside the query service so ownership never
leaks through the API; responses never expose worker tokens, leases, raw
error text, engine internals or storage keys.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from researchos.api.deps import (
    get_region_extraction_service,
    get_visual_extraction_service,
    get_visual_query_service,
)

from .query_service import VisualQueryService
from .region_service import RegionExtractionService
from .schemas import (
    VisualAssetListResponse,
    VisualAssetResponse,
    VisualEnqueueResponse,
    VisualRunListResponse,
    VisualRunResponse,
)
from .service import VisualExtractionService

# Visual routes mounted under the /documents prefix in ``main.py``.
visual_router = APIRouter()

_RUN_NOT_FOUND_DETAIL = "Visual extraction run not found."
_ASSET_NOT_FOUND_DETAIL = "Visual asset not found."
_ASSET_CONTENT_MISSING_DETAIL = "Stored visual asset content is missing."


async def _enqueue_response(
    document_id: int,
    result_run_id: int,
    created: bool,
    response: Response,
    query_service: VisualQueryService,
) -> VisualEnqueueResponse:
    """Shared envelope builder: 202 for a new run, 200 for a reused one."""
    run = await query_service.get_run_for_document(document_id, result_run_id)
    if run is None:
        # Unreachable under the RESTRICT foreign key: the run was just
        # created or reused by the same document scope. Fail loudly instead
        # of serializing a phantom run.
        raise RuntimeError(f"visual run {result_run_id} is not retrievable right after enqueue")
    response.status_code = status.HTTP_202_ACCEPTED if created else status.HTTP_200_OK
    return VisualEnqueueResponse(
        run=VisualRunResponse.model_validate(run),
        created=created,
    )


@visual_router.post(
    "/{document_id}/extractions/{extraction_id}/visual-runs/embedded-raster",
    response_model=VisualEnqueueResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_embedded_raster_run(
    document_id: int,
    extraction_id: int,
    response: Response,
    extraction_service: VisualExtractionService = Depends(  # noqa: B008
        get_visual_extraction_service
    ),
    query_service: VisualQueryService = Depends(get_visual_query_service),  # noqa: B008
) -> VisualEnqueueResponse:
    """Enqueue one V2 embedded-raster extraction run over one extraction result.

    The extraction result must exist and belong to *document_id* (verified
    inside the service's own transaction). Returns HTTP 202 with
    ``created=true`` for a new run and HTTP 200 with ``created=false`` when
    an identical active run already exists (the §4.1 dedupe contract). The
    extraction itself is never executed inside this request.
    """
    result = await extraction_service.enqueue_extraction(document_id, extraction_id)
    return await _enqueue_response(
        document_id, result.run_id, result.created, response, query_service
    )


@visual_router.post(
    "/{document_id}/extractions/{extraction_id}/visual-runs/rendered-region",
    response_model=VisualEnqueueResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_rendered_region_run(
    document_id: int,
    extraction_id: int,
    response: Response,
    region_service: RegionExtractionService = Depends(  # noqa: B008
        get_region_extraction_service
    ),
    query_service: VisualQueryService = Depends(get_visual_query_service),  # noqa: B008
) -> VisualEnqueueResponse:
    """Enqueue one V3 geometric region detection + rendering run.

    A separate run kind from the V2 embedded-raster extraction: the two
    methods may legitimately produce different results for the same PDF and
    never share a dedupe key. Same 202/200 and scope semantics.
    """
    result = await region_service.enqueue_region_extraction(document_id, extraction_id)
    return await _enqueue_response(
        document_id, result.run_id, result.created, response, query_service
    )


@visual_router.get(
    "/{document_id}/visual-runs",
    response_model=VisualRunListResponse,
)
async def list_visual_runs(
    document_id: int,
    query_service: VisualQueryService = Depends(get_visual_query_service),  # noqa: B008
) -> VisualRunListResponse:
    """List the visual extraction runs of one document, newest first.

    404 when the document does not exist. Runs of both extraction kinds are
    listed together; ``extractor_name``/``extractor_version`` keep them
    distinguishable.
    """
    runs = await query_service.list_runs_for_document(document_id)
    return VisualRunListResponse(
        items=[VisualRunResponse.model_validate(run) for run in runs],
        total=len(runs),
    )


@visual_router.get(
    "/{document_id}/visual-runs/{run_id}",
    response_model=VisualRunResponse,
)
async def get_visual_run(
    document_id: int,
    run_id: int,
    query_service: VisualQueryService = Depends(get_visual_query_service),  # noqa: B008
) -> VisualRunResponse:
    """Return one visual run scoped to the document.

    404 when the run does not exist or belongs to a different document. The
    response exposes only safe fields: no processing token, lease or raw
    error text.
    """
    run = await query_service.get_run_for_document(document_id, run_id)
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=_RUN_NOT_FOUND_DETAIL,
        )
    return VisualRunResponse.model_validate(run)


@visual_router.get(
    "/{document_id}/visual-runs/{run_id}/assets",
    response_model=VisualAssetListResponse,
)
async def list_visual_assets(
    document_id: int,
    run_id: int,
    query_service: VisualQueryService = Depends(get_visual_query_service),  # noqa: B008
    page: Annotated[int, Query(ge=1, description="1-based page number.")] = 1,
    per_page: Annotated[int, Query(ge=1, le=100, description="Results per page (1..100).")] = 20,
) -> VisualAssetListResponse:
    """Return one page of a run's assets in the deterministic reading order.

    404 when the run does not exist or belongs to a different document.
    """
    page_result = await query_service.get_assets_page_for_run(document_id, run_id, page, per_page)
    if page_result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=_RUN_NOT_FOUND_DETAIL,
        )
    items, total = page_result
    return VisualAssetListResponse(
        items=[VisualAssetResponse.model_validate(item) for item in items],
        total=total,
        page=page,
        per_page=per_page,
    )


@visual_router.get(
    "/{document_id}/visual-assets/{asset_id}",
    response_model=VisualAssetResponse,
)
async def get_visual_asset(
    document_id: int,
    asset_id: int,
    query_service: VisualQueryService = Depends(get_visual_query_service),  # noqa: B008
) -> VisualAssetResponse:
    """Return one asset's full metadata scoped through its run to the document.

    404 when the asset does not exist or its run belongs to a different
    document. Includes the bbox coordinate fields under the public contract;
    no storage key is exposed.
    """
    asset = await query_service.get_asset_for_document(document_id, asset_id)
    if asset is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=_ASSET_NOT_FOUND_DETAIL,
        )
    return VisualAssetResponse.model_validate(asset)


@visual_router.get(
    "/{document_id}/visual-assets/{asset_id}/content",
)
async def get_visual_asset_content(
    document_id: int,
    asset_id: int,
    query_service: VisualQueryService = Depends(get_visual_query_service),  # noqa: B008
) -> Response:
    """Serve the asset's stored bytes with its persisted Content-Type.

    404 when the asset (or its run) is not in this document's scope, and 404
    with a stable message when the physical object is missing — mapped to a
    stable error, never a stack trace or a storage path. Other storage
    failures surface as the centralized 503 response.
    """
    asset = await query_service.get_asset_for_document(document_id, asset_id)
    if asset is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=_ASSET_NOT_FOUND_DETAIL,
        )
    content = await query_service.read_asset_content(asset)
    if content is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=_ASSET_CONTENT_MISSING_DETAIL,
        )
    return Response(content=content, media_type=asset.mime_type)
