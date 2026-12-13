"""Persistence layer for papers.

The repository owns PostgreSQL-specific persistence operations only:
bulk insertion with conflict-tolerant deduplication, primary-key lookups
and paginated listing. It never calls providers, performs HTTP requests,
commits or rolls back transactions, or contains FastAPI-specific logic.
Transaction ownership belongs to the service layer, which supplies the
:class:`~sqlalchemy.ext.asyncio.AsyncSession` via its constructor.
"""

from collections.abc import Sequence

from sqlalchemy import func, select, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.papers.dto import InternalPaperDTO
from researchos.papers.models import Paper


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
    ) -> tuple[list[Paper], int]:
        """Return one page of papers plus the total record count.

        Pagination is 1-based. Ordering is deterministic:
        ``created_at DESC, id DESC`` (the ``id`` tie-breaker makes rows
        inserted in the same transaction orderable). Pagination values are
        not validated or clamped here; that belongs to the service/API
        boundary. Does not commit.
        """
        total: int = await self._session.scalar(select(func.count()).select_from(Paper)) or 0
        result = await self._session.execute(
            select(Paper)
            .order_by(Paper.created_at.desc(), Paper.id.desc())
            .offset((page - 1) * per_page)
            .limit(per_page)
        )
        papers = list(result.scalars())
        return papers, total
