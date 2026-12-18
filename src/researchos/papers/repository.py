"""Persistence layer for papers.

The repository owns PostgreSQL-specific persistence operations only:
bulk insertion with conflict-tolerant deduplication, primary-key lookups
and paginated listing. It never calls providers, performs HTTP requests,
commits or rolls back transactions, or contains FastAPI-specific logic.
Transaction ownership belongs to the service layer, which supplies the
:class:`~sqlalchemy.ext.asyncio.AsyncSession` via its constructor.
"""

from collections.abc import Sequence
from typing import Any

from sqlalchemy import ColumnElement, func, select, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.papers.dto import InternalPaperDTO, PaperListSort
from researchos.papers.models import Paper
from researchos.workspace.models import PaperLibraryState, ReadStatus

_LIKE_ESCAPE = "\\"


def _ilike_pattern(value: str) -> str:
    """Wrap a user search term into an escaped ``%term%`` ILIKE pattern.

    ``%``, ``_`` and the escape character itself are escaped so user input
    is matched literally and can never widen the match set.
    """
    escaped = (
        value.replace(_LIKE_ESCAPE, _LIKE_ESCAPE * 2)
        .replace("%", _LIKE_ESCAPE + "%")
        .replace("_", _LIKE_ESCAPE + "_")
    )
    return f"%{escaped}%"


def _sort_order(sort: PaperListSort) -> tuple[ColumnElement[Any], ...]:
    """Map a sort choice to an ORDER BY tuple with a deterministic ``id`` tail.

    ``Any`` in the element type is required by SQLAlchemy's column-type
    plumbing: concrete orders mix ``SortAs`` expressions of different value
    types (``datetime``, ``int``, ``str``) behind one heterogeneous tuple.
    """
    match sort:
        case PaperListSort.NEWEST:
            return (Paper.created_at.desc(), Paper.id.desc())
        case PaperListSort.OLDEST:
            return (Paper.created_at.asc(), Paper.id.asc())
        case PaperListSort.TITLE:
            return (Paper.title.asc(), Paper.id.asc())
        case PaperListSort.YEAR_DESC:
            return (Paper.publication_year.desc().nullslast(), Paper.id.desc())
        case PaperListSort.YEAR_ASC:
            return (Paper.publication_year.asc().nullslast(), Paper.id.asc())
    raise ValueError(f"unsupported sort order: {sort!r}")  # pragma: no cover


