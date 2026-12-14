"""PostgreSQL persistence for :class:`StructuredExtraction` artifacts.

Append-only repository for the structuring layer: every successful structuring
run inserts a new row; nothing here updates or deletes previous artifacts, so
structuring history survives reprocessing and algorithm upgrades. The owning
document is never stored: document-scoped lookups join through
``extraction_results``, which also guarantees a structuring artifact can never
reference a document that does not own its source extraction.

Like :class:`~researchos.documents.repository.DocumentRepository`, this class
never commits or rolls back: transaction boundaries belong to the caller (the
service layer), which supplies the session via its constructor.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.documents.models import ExtractionResult, StructuredExtraction

_MAX_PER_PAGE = 100


class StructuredExtractionRepository:
    """Database persistence operations for :class:`StructuredExtraction`.

    All methods operate on the injected session without committing; the
    caller owns transaction boundaries. The artifact is append-only: the
    class intentionally exposes no update or delete operation.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(
        self,
        *,
        source_extraction_id: int,
        structurer_name: str,
        structurer_version: str,
        input_sha256: str,
        structured_data: Mapping[str, Any],
        warnings: Sequence[Mapping[str, Any]],
    ) -> tuple[StructuredExtraction, bool]:
        """Insert a structuring artifact, atomically reporting insertion.

        A single ``INSERT ... ON CONFLICT (uq_structured_extractions_dedupe)
        DO NOTHING ... RETURNING`` implements first-write-wins idempotency:
        PostgreSQL returns the row only when this call actually inserted it,
        so ``inserted`` is ``True`` exactly for new rows. On conflict the
        existing record is fetched by the full dedupe key, which makes a
        repeated identical run a no-op even under concurrent writers (the
        conflicting statement waits for the other transaction under READ
        COMMITTED, then the fallback SELECT observes the committed row).

        Unrelated integrity failures (an invalid source-extraction foreign
        key or a violated CHECK constraint) are not targeted by the conflict
        clause and propagate as ``IntegrityError``. Does not commit.
        """
        row: dict[str, object] = {
            "source_extraction_id": source_extraction_id,
            "structurer_name": structurer_name,
            "structurer_version": structurer_version,
            "input_sha256": input_sha256,
            # Copy into plain JSON containers so only plain dicts/lists are
            # handed to the JSONB serializer.
            "structured_data": dict(structured_data),
            "warnings": [dict(warning) for warning in warnings],
        }
        insert_stmt = (
            pg_insert(StructuredExtraction)
            .values(row)
            .on_conflict_do_nothing(constraint="uq_structured_extractions_dedupe")
            .returning(StructuredExtraction)
        )
        result = await self._session.execute(insert_stmt)
        inserted = result.scalar_one_or_none()
        if inserted is not None:
            return inserted, True

        existing = await self._session.execute(
            select(StructuredExtraction).where(
                StructuredExtraction.source_extraction_id == source_extraction_id,
                StructuredExtraction.structurer_name == structurer_name,
                StructuredExtraction.structurer_version == structurer_version,
                StructuredExtraction.input_sha256 == input_sha256,
            )
        )
        record = existing.scalar_one_or_none()
        if record is None:
            raise RuntimeError(
                f"structured extraction missing after insert "
                f"(source_extraction_id={source_extraction_id}, "
                f"structurer={structurer_name}@{structurer_version})"
            )
        return record, False

    async def get_by_id(self, extraction_id: int) -> StructuredExtraction | None:
        """Return the artifact with the given primary key, or ``None``.

        Does not commit or raise HTTP-style exceptions.
        """
        return await self._session.get(StructuredExtraction, extraction_id)

    async def get_latest_by_document(self, document_id: int) -> StructuredExtraction | None:
        """Return the newest artifact of one document, or ``None``.

        The document scope is resolved by joining through
        ``extraction_results.document_id`` (the only stored ownership link).
        Ordering is ``created_at DESC, id DESC``: the ``id`` tie-breaker makes
        rows sharing a creation timestamp (same-transaction inserts)
        deterministically ordered. Does not commit.
        """
        result = await self._session.execute(
            select(StructuredExtraction)
            .join(
                ExtractionResult,
                StructuredExtraction.source_extraction_id == ExtractionResult.id,
            )
            .where(ExtractionResult.document_id == document_id)
            .order_by(StructuredExtraction.created_at.desc(), StructuredExtraction.id.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def list_by_document(
        self,
        document_id: int,
        page: int = 1,
        per_page: int = 20,
    ) -> tuple[list[StructuredExtraction], int]:
        """Return one page of a document's artifacts plus the total count.

        Pagination is 1-based and validated here (``page >= 1``,
        ``1 <= per_page <= 100``); ordering is deterministic:
        ``created_at DESC, id DESC`` (the ``id`` tie-breaker makes rows
        sharing a creation timestamp orderable). Does not commit.
        """
        if page < 1:
            raise ValueError(f"page must be >= 1, got {page}")
        if per_page < 1 or per_page > _MAX_PER_PAGE:
            raise ValueError(f"per_page must be in 1..{_MAX_PER_PAGE}, got {per_page}")

        joined = (
            select(StructuredExtraction)
            .join(
                ExtractionResult,
                StructuredExtraction.source_extraction_id == ExtractionResult.id,
            )
            .where(ExtractionResult.document_id == document_id)
        )
        total: int = (
            await self._session.scalar(select(func.count()).select_from(joined.subquery())) or 0
        )
        result = await self._session.execute(
            joined.order_by(StructuredExtraction.created_at.desc(), StructuredExtraction.id.desc())
            .offset((page - 1) * per_page)
            .limit(per_page)
        )
        items = list(result.scalars())
        return items, total

    async def list_by_source_extraction(
        self, source_extraction_id: int
    ) -> list[StructuredExtraction]:
        """Return all artifacts of one extraction result, oldest first.

        Ordering is ``id`` ascending: a stable chronological order across
        structurer versions and re-runs of the same source text. Does not
        commit.
        """
        result = await self._session.execute(
            select(StructuredExtraction)
            .where(StructuredExtraction.source_extraction_id == source_extraction_id)
            .order_by(StructuredExtraction.id)
        )
        return list(result.scalars())
