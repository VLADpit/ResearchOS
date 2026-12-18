"""HTTP routes of the user workspace API (Task 07.3-T1, T2).

Handlers stay thin: they validate input via schemas, delegate to the
workspace services and serialize results into public schemas. No SQL or
business logic lives here.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status

from researchos.api.deps import (
    get_reading_position_service,
    get_workspace_service,
)
from researchos.workspace.dto import ReadingPositionDTO
from researchos.workspace.exceptions import (
    DocumentNotFoundError,
    InvalidReadingPositionError,
    PaperNotFoundError,
    StructuredExtractionNotFoundError,
)
from researchos.workspace.schemas import (
    PaperLibraryStateBatchResponse,
    PaperLibraryStateResponse,
    PaperLibraryStateUpdate,
    ReadingPositionResponse,
    ReadingPositionUpdate,
    ReadStatus,
)
from researchos.workspace.service import (
    PaperLibraryStateService,
    ReadingPositionService,
)

router = APIRouter()

_PAPER_NOT_FOUND_DETAIL = "Paper not found."
_DOCUMENT_NOT_FOUND_DETAIL = "Document not found."
_STRUCTURED_EXTRACTION_NOT_FOUND_DETAIL = "Structured extraction not found for this document."
_INVALID_READING_POSITION_DETAIL = (
    "Invalid reading position for the referenced structured extraction."
)


def _to_response(dto: ReadingPositionDTO) -> ReadingPositionResponse:
    """Convert a position DTO into its public response schema."""
    return ReadingPositionResponse(
        paper_id=dto.paper_id,
        document_id=dto.document_id,
        structured_extraction_id=dto.structured_extraction_id,
        section_id=dto.section_id,
        paragraph_index=dto.paragraph_index,
        updated_at=dto.updated_at,
    )


@router.get(
    "/library-states",
    response_model=PaperLibraryStateBatchResponse,
)
async def get_library_states_batch(
    paper_ids: Annotated[
        list[int],
        Query(
            min_length=1,
            max_length=100,
            description=(
                "Repeated query parameter with 1..100 paper IDs "
                "(e.g. ?paper_ids=1&paper_ids=2). Unknown IDs are omitted."
            ),
        ),
    ],
    service: PaperLibraryStateService = Depends(get_workspace_service),  # noqa: B008
) -> PaperLibraryStateBatchResponse:
    """Return the library state of many papers in one request (no N+1).

    Papers without a persisted state row are returned with the defaults
    (not favorite, ``unread``); IDs of papers that do not exist are omitted.
    An empty list or a non-integer ID yields HTTP 422.
    """
    states = await service.get_library_states(paper_ids)
    return PaperLibraryStateBatchResponse(
        items=[
            PaperLibraryStateResponse(
                paper_id=state.paper_id,
                is_favorite=state.is_favorite,
                read_status=ReadStatus(state.read_status),
            )
            for state in states
        ]
    )


@router.get(
    "/{paper_id}/library-state",
    response_model=PaperLibraryStateResponse,
)
async def get_library_state(
    paper_id: int,
    service: PaperLibraryStateService = Depends(get_workspace_service),  # noqa: B008
) -> PaperLibraryStateResponse:
    """Return the library state of one paper.

    For an existing paper without a persisted state row the defaults are
    returned (not favorite, ``unread``); no row is created. Unknown paper
    yields HTTP 404.
    """
    try:
        state = await service.get_library_state(paper_id)
    except PaperNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=_PAPER_NOT_FOUND_DETAIL,
        ) from exc
    return PaperLibraryStateResponse(
        paper_id=state.paper_id,
        is_favorite=state.is_favorite,
        read_status=ReadStatus(state.read_status),
    )


@router.patch(
    "/{paper_id}/library-state",
    response_model=PaperLibraryStateResponse,
)
async def patch_library_state(
    paper_id: int,
    patch: PaperLibraryStateUpdate,
    service: PaperLibraryStateService = Depends(get_workspace_service),  # noqa: B008
) -> PaperLibraryStateResponse:
    """Partially update the library state of one paper.

    Only provided fields are changed; the row is created on first change.
    Unknown paper yields HTTP 404; an empty body is rejected by validation
    (HTTP 422).
    """
    try:
        state = await service.update_library_state(
            paper_id,
            is_favorite=patch.is_favorite,
            read_status=patch.read_status,
        )
    except PaperNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=_PAPER_NOT_FOUND_DETAIL,
        ) from exc
    return PaperLibraryStateResponse(
        paper_id=state.paper_id,
        is_favorite=state.is_favorite,
        read_status=ReadStatus(state.read_status),
    )


@router.get(
    "/{paper_id}/reading-position",
    response_model=ReadingPositionResponse | None,
)
async def get_reading_position(
    paper_id: int,
    service: ReadingPositionService = Depends(get_reading_position_service),  # noqa: B008
) -> ReadingPositionResponse | None:
    """Return the saved reading position of one paper, or ``null``.

    ``null`` (HTTP 200) means the user has not started reading or the
    position was never saved; no row is created. Unknown paper yields
    HTTP 404. A position stored against an older structuring artifact is
    returned unchanged — restoring it into a newer version is the reader's
    decision, never the API's.
    """
    try:
        position = await service.get_position(paper_id)
    except PaperNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=_PAPER_NOT_FOUND_DETAIL,
        ) from exc
    if position is None:
        return None
    return _to_response(position)


@router.put(
    "/{paper_id}/reading-position",
    response_model=ReadingPositionResponse,
)
async def put_reading_position(
    paper_id: int,
    payload: ReadingPositionUpdate,
    service: ReadingPositionService = Depends(get_reading_position_service),  # noqa: B008
) -> ReadingPositionResponse:
    """Save or fully replace the reading position of one paper.

    The service validates the whole ownership chain (paper -> document ->
    structuring artifact -> section -> paragraph) inside one transaction.
    Unknown paper/document yields HTTP 404; a foreign document, a foreign or
    unknown structuring artifact, an unknown section or an out-of-range
    paragraph index yields HTTP 422. A repeated PUT with the same values is
    safe. Negative paragraph indexes are rejected by request validation
    (HTTP 422).
    """
    try:
        position = await service.save_position(
            paper_id,
            document_id=payload.document_id,
            structured_extraction_id=payload.structured_extraction_id,
            section_id=payload.section_id,
            paragraph_index=payload.paragraph_index,
        )
    except PaperNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=_PAPER_NOT_FOUND_DETAIL,
        ) from exc
    except DocumentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=_DOCUMENT_NOT_FOUND_DETAIL,
        ) from exc
    except StructuredExtractionNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=_STRUCTURED_EXTRACTION_NOT_FOUND_DETAIL,
        ) from exc
    except InvalidReadingPositionError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=_INVALID_READING_POSITION_DETAIL,
        ) from exc
    return _to_response(position)


@router.delete(
    "/{paper_id}/reading-position",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_reading_position(
    paper_id: int,
    service: ReadingPositionService = Depends(get_reading_position_service),  # noqa: B008
) -> None:
    """Delete the saved reading position of one paper.

    Repeated DELETE is safe: deleting a missing position is a no-op that
    returns the same HTTP 204. Unknown paper yields HTTP 404.
    """
    try:
        await service.delete_position(paper_id)
    except PaperNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=_PAPER_NOT_FOUND_DETAIL,
        ) from exc
    return None