class PaperRepository:
    """Database persistence operations for :class:`Paper` records.

    All methods operate on the injected session without committing; the
    caller (service layer) owns transaction boundaries.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def save_many(
        self,
        papers: Sequence[InternalPaperDTO],
    ) -> list[Paper]:
        """Persist normalized paper DTOs with first-write-wins deduplication.

        Duplicate ``(source, external_id)`` keys within the batch are
        collapsed, keeping the first occurrence. Records are inserted with
        ``INSERT ... ON CONFLICT DO NOTHING`` against the existing unique
        constraint, so existing rows are never updated. Both newly inserted
        and previously existing records are re-fetched and returned in the
        order of first occurrence in the input.

        Does not commit or roll back.
        """
        if not papers:
            return []

        # Deduplicate by provider key, preserving first-occurrence order.
        unique: dict[tuple[str, str], InternalPaperDTO] = {}
        for dto in papers:
            unique.setdefault((dto.source, dto.external_id), dto)

        # Insert in sorted key order to establish a consistent lock order
        # and reduce the chance of deadlocks during concurrent bulk writes.
        ordered_keys = sorted(unique)
        rows: list[dict[str, object]] = [
            {
                "source": unique[key].source,
                "external_id": unique[key].external_id,
                "title": unique[key].title,
                "doi": unique[key].doi,
                "publication_year": unique[key].publication_year,
                "publication_date": unique[key].publication_date,
                "abstract": unique[key].abstract,
                "authors": list(unique[key].authors),
                "raw_metadata": dict(unique[key].raw_metadata),
            }
            for key in ordered_keys
        ]

        insert_stmt = (
            pg_insert(Paper)
            .values(rows)
            .on_conflict_do_nothing(index_elements=["source", "external_id"])
        )
        await self._session.execute(insert_stmt)

        # Re-fetch under READ COMMITTED: the fresh statement snapshot sees
        # rows committed by concurrent transactions after our insert ran.
        result = await self._session.execute(
            select(Paper).where(tuple_(Paper.source, Paper.external_id).in_(ordered_keys))
        )
        fetched: dict[tuple[str, str], Paper] = {
            (paper.source, paper.external_id): paper for paper in result.scalars()
        }

        missing = [key for key in ordered_keys if key not in fetched]
        if missing:
            raise RuntimeError(
                f"{len(missing)} paper(s) missing after bulk insert "
                f"(keys: {missing[:5]}{'...' if len(missing) > 5 else ''})"
            )

        # Return in first-occurrence input order, independent of DB order.
        return [fetched[key] for key in unique]

    async def get_by_id(self, paper_id: int) -> Paper | None:
        """Return the paper with the given primary key, or ``None``.

        Does not commit or raise HTTP-style exceptions.
        """
        return await self._session.get(Paper, paper_id)

    async def list_papers(
        self,
        page: int,
        per_page: int,
        *,
        search: str | None = None,
        is_favorite: bool | None = None,
        read_status: str | None = None,
        sort: PaperListSort = PaperListSort.NEWEST,
    ) -> tuple[list[Paper], int]:
        """Return one page of papers plus the total record count.

        Optional filters run in PostgreSQL **before** LIMIT/OFFSET, and the
        ``total`` count is computed with the same filters applied, so the
        envelope describes the filtered result set, not the whole table:

        - ``search``: case-insensitive substring match over ``title`` and
          ``doi`` (user input is escaped, never treated as a LIKE pattern);
        - ``is_favorite`` / ``read_status``: applied against
          ``paper_library_state`` via an outer join; a paper without a state
          row is treated as ``favorite=false`` / ``read_status=unread``
          (``COALESCE`` on the joined columns).

        Pagination is 1-based. Ordering is deterministic for every sort
        choice: the requested key plus an ``id`` tie-breaker. Pagination
        values are not validated or clamped here; that belongs to the
        service/API boundary. Does not commit.
        """
        stmt = select(Paper)
        count_stmt = select(func.count()).select_from(Paper)

        if is_favorite is not None or read_status is not None:
            # Outer join so papers without a state row are still listed and
            # are filterable through their implicit defaults.
            stmt = stmt.outerjoin(PaperLibraryState, PaperLibraryState.paper_id == Paper.id)
            count_stmt = count_stmt.outerjoin(
                PaperLibraryState, PaperLibraryState.paper_id == Paper.id
            )

        if search is not None:
            pattern = _ilike_pattern(search)
            search_condition: ColumnElement[bool] = Paper.title.ilike(
                pattern, escape=_LIKE_ESCAPE
            ) | (Paper.doi.is_not(None) & Paper.doi.ilike(pattern, escape=_LIKE_ESCAPE))
            stmt = stmt.where(search_condition)
            count_stmt = count_stmt.where(search_condition)

        if is_favorite is not None:
            favorite_condition: ColumnElement[bool] = (
                func.coalesce(PaperLibraryState.is_favorite, False) == is_favorite
            )
            stmt = stmt.where(favorite_condition)
            count_stmt = count_stmt.where(favorite_condition)

        if read_status is not None:
            status_condition: ColumnElement[bool] = (
                func.coalesce(PaperLibraryState.read_status, ReadStatus.UNREAD.value) == read_status
            )
            stmt = stmt.where(status_condition)
            count_stmt = count_stmt.where(status_condition)

        total: int = await self._session.scalar(count_stmt) or 0
        result = await self._session.execute(
            stmt.order_by(*_sort_order(sort)).offset((page - 1) * per_page).limit(per_page)
        )
        papers = list(result.scalars())
        return papers, total

    async def get_existing_ids(self, paper_ids: Sequence[int]) -> list[int]:
        """Return the subset of ``paper_ids`` that exist in one query.

        Used by the batch library-state lookup to omit unknown IDs without
        fabricating state for papers that do not exist. Does not commit.
        """
        if not paper_ids:
            return []
        result = await self._session.execute(select(Paper.id).where(Paper.id.in_(paper_ids)))
        return list(result.scalars())
