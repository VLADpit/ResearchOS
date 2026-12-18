"""Application service layer of the user workspace (Task 07.3-T1, T2).

The service owns write transaction boundaries and validates input; it is
independent of FastAPI. Repository methods never commit, so every write here
runs inside an explicit ``session.begin()`` block.
"""

from collections.abc import Sequence
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from researchos.documents.models import StructuredExtraction
from researchos.documents.repository import (
    DocumentRepository,
    ExtractionResultRepository,
)
from researchos.documents.structuring.repository import StructuredExtractionRepository
from researchos.papers.repository import PaperRepository
from researchos.workspace.dto import PaperLibraryStateDTO, ReadingPositionDTO
from researchos.workspace.exceptions import (
    DocumentNotFoundError,
    InvalidReadingPositionError,
    PaperNotFoundError,
    StructuredExtractionNotFoundError,
)
from researchos.workspace.models import ReadingPosition, ReadStatus
from researchos.workspace.repository import (
    PaperLibraryStateRepository,
    ReadingPositionRepository,
)

_DEFAULT_READ_STATUS = ReadStatus.UNREAD.value


def _to_position_dto(position: ReadingPosition) -> ReadingPositionDTO:
    """Convert one ORM reading-position row into its DTO."""
    return ReadingPositionDTO(
        paper_id=position.paper_id,
        document_id=position.document_id,
        structured_extraction_id=position.structured_extraction_id,
        section_id=position.section_id,
        paragraph_index=position.paragraph_index,
        updated_at=position.updated_at,
    )


def _section_paragraph_indices(artifact: StructuredExtraction) -> dict[str, set[int]]:
    """Map ``section_id`` -> valid paragraph indices of one artifact payload.

    The stored ``structured_data`` JSONB is untrusted input: malformed shapes
    are rejected as controlled domain errors instead of raw TypeErrors.
    """
    data: Any = artifact.structured_data
    sections = data.get("sections") if isinstance(data, dict) else None
    if not isinstance(sections, list):
        raise InvalidReadingPositionError("stored artifact has no readable sections")

    indices: dict[str, set[int]] = {}
    for section in sections:
        if not isinstance(section, dict):
            continue
        section_id = section.get("section_id")
        if not isinstance(section_id, str):
            continue
        paragraphs = section.get("paragraphs")
        valid: set[int] = set()
        if isinstance(paragraphs, list):
            for paragraph in paragraphs:
                if isinstance(paragraph, dict):
                    index = paragraph.get("index")
                    if isinstance(index, int) and not isinstance(index, bool):
                        valid.add(index)
        indices[section_id] = valid
    return indices


