"""HTTP routes for the Paper Discovery API.

Handlers stay thin: they validate HTTP input via schemas, delegate to
:class:`PaperService` and serialize ORM results into public schemas.
No provider calls, database queries or business logic live here.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status

from researchos.api.deps import get_paper_service
from researchos.papers.dto import PaperSearchResult
from researchos.papers.schemas import (
    PaperResponse,
    PaperSearchRequest,
    PaperSearchResponse,
)
from researchos.papers.service import PaperService

router = APIRouter()


def _to_search_response(result: PaperSearchResult) -> PaperSearchResponse:
    """Convert an internal search result into the public envelope."""
    return PaperSearchResponse(
        items=[PaperResponse.model_validate(paper) for paper in result.papers],
        total=result.total,
        page=result.page,
        per_page=result.per_page,
    )


@router.post("/search", response_model=PaperSearchResponse)
async def search_papers(
    payload: PaperSearchRequest,
    service: PaperService = Depends(get_paper_service),  # noqa: B008
) -> PaperSearchResponse:
    """Search external providers and persist the results."""
    result = await service.search_papers(
        query=payload.query,
        page=payload.page,
        per_page=payload.per_page,
    )
    return _to_search_response(result)


@router.get("", response_model=PaperSearchResponse)
async def list_papers(
    service: PaperService = Depends(get_paper_service),  # noqa: B008
    page: Annotated[int, Query(ge=1, description="1-based page number.")] = 1,
    per_page: Annotated[int, Query(ge=1, le=100, description="Results per page (1..100).")] = 20,
) -> PaperSearchResponse:
    """List the locally persisted paper library."""
    result = await service.list_papers(page=page, per_page=per_page)
    return _to_search_response(result)


@router.get("/{paper_id}", response_model=PaperResponse)
async def get_paper(
    paper_id: int,
    service: PaperService = Depends(get_paper_service),  # noqa: B008
) -> PaperResponse:
    """Return one locally stored paper or 404."""
    paper = await service.get_paper(paper_id)
    if paper is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Paper not found.",
        )
    return PaperResponse.model_validate(paper)
