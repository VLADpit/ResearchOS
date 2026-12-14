"""HTTP routes for the document ingestion and retrieval API.

Handlers stay thin: they validate HTTP input, delegate to
:class:`DocumentService` / :class:`PaperService` and serialize ORM results
into public schemas. No SQL, storage access or business logic lives here.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status

from researchos.api.deps import get_document_service, get_paper_service
from researchos.documents.schemas import (
    DocumentListResponse,
    DocumentResponse,
    ExtractionHistoryItemResponse,
    ExtractionHistoryResponse,
    ExtractionResultResponse,
    LatestExtractionResponse,
)
from researchos.documents.service import DocumentService
from researchos.papers.service import PaperService

# Routes nested under the /papers prefix.
papers_documents_router = APIRouter()
# Standalone document routes mounted under /documents.
documents_router = APIRouter()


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
    paper_service: PaperService = Depends(get_paper_service),  # noqa: B008
) -> DocumentResponse:
    """Upload a PDF document for an existing paper.

    Accepts ``multipart/form-data`` with a single ``file`` field. The
    client-provided content type is informational only; the file content is
    signature-validated by the service.
    """
    await _ensure_paper(paper_service, paper_id)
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