class PaperLibraryStateService:
    """Reads and updates user library state of one paper.

    Reads return defaults (not favorite, ``unread``) for a paper without a
    persisted row — they never create a row automatically. Writes create the
    row on first change and update only the fields the caller provided, so a
    repeated PATCH with the same values is a harmless no-op.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._repository = PaperLibraryStateRepository(session)
        self._papers = PaperRepository(session)

    async def get_library_state(self, paper_id: int) -> PaperLibraryStateDTO:
        """Return the state of one paper, defaults when no row exists.

        Raises :class:`~researchos.workspace.exceptions.PaperNotFoundError`
        when the paper itself does not exist.
        """
        paper = await self._papers.get_by_id(paper_id)
        if paper is None:
            raise PaperNotFoundError(f"paper {paper_id} does not exist")

        state = await self._repository.get_state(paper_id)
        if state is None:
            return PaperLibraryStateDTO(paper_id=paper_id)
        return PaperLibraryStateDTO(
            paper_id=paper_id,
            is_favorite=state.is_favorite,
            read_status=state.read_status,
        )

    async def get_library_states(self, paper_ids: Sequence[int]) -> list[PaperLibraryStateDTO]:
        """Bulk-fetch the library state of many papers (removes the N+1 pattern).

        Runs exactly two queries regardless of the batch size: one existence
        check over ``papers`` and one ``IN`` lookup over
        ``paper_library_state``. Duplicates in ``paper_ids`` are collapsed
        (first occurrence wins). Papers without a persisted state row receive
        defaults (not favorite, ``unread``); IDs of papers that do not exist
        are omitted from the result instead of being reported as stateful.
        Result order follows the first-occurrence order of the input.
        """
        unique_ids = list(dict.fromkeys(paper_ids))
        if not unique_ids:
            return []

        existing = set(await self._papers.get_existing_ids(unique_ids))
        states = await self._repository.get_states([pid for pid in unique_ids if pid in existing])

        dtos: list[PaperLibraryStateDTO] = []
        for paper_id in unique_ids:
            if paper_id not in existing:
                continue
            state = states.get(paper_id)
            if state is None:
                dtos.append(PaperLibraryStateDTO(paper_id=paper_id))
            else:
                dtos.append(
                    PaperLibraryStateDTO(
                        paper_id=paper_id,
                        is_favorite=state.is_favorite,
                        read_status=state.read_status,
                    )
                )
        return dtos

    async def update_library_state(
        self,
        paper_id: int,
        is_favorite: bool | None = None,
        read_status: str | None = None,
    ) -> PaperLibraryStateDTO:
        """Partially update the state of one paper.

        Creates the row on first change (missing fields fall back to
        defaults); unprovided fields of an existing row are never reset.
        Returns the resulting state. Raises
        :class:`~researchos.workspace.exceptions.PaperNotFoundError` when
        the paper itself does not exist.
        """
        resolved_favorite = False if is_favorite is None else is_favorite
        resolved_status = _DEFAULT_READ_STATUS if read_status is None else read_status

        # The existence check runs inside the write transaction: reading via
        # the session's autobegin first would leave a transaction open and
        # break the explicit ``session.begin()`` below.
        async with self._session.begin():
            paper = await self._papers.get_by_id(paper_id)
            if paper is None:
                raise PaperNotFoundError(f"paper {paper_id} does not exist")
            state = await self._repository.get_state(paper_id)
            if state is None:
                state = await self._repository.create_state(
                    paper_id,
                    is_favorite=resolved_favorite,
                    read_status=resolved_status,
                )
            else:
                state = await self._repository.update_state(
                    paper_id,
                    is_favorite=is_favorite,
                    read_status=read_status,
                )
                if state is None:  # pragma: no cover — defensive, row just observed
                    state = await self._repository.create_state(
                        paper_id,
                        is_favorite=resolved_favorite,
                        read_status=resolved_status,
                    )

        return PaperLibraryStateDTO(
            paper_id=paper_id,
            is_favorite=state.is_favorite,
            read_status=state.read_status,
        )


class ReadingPositionService:
    """Reads and saves the reader position of one paper (Task 07.3-T2).

    Reads return ``None`` when no position was ever saved; saves fully
    replace the single position row. A save validates the whole ownership
    chain — the paper exists, the document belongs to that paper, the
    structuring artifact belongs to that document, and the
    ``(section_id, paragraph_index)`` coordinates exist inside the artifact's
    stored structure — so a stale or foreign position is rejected instead of
    being silently stored. All checks are fast local database lookups and run
    inside one short write transaction.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._repository = ReadingPositionRepository(session)
        self._papers = PaperRepository(session)
        self._documents = DocumentRepository(session)
        self._extractions = ExtractionResultRepository(session)
        self._structured = StructuredExtractionRepository(session)

    async def get_position(self, paper_id: int) -> ReadingPositionDTO | None:
        """Return the saved position of one paper, or ``None`` when absent.

        The stored artifact is not validated here: a position saved against
        an older structuring version is returned as-is (it stays in the
        database); only the reader decides whether it is restorable.

        Raises :class:`~researchos.workspace.exceptions.PaperNotFoundError`
        when the paper itself does not exist.
        """
        paper = await self._papers.get_by_id(paper_id)
        if paper is None:
            raise PaperNotFoundError(f"paper {paper_id} does not exist")

        position = await self._repository.get_position(paper_id)
        if position is None:
            return None
        return _to_position_dto(position)

    async def save_position(
        self,
        paper_id: int,
        *,
        document_id: int,
        structured_extraction_id: int,
        section_id: str,
        paragraph_index: int,
    ) -> ReadingPositionDTO:
        """Save or fully replace the reading position of one paper.

        A repeated PUT with the same values is safe (the atomic upsert simply
        overwrites the identical row). Every validation failure raises a
        typed domain error; mapping to HTTP codes is the API layer's job.

        Raises:
            PaperNotFoundError: no local paper carries ``paper_id``.
            DocumentNotFoundError: no local document carries ``document_id``.
            InvalidReadingPositionError: the document belongs to another
                paper, or the section/paragraph coordinates do not exist
                inside the artifact's stored structure.
            StructuredExtractionNotFoundError: no structuring artifact
                carries ``structured_extraction_id``, or its source
                extraction does not belong to ``document_id``.
        """
        async with self._session.begin():
            paper = await self._papers.get_by_id(paper_id)
            if paper is None:
                raise PaperNotFoundError(f"paper {paper_id} does not exist")

            document = await self._documents.get_by_id(document_id)
            if document is None:
                raise DocumentNotFoundError(f"document {document_id} does not exist")
            if document.paper_id != paper_id:
                # A foreign document must never become the reader target of
                # this paper; report a conflict, never a silent success.
                raise InvalidReadingPositionError(
                    f"document {document_id} does not belong to paper {paper_id}"
                )

            artifact = await self._structured.get_by_id(structured_extraction_id)
            if artifact is None:
                raise StructuredExtractionNotFoundError(
                    f"structured extraction {structured_extraction_id} does not exist"
                )
            source = await self._extractions.get_by_id_and_document_id(
                document_id, artifact.source_extraction_id
            )
            if source is None:
                # The artifact exists but belongs to another document: the
                # caller must not learn which document owns it.
                raise StructuredExtractionNotFoundError(
                    f"structured extraction {structured_extraction_id} is not "
                    f"available for document {document_id}"
                )

            indices = _section_paragraph_indices(artifact)
            if section_id not in indices:
                raise InvalidReadingPositionError(
                    f"section {section_id!r} does not exist in the artifact"
                )
            if paragraph_index not in indices[section_id]:
                raise InvalidReadingPositionError(
                    f"paragraph index {paragraph_index} does not exist in section {section_id!r}"
                )

            position = await self._repository.save_position(
                paper_id=paper_id,
                document_id=document_id,
                structured_extraction_id=structured_extraction_id,
                section_id=section_id,
                paragraph_index=paragraph_index,
            )
        return _to_position_dto(position)

    async def delete_position(self, paper_id: int) -> None:
        """Delete the saved position of one paper.

        Deleting a position that does not exist is a safe no-op (repeated
        DELETE calls return the same success response).

        Raises:
            PaperNotFoundError: no local paper carries ``paper_id``.
        """
        # The existence check runs inside the write transaction: reading via
        # the session's autobegin first would leave a transaction open and
        # break the explicit ``session.begin()`` below.
        async with self._session.begin():
            paper = await self._papers.get_by_id(paper_id)
            if paper is None:
                raise PaperNotFoundError(f"paper {paper_id} does not exist")
            await self._repository.delete_position(paper_id)
