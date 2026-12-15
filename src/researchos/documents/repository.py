"""Persistence layer for documents.

The repository owns PostgreSQL-specific persistence operations for the
documents domain: :class:`~researchos.documents.models.Document` records
(conflict-tolerant creation against the ``(paper_id, sha256_checksum)``
unique constraint, lookups, paginated listing and database-level status
updates) and append-only :class:`~researchos.documents.models.ExtractionResult`
artifacts. It never
touches the filesystem, storage adapters, external APIs or HTTP, and it
never commits or rolls back: transaction boundaries belong to the caller
(the future service layer), which supplies the session via its constructor.
"""

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import case, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.documents.models import (
    Document,
    DocumentOrigin,
    DocumentProcessingStage,
    DocumentStatus,
    ExtractionResult,
)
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
        origin: DocumentOrigin | str = DocumentOrigin.MANUAL_UPLOAD,
        source_url: str | None = None,
    ) -> tuple[Document, bool]:
        """Insert a document, atomically reporting whether it was inserted.

        The checksum is normalized to lowercase (same validation as the
        storage layer) before insertion. ``origin`` records how the file was
        attached (manual upload vs Open Access fetch) and ``source_url`` the
        safe public provenance URL of an Open Access document (``None`` for
        manual uploads).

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
            "origin": DocumentOrigin(origin).value,
            "source_url": source_url,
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

    async def update_status_if_status(
        self,
        document_id: int,
        status: DocumentStatus | str,
        expected_status: DocumentStatus | str,
        *,
        attempts: int | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        clear_error_fields: bool = False,
    ) -> Document | None:
        """Update processing state only when the current status matches.

        This is the optimistic-concurrency variant of :meth:`update_status`
        used by the processing service: the UPDATE carries
        ``WHERE status = expected_status`` so a run whose expected state was
        changed by a concurrent actor updates zero rows and returns ``None``
        instead of silently overwriting the new state. Under READ COMMITTED
        the statement waits for the competing transaction's row lock and then
        re-evaluates the predicate against the committed row version.

        Field semantics mirror :meth:`update_status` (``attempts``,
        ``error_code`` and ``error_message`` are written only when supplied),
        plus ``clear_error_fields``: when ``True``, ``error_code`` and
        ``error_message`` are explicitly set to ``NULL`` (used when a run
        completes successfully and previous failure state must be removed).
        ``clear_error_fields`` takes precedence over supplied error values.
        Returns the updated document or ``None`` for a missing id or a lost
        race. Does not commit.
        """
        try:
            normalized_status = DocumentStatus(status).value
            normalized_expected = DocumentStatus(expected_status).value
        except ValueError as exc:
            raise ValueError(f"unsupported document status: {status!r}") from exc

        values: dict[str, object] = {"status": normalized_status}
        if attempts is not None:
            values["attempts"] = attempts
        if error_code is not None:
            values["error_code"] = error_code
        if error_message is not None:
            values["error_message"] = error_message
        if clear_error_fields:
            values["error_code"] = None
            values["error_message"] = None

        result = await self._session.execute(
            update(Document)
            .where(Document.id == document_id, Document.status == normalized_expected)
            .values(**values)
            .returning(Document)
        )
        return result.scalar_one_or_none()

    async def acquire_processing(
        self,
        document_id: int,
        token: str,
        expected_statuses: Sequence[str],
    ) -> Document | None:
        """Atomically claim processing ownership for one attempt.

        The claim succeeds only while the document is in one of
        *expected_statuses* **and** unowned (``processing_token IS NULL``);
        the row then moves to ``processing`` and carries *token*. Because
        the guard includes the token column, a status-only comparison can no
        longer let two concurrent reprocessing attempts of a ``completed``
        document both succeed: the loser's UPDATE matches zero rows under
        READ COMMITTED (it waits for the winner's row lock, then
        re-evaluates the predicate) and gets ``None``. Does not commit.
        """
        result = await self._session.execute(
            update(Document)
            .where(
                Document.id == document_id,
                Document.status.in_(list(expected_statuses)),
                Document.processing_token.is_(None),
            )
            .values(status=DocumentStatus.PROCESSING.value, processing_token=token)
            .returning(Document)
        )
        return result.scalar_one_or_none()

    async def set_processing_stage(
        self,
        document_id: int,
        token: str,
        stage: DocumentProcessingStage | str,
        started_at: datetime,
    ) -> Document | None:
        """Advance the pipeline stage of the token-owning attempt.

        Guarded by ``id`` + ``processing_token`` exactly like
        :meth:`complete_processing`: a stale attempt whose ownership was
        replaced matches zero rows and returns ``None``, so its caller can
        roll back its transaction. Only real stage transitions are persisted;
        ``stage_started_at`` is written with every transition. Does not
        commit.
        """
        try:
            normalized_stage = DocumentProcessingStage(stage).value
        except ValueError as exc:
            raise ValueError(f"unsupported document processing stage: {stage!r}") from exc
        result = await self._session.execute(
            update(Document)
            .where(Document.id == document_id, Document.processing_token == token)
            .values(processing_stage=normalized_stage, stage_started_at=started_at)
            .returning(Document)
        )
        return result.scalar_one_or_none()

    async def complete_processing(
        self,
        document_id: int,
        token: str,
        *,
        stage: DocumentProcessingStage | str = DocumentProcessingStage.COMPLETED,
    ) -> Document | None:
        """Persist the successful outcome of the token-owning attempt.

        Updates the row only while it still carries *token*: a stale attempt
        (its ownership stolen or replaced) matches zero rows and returns
        ``None``, so its caller can roll back the whole transaction. On
        success the token is cleared (ownership released), the status becomes
        ``completed``, the pipeline stage advances to *stage* (``completed``
        by default) and stale error fields are removed. Does not commit.
        """
        normalized_stage = DocumentProcessingStage(stage).value
        result = await self._session.execute(
            update(Document)
            .where(Document.id == document_id, Document.processing_token == token)
            .values(
                status=DocumentStatus.COMPLETED.value,
                processing_stage=normalized_stage,
                processing_token=None,
                lease_expires_at=None,
                error_code=None,
                error_message=None,
            )
            .returning(Document)
        )
        return result.scalar_one_or_none()

    async def fail_processing(
        self,
        document_id: int,
        token: str,
        error_code: str,
        error_message: str,
    ) -> Document | None:
        """Record the failed outcome of the token-owning attempt.

        Guarded by *token* like :meth:`complete_processing`: an attempt whose
        ownership was replaced leaves the document untouched and returns
        ``None``. On success the status becomes ``failed``, the pipeline stage
        advances to ``failed``, the token is cleared (ownership released) and
        the safe error fields are written. Does not commit.
        """
        result = await self._session.execute(
            update(Document)
            .where(Document.id == document_id, Document.processing_token == token)
            .values(
                status=DocumentStatus.FAILED.value,
                processing_stage=DocumentProcessingStage.FAILED.value,
                processing_token=None,
                lease_expires_at=None,
                error_code=error_code,
                error_message=error_message,
            )
            .returning(Document)
        )
        return result.scalar_one_or_none()

    async def claim_pending(
        self,
        document_id: int,
        token: str,
        lease_expires_at: datetime,
        *,
        stage: DocumentProcessingStage | str = DocumentProcessingStage.EXTRACTING,
        stage_started_at: datetime | None = None,
    ) -> Document | None:
        """Atomically claim a ``pending`` document for a worker attempt.

        ``UPDATE ... SET status='processing', processing_token=:token,
        attempts=attempts+1, lease_expires_at=:lease,
        processing_stage=:stage, stage_started_at=:stage_started_at WHERE
        id=:id AND status='pending' AND processing_token IS NULL RETURNING
        ...``: the claim succeeds for exactly one concurrent caller (the
        loser's UPDATE re-evaluates the predicate under READ COMMITTED and
        matches zero rows), and ``attempts`` is incremented exactly once per
        successful claim. The claimed row enters *stage* (``extracting`` by
        default) in the same atomic transition. Does not commit.
        """
        normalized_stage = DocumentProcessingStage(stage).value
        result = await self._session.execute(
            update(Document)
            .where(
                Document.id == document_id,
                Document.status == DocumentStatus.PENDING.value,
                Document.processing_token.is_(None),
            )
            .values(
                status=DocumentStatus.PROCESSING.value,
                processing_token=token,
                lease_expires_at=lease_expires_at,
                attempts=Document.attempts + 1,
                processing_stage=normalized_stage,
                stage_started_at=stage_started_at,
            )
            .returning(Document)
        )
        return result.scalar_one_or_none()

    async def renew_lease(
        self,
        document_id: int,
        token: str,
        lease_expires_at: datetime,
    ) -> Document | None:
        """Extend the lease of the still-owning attempt.

        Guarded by ``id`` + ``status='processing'`` + ``processing_token``:
        a worker that lost ownership (token replaced or recovered) renews
        zero rows and receives ``None``, its signal to stop treating itself
        as owner. Does not commit.
        """
        result = await self._session.execute(
            update(Document)
            .where(
                Document.id == document_id,
                Document.status == DocumentStatus.PROCESSING.value,
                Document.processing_token == token,
            )
            .values(lease_expires_at=lease_expires_at)
            .returning(Document)
        )
        return result.scalar_one_or_none()

    async def recover_expired_leases(
        self,
        now: datetime,
        *,
        max_attempts: int,
        terminal_error_code: str,
        terminal_error_message: str,
    ) -> list[Document]:
        """Atomically recover processing attempts whose lease has expired.

        One conditional UPDATE invalidates the stale token and clears the
        lease for every ``processing`` row with ``lease_expires_at < now``:
        rows below the retry budget return to ``pending`` (previous error
        fields are kept as the record of the last failure), rows at or above
        it move to ``failed`` carrying *terminal_error_code*. Because the
        token is cleared, the abandoned worker can no longer persist a
        result (its token-guarded writes match zero rows). Does not commit.
        """
        below_budget = Document.attempts < max_attempts
        result = await self._session.execute(
            update(Document)
            .where(
                Document.status == DocumentStatus.PROCESSING.value,
                Document.processing_token.is_not(None),
                Document.lease_expires_at.is_not(None),
                Document.lease_expires_at < now,
            )
            .values(
                status=case(
                    (below_budget, DocumentStatus.PENDING.value),
                    else_=DocumentStatus.FAILED.value,
                ),
                processing_stage=case(
                    (below_budget, DocumentProcessingStage.QUEUED.value),
                    else_=DocumentProcessingStage.FAILED.value,
                ),
                processing_token=None,
                lease_expires_at=None,
                error_code=case(
                    (below_budget, Document.error_code),
                    else_=terminal_error_code,
                ),
                error_message=case(
                    (below_budget, Document.error_message),
                    else_=terminal_error_message,
                ),
            )
            .returning(Document)
        )
        return list(result.scalars())

    async def release_claim(
        self,
        document_id: int,
        token: str,
        *,
        max_attempts: int,
        terminal_error_code: str,
        terminal_error_message: str,
    ) -> Document | None:
        """Best-effort release of an owned claim after worker cancellation.

        Token-guarded like :meth:`complete_processing`: only the owning
        attempt releases. A below-budget attempt returns to ``pending`` so
        the next worker pass re-claims it immediately; an attempt that
        already exhausted the budget moves to ``failed``. Returns ``None``
        when the token no longer matches. Does not commit.
        """
        below_budget = Document.attempts < max_attempts
        result = await self._session.execute(
            update(Document)
            .where(
                Document.id == document_id,
                Document.status == DocumentStatus.PROCESSING.value,
                Document.processing_token == token,
            )
            .values(
                status=case(
                    (below_budget, DocumentStatus.PENDING.value),
                    else_=DocumentStatus.FAILED.value,
                ),
                processing_stage=case(
                    (below_budget, DocumentProcessingStage.QUEUED.value),
                    else_=DocumentProcessingStage.FAILED.value,
                ),
                processing_token=None,
                lease_expires_at=None,
                error_code=case(
                    (below_budget, Document.error_code),
                    else_=terminal_error_code,
                ),
                error_message=case(
                    (below_budget, Document.error_message),
                    else_=terminal_error_message,
                ),
            )
            .returning(Document)
        )
        return result.scalar_one_or_none()

    async def reschedule_failed_document(
        self,
        document_id: int,
        *,
        error_code: str,
        max_attempts: int,
    ) -> Document | None:
        """Requeue a freshly failed document for one more automatic attempt.

        Guarded by ``status='failed'`` + ``error_code`` + ``attempts <
        max_attempts`` + ``processing_token IS NULL``: only a failure that
        the token-owning attempt just recorded with a retryable code (every
        terminal transition clears the token) can be requeued, and a document
        that already exhausted the budget stays ``failed``. Error fields are
        preserved so the last failure stays visible while pending. Does not
        commit.
        """
        result = await self._session.execute(
            update(Document)
            .where(
                Document.id == document_id,
                Document.status == DocumentStatus.FAILED.value,
                Document.error_code == error_code,
                Document.attempts < max_attempts,
                Document.processing_token.is_(None),
            )
            .values(
                status=DocumentStatus.PENDING.value,
                processing_stage=DocumentProcessingStage.QUEUED.value,
            )
            .returning(Document)
        )
        return result.scalar_one_or_none()

    async def requeue_failed_document(self, document_id: int) -> Document | None:
        """Manually requeue a failed document for user-initiated reprocessing.

        Guarded by ``status='failed'`` + ``processing_token IS NULL``: only an
        unowned failed document can be requeued, and the transition to
        ``pending`` (stage ``queued``) is atomic — a concurrent worker claim
        or a second reprocess request matches zero rows and returns ``None``.
        The attempt budget and the previous error fields are preserved so the
        last failure stays visible while the document waits in the queue.
        Does not commit.
        """
        result = await self._session.execute(
            update(Document)
            .where(
                Document.id == document_id,
                Document.status == DocumentStatus.FAILED.value,
                Document.processing_token.is_(None),
            )
            .values(
                status=DocumentStatus.PENDING.value,
                processing_stage=DocumentProcessingStage.QUEUED.value,
            )
            .returning(Document)
        )
        return result.scalar_one_or_none()


class ExtractionResultRepository:
    """Append-only persistence operations for :class:`ExtractionResult`.

    Successful parser runs always insert a new row; nothing here updates or
    deletes previous artifacts, so extraction history is preserved even when
    later runs fail or reprocess the same document. Like
    :class:`DocumentRepository`, this class never commits: the caller owns
    transaction boundaries.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, result: ExtractionResult) -> ExtractionResult:
        """Register *result* and flush it inside the caller's transaction.

        Flush (not commit) keeps the atomicity of the surrounding unit of
        work: the caller can still roll back the insert together with any
        other writes made in the same transaction.
        """
        self._session.add(result)
        await self._session.flush()
        return result

    async def list_by_document(self, document_id: int) -> list[ExtractionResult]:
        """Return all extraction artifacts of one document, oldest first.

        Ordering is deterministic (``id`` ascending); the newest successful
        run is the last element. Does not commit.
        """
        result = await self._session.execute(
            select(ExtractionResult)
            .where(ExtractionResult.document_id == document_id)
            .order_by(ExtractionResult.id)
        )
        return list(result.scalars())

    async def get_latest_by_document_id(self, document_id: int) -> ExtractionResult | None:
        """Return the newest successful extraction artifact or ``None``.

        Ordering is ``run_at DESC, id DESC``: the ``id`` tie-breaker makes
        rows sharing a run timestamp (same-transaction inserts) deterministically
        ordered. Does not commit.
        """
        result = await self._session.execute(
            select(ExtractionResult)
            .where(ExtractionResult.document_id == document_id)
            .order_by(ExtractionResult.run_at.desc(), ExtractionResult.id.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def list_by_document_id(self, document_id: int) -> list[ExtractionResult]:
        """Return all extraction artifacts of one document, newest first.

        Ordering is ``run_at DESC, id DESC`` (deterministic, with the ``id``
        tie-breaker). Read-only; does not commit.
        """
        result = await self._session.execute(
            select(ExtractionResult)
            .where(ExtractionResult.document_id == document_id)
            .order_by(ExtractionResult.run_at.desc(), ExtractionResult.id.desc())
        )
        return list(result.scalars())

    async def get_by_id_and_document_id(
        self,
        document_id: int,
        extraction_id: int,
    ) -> ExtractionResult | None:
        """Return the artifact with ``id == extraction_id`` for this document.

        The ``document_id`` predicate is part of the lookup, so an artifact of
        another document is never returned under the wrong document id. Does
        not commit.
        """
        result = await self._session.execute(
            select(ExtractionResult).where(
                ExtractionResult.id == extraction_id,
                ExtractionResult.document_id == document_id,
            )
        )
        return result.scalar_one_or_none()
