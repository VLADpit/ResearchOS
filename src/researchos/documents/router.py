"""HTTP routes for the document ingestion and retrieval API.

Handlers stay thin: they validate HTTP input, delegate to
:class:`DocumentService` / :class:`PaperService` and serialize ORM results
into public schemas. No SQL, storage access or business logic lives here.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status

from researchos.api.deps import (
    get_document_service,
    get_paper_service,
    get_structuring_service,
)
from researchos.documents.schemas import (
    DocumentListResponse,
    DocumentResponse,
    ExtractionHistoryItemResponse,
    ExtractionHistoryResponse,
    ExtractionResultResponse,
    LatestExtractionResponse,
    LatestStructuredExtractionResponse,
    StructuredExtractionListResponse,
    StructuredExtractionResponse,
    StructuredExtractionSummaryResponse,
    StructureExtractionResponse,
)
from researchos.documents.service import (
    DocumentNotFoundError,
    DocumentNotReprocessableError,
    DocumentService,
)
from researchos.documents.structuring.service import StructuringService
from researchos.papers.service import PaperService

# Routes nested under the /papers prefix.
papers_documents_router = APIRouter()
# Standalone document routes mounted under /documents.
documents_router = APIRouter()

_REPROCESS_CONFLICT_DETAIL = (
    "Document cannot be reprocessed: only failed documents can be requeued."
)


async def _ensure_paper(paper_service: PaperService, paper_id: int) -> None:
    """Return 404 unless the referenced paper exists locally."""
    paper = await paper_service.get_paper(paper_id)
    if paper is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Paper not found.",
        )


async def _ensure_document(document_service: DocumentService, document_id: int) -> None:
    """Return 404 unless the referenced document exists locally."""
    document = await document_service.get_document(document_id)
    if document is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found.",
        )


@papers_documents_router.post(
    "/{paper_id}/documents",
    status_code=status.HTTP_201_CREATED,
    response_model=DocumentResponse,
)
async def upload_document(
    paper_id: int,
    file: UploadFile = File(...),  # noqa: B008
    document_service: DocumentService = Depends(get_document_service),  # noqa: B008
) -> DocumentResponse:
    """Upload a PDF document for an existing paper.

    Accepts ``multipart/form-data`` with a single ``file`` field. The
    client-provided content type is informational only; the file content is
    signature-validated by the service.

    404 when the paper does not exist: the service verifies paper existence
    inside its own first database transaction (a separate read here would
    autobegin a transaction on the shared request session and break the
    service's explicit transaction boundaries).
    """
    document = await document_service.upload(
        paper_id=paper_id,
        original_filename=file.filename or "",
        mime_type=file.content_type,
        content=file.file,
    )
    return DocumentResponse.model_validate(document)


@papers_documents_router.get("/{paper_id}/documents", response_model=DocumentListResponse)
async def list_documents(
    paper_id: int,
    document_service: DocumentService = Depends(get_document_service),  # noqa: B008
    paper_service: PaperService = Depends(get_paper_service),  # noqa: B008
    page: Annotated[int, Query(ge=1, description="1-based page number.")] = 1,
    per_page: Annotated[int, Query(ge=1, le=100, description="Results per page (1..100).")] = 20,
) -> DocumentListResponse:
    """List documents attached to one paper."""
    await _ensure_paper(paper_service, paper_id)
    items, total = await document_service.list_documents(paper_id, page=page, per_page=per_page)
    return DocumentListResponse(
        items=[DocumentResponse.model_validate(item) for item in items],
        total=total,
        page=page,
        per_page=per_page,
    )


@documents_router.post(
    "/{document_id}/reprocess",
    response_model=DocumentResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def reprocess_document(
    document_id: int,
    document_service: DocumentService = Depends(get_document_service),  # noqa: B008
) -> DocumentResponse:
    """Requeue a failed document for user-initiated reprocessing.

    One atomic ``failed`` -> ``pending`` transition guarded by the document
    status and the absence of an ownership token: 404 when the document does
    not exist, 409 when it is not an unowned failed document (already queued,
    in flight or completed). Previous extraction/structuring artifacts are
    never destroyed; the worker appends new ones on the next attempt.
    """
    try:
        document = await document_service.reprocess(document_id)
    except DocumentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Document not found."
        ) from exc
    except DocumentNotReprocessableError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=_REPROCESS_CONFLICT_DETAIL
        ) from exc
    return DocumentResponse.model_validate(document)


@documents_router.get("/{document_id}", response_model=DocumentResponse)
async def get_document(
    document_id: int,
    document_service: DocumentService = Depends(get_document_service),  # noqa: B008
) -> DocumentResponse:
    """Return one document by ID or 404."""
    document = await document_service.get_document(document_id)
    if document is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found.",
        )
    return DocumentResponse.model_validate(document)


@documents_router.get("/{document_id}/extraction", response_model=LatestExtractionResponse)
async def get_latest_extraction(
    document_id: int,
    document_service: DocumentService = Depends(get_document_service),  # noqa: B008
) -> LatestExtractionResponse:
    """Return the latest successful extraction result for a document.

    404 when the document does not exist. When the document exists but no
    successful extraction has ever been stored (still ``pending`` or
    ``processing``, or every attempt so far failed), the response is
    ``{"available": false, "extraction": null}`` with HTTP 200. A ``failed``
    *latest* status never hides earlier successful results: the newest
    successful run is returned regardless of the current document status.
    """
    await _ensure_document(document_service, document_id)
    result = await document_service.get_latest_extraction(document_id)
    if result is None:
        return LatestExtractionResponse(available=False, extraction=None)
    return LatestExtractionResponse(
        available=True,
        extraction=ExtractionResultResponse.model_validate(result),
    )


@documents_router.get("/{document_id}/extractions", response_model=ExtractionHistoryResponse)
async def list_extractions(
    document_id: int,
    document_service: DocumentService = Depends(get_document_service),  # noqa: B008
) -> ExtractionHistoryResponse:
    """List all successful extraction runs of a document, newest first.

    404 when the document does not exist. The compact history schema omits
    page-level content; each item's ``id`` identifies a specific run for
    full retrieval. Runs produced before later failed attempts remain listed.
    """
    await _ensure_document(document_service, document_id)
    results = await document_service.list_extractions(document_id)
    return ExtractionHistoryResponse(
        items=[ExtractionHistoryItemResponse.model_validate(item) for item in results],
        total=len(results),
    )


@documents_router.get(
    "/{document_id}/extractions/{extraction_id}",
    response_model=ExtractionResultResponse,
)
async def get_extraction(
    document_id: int,
    extraction_id: int,
    document_service: DocumentService = Depends(get_document_service),  # noqa: B008
) -> ExtractionResultResponse:
    """Return one specific historical extraction result.

    404 when the document does not exist, when the extraction does not
    exist, or when it belongs to a different document (the lookup is scoped
    to ``(document_id, extraction_id)``).
    """
    await _ensure_document(document_service, document_id)
    result = await document_service.get_extraction(document_id, extraction_id)
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Extraction result not found.",
        )
    return ExtractionResultResponse.model_validate(result)


@documents_router.post(
    "/{document_id}/extractions/{extraction_id}/structure",
    response_model=StructureExtractionResponse,
)
async def structure_extraction(
    document_id: int,
    extraction_id: int,
    structuring_service: StructuringService = Depends(get_structuring_service),  # noqa: B008
) -> StructureExtractionResponse:
    """Run structural segmentation over one extraction result and store it.

    404 when the document does not exist, when the extraction does not
    exist, or when it belongs to a different document: the service verifies
    the ``(document_id, extraction_id)`` scope inside its own first database
    transaction (a separate read here would autobegin a transaction and
    break the service's explicit transaction boundaries). The run itself is
    idempotent: repeating it for the same structurer version and input hash
    returns the existing artifact with ``inserted`` set to ``false``.
    """
    record, inserted = await structuring_service.structure_extraction(
        extraction_id, document_id=document_id
    )
    return StructureExtractionResponse(
        extraction=StructuredExtractionResponse.model_validate(record),
        inserted=inserted,
    )


@documents_router.get(
    "/{document_id}/structured-extractions",
    response_model=StructuredExtractionListResponse,
)
async def list_structured_extractions(
    document_id: int,
    document_service: DocumentService = Depends(get_document_service),  # noqa: B008
    structuring_service: StructuringService = Depends(get_structuring_service),  # noqa: B008
    page: Annotated[int, Query(ge=1, description="1-based page number.")] = 1,
    per_page: Annotated[int, Query(ge=1, le=100, description="Results per page (1..100).")] = 20,
) -> StructuredExtractionListResponse:
    """List stored structuring artifacts of a document, newest first.

    404 when the document does not exist. The compact summary schema omits
    the full ``structured_data`` payload; each item's ``id`` identifies a
    specific artifact for full retrieval.
    """
    await _ensure_document(document_service, document_id)
    items, total = await structuring_service.list_for_document(
        document_id, page=page, per_page=per_page
    )
    return StructuredExtractionListResponse(
        items=[StructuredExtractionSummaryResponse.model_validate(item) for item in items],
        total=total,
        page=page,
        per_page=per_page,
    )


# The literal /latest route must be declared before the /{id} route so
# "latest" is never parsed as a structured-extraction id.
@documents_router.get(
    "/{document_id}/structured-extractions/latest",
    response_model=LatestStructuredExtractionResponse,
)
async def get_latest_structured_extraction(
    document_id: int,
    document_service: DocumentService = Depends(get_document_service),  # noqa: B008
    structuring_service: StructuringService = Depends(get_structuring_service),  # noqa: B008
) -> LatestStructuredExtractionResponse:
    """Return the newest structuring artifact of a document.

    404 when the document does not exist. When no artifact has ever been
    stored for the document, the response is
    ``{"available": false, "extraction": null}`` with HTTP 200.
    """
    await _ensure_document(document_service, document_id)
    record = await structuring_service.get_latest_for_document(document_id)
    if record is None:
        return LatestStructuredExtractionResponse(available=False, extraction=None)
    return LatestStructuredExtractionResponse(
        available=True,
        extraction=StructuredExtractionResponse.model_validate(record),
    )


@documents_router.get(
    "/{document_id}/structured-extractions/{structured_extraction_id}",
    response_model=StructuredExtractionResponse,
)
async def get_structured_extraction(
    document_id: int,
    structured_extraction_id: int,
    document_service: DocumentService = Depends(get_document_service),  # noqa: B008
    structuring_service: StructuringService = Depends(get_structuring_service),  # noqa: B008
) -> StructuredExtractionResponse:
    """Return one specific structuring artifact with its full payload.

    404 when the document does not exist, when the artifact does not exist,
    or when it belongs to a different document (the lookup is scoped through
    the artifact's source extraction).
    """
    await _ensure_document(document_service, document_id)
    record = await structuring_service.get_for_document(document_id, structured_extraction_id)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Structured extraction not found.",
        )
    return StructuredExtractionResponse.model_validate(record)
