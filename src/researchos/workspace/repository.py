"""Persistence layer for the user workspace (Task 07.3-T1, T2).

The repository owns PostgreSQL-specific persistence only: lookups, creation
and partial updates of ``paper_library_state`` rows, and the atomic insert /
replace / delete operations of ``reading_position`` rows. It never commits or
rolls back transactions — transaction boundaries belong to the service layer,
which supplies the :class:`~sqlalchemy.ext.asyncio.AsyncSession`.
"""

from collections.abc import Sequence

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.workspace.models import PaperLibraryState, ReadingPosition


class PaperLibraryStateRepository:
    """Database persistence operations for :class:`PaperLibraryState`.

    All methods operate on the injected session without committing; the
    caller (service layer) owns transaction boundaries.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_state(self, paper_id: int) -> PaperLibraryState | None:
        """Return the library state of one paper, or ``None`` when absent.

        Does not commit or raise HTTP-style exceptions. Absence is a normal
        result: the service layer converts it to defaults, never to an error.
        """
        return await self._session.get(PaperLibraryState, paper_id)

    async def get_states(self, paper_ids: Sequence[int]) -> dict[int, PaperLibraryState]:
        """Bulk-fetch state rows for many papers in a single query.

        Keys are ``paper_id``; papers without a persisted row are simply
        absent from the mapping (the service converts that to defaults).
        Does not commit.
        """
        if not paper_ids:
            return {}
        result = await self._session.execute(
            select(PaperLibraryState).where(PaperLibraryState.paper_id.in_(paper_ids))
        )
        return {state.paper_id: state for state in result.scalars()}

    async def create_state(
        self,
        paper_id: int,
        *,
        is_favorite: bool = False,
        read_status: str = "unread",
    ) -> PaperLibraryState:
        """Insert one library state row. Does not commit."""
        state = PaperLibraryState(
            paper_id=paper_id,
            is_favorite=is_favorite,
            read_status=read_status,
        )
        self._session.add(state)
        return state

    async def update_state(
        self,
        paper_id: int,
        *,
        is_favorite: bool | None = None,
        read_status: str | None = None,
    ) -> PaperLibraryState | None:
        """Partially update one row; only non-``None`` fields are changed.

        Returns the updated row, or ``None`` when no row exists. Does not
        commit.
        """
        values: dict[str, object] = {}
        if is_favorite is not None:
            values["is_favorite"] = is_favorite
        if read_status is not None:
            values["read_status"] = read_status
        if not values:
            return await self.get_state(paper_id)

        result = await self._session.execute(
            update(PaperLibraryState)
            .where(PaperLibraryState.paper_id == paper_id)
            .values(**values)
            .returning(PaperLibraryState)
        )
        return result.scalar_one_or_none()


class ReadingPositionRepository:
    """Database persistence operations for :class:`ReadingPosition`.

    All methods operate on the injected session without committing; the
    caller (service layer) owns transaction boundaries. The reader keeps
    exactly one position per paper, so this repository exposes no listing
    or history operation.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_position(self, paper_id: int) -> ReadingPosition | None:
        """Return the saved position of one paper, or ``None`` when absent.

        Does not commit or raise HTTP-style exceptions; absence is a normal
        result (the reader simply starts from the beginning).
        """
        return await self._session.get(ReadingPosition, paper_id)

    async def save_position(
        self,
        *,
        paper_id: int,
        document_id: int,
        structured_extraction_id: int,
        section_id: str,
        paragraph_index: int,
    ) -> ReadingPosition:
        """Insert or fully replace the single position row of one paper.

        One atomic ``INSERT ... ON CONFLICT (paper_id) DO UPDATE ...
        RETURNING`` implements the replace semantics safely under concurrent
        PUTs for the same paper: under READ COMMITTED the conflicting
        statement waits for the winner's row lock and then overwrites the
        committed row, so the table always holds exactly one row per paper.
        ``updated_at`` is written explicitly (the ORM ``onupdate`` hook does
        not fire for Core statements). Does not commit.
        """
        row: dict[str, object] = {
            "paper_id": paper_id,
            "document_id": document_id,
            "structured_extraction_id": structured_extraction_id,
            "section_id": section_id,
            "paragraph_index": paragraph_index,
        }
        insert_stmt = (
            pg_insert(ReadingPosition)
            .values(row)
            .on_conflict_do_update(
                index_elements=["paper_id"],
                set_={**row, "updated_at": func.now()},
            )
            .returning(ReadingPosition)
        )
        result = await self._session.execute(insert_stmt)
        return result.scalar_one()

    async def delete_position(self, paper_id: int) -> bool:
        """Delete the position row of one paper; ``True`` when one existed.

        A repeated delete matches zero rows and returns ``False`` — the safe
        idempotent semantics the API relies on. Does not commit.
        """
        position = await self.get_position(paper_id)
        if position is None:
            return False
        await self._session.delete(position)
        return True
