"""Persistence layer for documents.

The repository owns PostgreSQL-specific persistence operations for
:class:`~researchos.documents.models.Document` records only: conflict-tolerant
creation against the ``(paper_id, sha256_checksum)`` unique constraint,
lookups, paginated listing and database-level status updates. It never
touches the filesystem, storage adapters, external APIs or HTTP, and it
never commits or rolls back: transaction boundaries belong to the caller
(the future service layer), which supplies the session via its constructor.
"""

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.documents.models import Document, DocumentStatus
from researchos.documents.storage.base import validate_checksum

_MAX_PER_PAGE = 100


class DocumentRepository:
    """Database persistence operations for :class:`Document` records.

    All methods operate on the injected session without committing; the
    caller owns transaction boundaries.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(
        self,
        *,
        paper_id: int,
        original_filename: str,
        mime_type: str,
        file_size_bytes: int,
        sha256_checksum: str,
        storage_key: str,
    ) -> tuple[Document, bool]:
        """Insert a document, atomically reporting whether it was inserted.

        The checksum is normalized to lowercase (same validation as the
        storage layer) before insertion.

        A single ``INSERT ... ON CONFLICT (uq_documents_paper_sha256) DO
        NOTHING ... RETURNING`` implements first-write-wins deduplication
        atomically: PostgreSQL returns the row only when this call actually
        inserted it, so ``inserted`` is ``True`` exactly for new rows and
        ``False`` for a conflicting previous or concurrent record. This
        avoids the race inherent in a separate existence-check SELECT and
        is safe under READ COMMITTED: the conflicting statement waits for
        the other transaction, then the fallback SELECT observes the row it
        committed.

        Unrelated integrity failures (for example an invalid paper foreign
        key or a violated CHECK constraint) are not targeted by the conflict
        clause and propagate as ``IntegrityError``. Does not commit.
        """
        normalized = validate_checksum(sha256_checksum)
        row: dict[str, object] = {
            "paper_id": paper_id,
            "original_filename": original_filename,
            "mime_type": mime_type,
            "file_size_bytes": file_size_bytes,
            "sha256_checksum": normalized,
            "storage_key": storage_key,
        }
        insert_stmt = (
            pg_insert(Document)
            .values(row)
            .on_conflict_do_nothing(constraint="uq_documents_paper_sha256")
            .returning(Document)
        )
        result = await self._session.execute(insert_stmt)
        inserted = result.scalar_one_or_none()
        if inserted is not None:
            return inserted, True

        existing = await self._session.execute(
            select(Document).where(
                Document.paper_id == paper_id,
                Document.sha256_checksum == normalized,
            )
        )
        document = existing.scalar_one_or_none()
        if document is None:
            raise RuntimeError(
                f"document missing after insert (paper_id={paper_id}, sha256={normalized[:12]}...)"
            )
        return document, False

    async def get_by_id(self, document_id: int) -> Document | None:
        """Return the document with the given primary key, or ``None``.

        Does not commit or raise HTTP-style exceptions.
        """
        return await self._session.get(Document, document_id)

    async def get_by_paper_and_checksum(
        self,
        paper_id: int,
        sha256_checksum: str,
    ) -> Document | None:
        """Return the document for ``(paper_id, sha256_checksum)`` or ``None``.

        The checksum is normalized with the same storage-layer validation
        used by :meth:`create`, so uppercase digests match lowercase rows.
        Does not commit.
        """
        normalized = validate_checksum(sha256_checksum)
        result = await self._session.execute(
            select(Document).where(
                Document.paper_id == paper_id,
                Document.sha256_checksum == normalized,
            )
        )
        return result.scalar_one_or_none()

    async def list_by_paper(
        self,
        paper_id: int,
        page: int = 1,
        per_page: int = 20,
    ) -> tuple[list[Document], int]:
        """Return one page of a paper's documents plus the total count.

        Pagination is 1-based and validated here (``page >= 1``,
        ``1 <= per_page <= 100``); ordering is deterministic:
        ``created_at DESC, id DESC`` (the ``id`` tie-breaker makes rows
        sharing a transaction timestamp orderable). Does not commit.
        """
        if page < 1:
            raise ValueError(f"page must be >= 1, got {page}")
        if per_page < 1 or per_page > _MAX_PER_PAGE:
            raise ValueError(f"per_page must be in 1..{_MAX_PER_PAGE}, got {per_page}")

        total: int = (
            await self._session.scalar(
                select(func.count()).select_from(Document).where(Document.paper_id == paper_id)
            )
            or 0
        )
        result = await self._session.execute(
            select(Document)
            .where(Document.paper_id == paper_id)
            .order_by(Document.created_at.desc(), Document.id.desc())
            .offset((page - 1) * per_page)
            .limit(per_page)
        )
        items = list(result.scalars())
        return items, total

    async def update_status(
        self,
        document_id: int,
        status: DocumentStatus | str,
        attempts: int | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> Document | None:
        """Update processing state fields of one document.

        ``status`` is always written; ``attempts``, ``error_code`` and
        ``error_message`` are updated only when supplied. Invalid status
        values are rejected in Python via :class:`DocumentStatus`, and the
        database CHECK constraint remains the final guard. State transition
        rules deliberately do not live here; they belong to the service
        layer. Returns the updated document or ``None`` for a missing id.
        Does not commit.
        """
        try:
            normalized_status = DocumentStatus(status).value
        except ValueError as exc:
            raise ValueError(f"unsupported document status: {status!r}") from exc

        values: dict[str, object] = {"status": normalized_status}
        if attempts is not None:
            values["attempts"] = attempts
        if error_code is not None:
            values["error_code"] = error_code
        if error_message is not None:
            values["error_message"] = error_message

        result = await self._session.execute(
            update(Document).where(Document.id == document_id).values(**values).returning(Document)
        )
        return result.scalar_one_or_none()
