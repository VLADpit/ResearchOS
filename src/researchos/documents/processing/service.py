"""Application service coordinating a single document processing run.

:class:`DocumentProcessingService` ties together existing abstractions —
:class:`~researchos.documents.models.Document` lookup,
:class:`~researchos.documents.storage.base.StorageAdapter` read,
:class:`~researchos.documents.extraction.base.PdfExtractor` parse and
:class:`~researchos.documents.models.ExtractionResult` persistence — without
duplicating any of their logic. It is independent of FastAPI and never
creates sessions itself.

The workflow is explicitly phased so that no database transaction stays
open while blocking file I/O or PDF parsing runs:

- Phase A (short transaction): load the Document, validate its status and
  atomically claim processing ownership by writing a unique
  ``processing_token`` (only possible while the document is unowned). The
  transaction is closed before any storage access.
- Phase B (no transaction, worker thread): open the stored object and run
  the extractor via ``asyncio.to_thread``; the stream is closed
  deterministically and the PDF is read exactly once.
- Phase C (short transaction): insert the new ExtractionResult and mark the
  Document ``completed`` guarded by the same ownership token, clearing the
  token and stale error fields in the same commit. A stale or stolen token
  matches zero rows, so both writes roll back together.

Ownership is the mutual-exclusion mechanism: a status-only guard cannot
exclude two concurrent reprocessing attempts of a ``completed`` document
(the status value never changes), but the token claim can — the second
attempt's conditional UPDATE matches zero rows and raises
:class:`~researchos.documents.processing.exceptions.DocumentStateConflictError`
before any extraction starts. Both terminal transitions (success and
failure) clear the token, releasing ownership for the next attempt.

Accepted input statuses are ``processing`` (the state a worker claims a
document in) and ``completed`` (explicit reprocessing, which appends a new
ExtractionResult and preserves history). ``pending``, ``uploaded`` and
``failed`` documents are rejected with
:class:`~researchos.documents.processing.exceptions.InvalidDocumentStatusError`;
claiming ``pending`` documents is the future worker's responsibility and is
never done here.

On storage or extraction failure the service records a stable error code
and a safe message on the Document (separate short transaction, guarded by
the ownership token) and raises
:class:`~researchos.documents.processing.exceptions.ExtractionFailedError`.
Persistence failures propagate unchanged and are never disguised as
parsing failures; if the failed status itself cannot be recorded (database
unavailable), the original error still propagates with the recording
failure attached as context.
"""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, NoReturn
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from researchos.documents.extraction import (
    EncryptedPdfError,
    ExtractedDocumentDTO,
    InvalidPdfError,
    PdfExtractionError,
    PdfExtractor,
    PdfReadError,
)
from researchos.documents.models import (
    DocumentProcessingStage,
    DocumentStatus,
    ExtractionResult,
)
from researchos.documents.repository import DocumentRepository, ExtractionResultRepository
from researchos.documents.storage import (
    ChecksumMismatchError,
    ObjectNotFoundError,
    StorageAdapter,
    StorageError,
)
from researchos.documents.structuring import DocumentStructurer
from researchos.documents.structuring.repository import StructuredExtractionRepository
from researchos.documents.structuring.serialization import (
    compute_input_sha256,
    structured_document_to_json,
    structuring_warnings_to_json,
)
from researchos.documents.structuring.service import pages_from_extraction

from .exceptions import (
    DocumentNotFoundError,
    DocumentStateConflictError,
    ExtractionFailedError,
    InvalidDocumentStatusError,
    ProcessingErrorCode,
)

# Input statuses accepted by this service. ``pending`` documents must be
# claimed (atomically moved to ``processing``) by the future worker first;
# ``uploaded``/``failed`` are rejected to keep state transitions explicit.
_PROCESSABLE_STATUSES = frozenset({DocumentStatus.PROCESSING.value, DocumentStatus.COMPLETED.value})


def _classify_failure(exc: BaseException) -> tuple[ProcessingErrorCode, str]:
    """Map a storage/extraction failure to a stable code and a safe message.

    Messages are generic by design: upstream exception text may contain
    internal details (paths, parser internals) that must never be persisted
    in ``Document.error_message``.
    """
    if isinstance(exc, ObjectNotFoundError):
        return ProcessingErrorCode.STORAGE_OBJECT_MISSING, "Stored document object is missing."
    if isinstance(exc, ChecksumMismatchError):
        return (
            ProcessingErrorCode.STORAGE_CHECKSUM_MISMATCH,
            "Stored document failed checksum verification.",
        )
    if isinstance(exc, StorageError):
        return ProcessingErrorCode.STORAGE_ERROR, "Document storage backend error."
    if isinstance(exc, InvalidPdfError):
        return ProcessingErrorCode.PDF_INVALID, "Document content is not a valid PDF."
    if isinstance(exc, EncryptedPdfError):
        return ProcessingErrorCode.PDF_ENCRYPTED, "Document PDF is encrypted."
    if isinstance(exc, PdfReadError):
        return ProcessingErrorCode.PDF_READ_FAILED, "Document PDF could not be parsed."
    if isinstance(exc, PdfExtractionError):
        return ProcessingErrorCode.PDF_EXTRACTION_FAILED, "PDF text extraction failed."
    return ProcessingErrorCode.EXTRACTION_UNEXPECTED, "Unexpected extraction failure."


@dataclass(frozen=True, slots=True)
class _StructuredArtifact:
    """Typed keyword arguments for one structuring artifact insert."""

    source_extraction_id: int
    structurer_name: str
    structurer_version: str
    input_sha256: str
    structured_data: dict[str, Any]
    warnings: list[dict[str, Any]]


def _build_extraction_result(document_id: int, dto: ExtractedDocumentDTO) -> ExtractionResult:
    """Convert an extraction DTO into a persistence-ready ORM row.

    The conversion is explicit and JSON-safe: nested page/warning dataclasses
    become plain dicts of strings and ints (JSONB-compatible without losing
    structure), and ``run_at`` is set explicitly as a timezone-aware UTC
    timestamp.
    """
    return ExtractionResult(
        document_id=document_id,
        parser_name=dto.parser_name,
        parser_version=dto.parser_version,
        page_count=dto.page_count,
        extracted_metadata=dict(dto.extracted_metadata),
        pages=[{"page_number": page.page_number, "text": page.text} for page in dto.pages],
        warnings=[
            {
                "code": str(warning.code),
                "message": warning.message,
                "page_number": warning.page_number,
            }
            for warning in dto.warnings
        ],
        run_at=datetime.now(timezone.utc),
    )


class DocumentProcessingService:
    """Coordinates storage read, extraction, optional structuring and persistence.

    Dependencies (session, storage adapter, extractor) are injected; the
    service owns transaction boundaries and never commits partial state.

    When a :class:`~researchos.documents.structuring.base.DocumentStructurer`
    is injected (the worker does), every successful extraction is followed by
    an automatic structuring stage over the freshly persisted extraction:

    - extraction failure → failed state (unchanged semantics);
    - one short transaction persists the ExtractionResult **and** advances
      ``processing_stage`` to ``structuring`` (token-guarded);
    - structuring runs in a worker thread (no open transaction);
    - structuring failure records the ``structuring_failed`` code while the
      successful extraction artifact stays persisted;
    - one short transaction inserts the StructuredExtraction artifact and
      completes the document (both token-guarded, rolled back together).

    Without a structurer the legacy single-phase behavior is preserved:
    extraction insert and ``completed`` transition commit atomically.
    """

    def __init__(
        self,
        session: AsyncSession,
        storage: StorageAdapter,
        extractor: PdfExtractor,
        structurer: DocumentStructurer | None = None,
    ) -> None:
        self._session = session
        self._storage = storage
        self._extractor = extractor
        self._structurer = structurer
        self._documents = DocumentRepository(session)
        self._results = ExtractionResultRepository(session)
        self._structured = StructuredExtractionRepository(session)

    async def process_document(
        self, document_id: int, *, processing_token: str | None = None
    ) -> ExtractionResult:
        """Run one extraction pass and persist its result atomically.

        Args:
            document_id: Target document primary key.
            processing_token: Optional ownership token acquired externally
                (by the persistent worker's atomic ``pending`` claim). When
                supplied, Phase A only *verifies* ownership (the document is
                ``processing`` and carries this exact token) and never
                acquires a second token, so worker and service cannot
                compete for the same attempt. When omitted, the service
                claims ownership itself for explicit processing/
                reprocessing (existing concurrency guarantees unchanged).

        Returns:
            The persisted :class:`ExtractionResult` row (committed together
            with the ``completed`` status update).

        Raises:
            DocumentNotFoundError: no document with *document_id* exists.
            InvalidDocumentStatusError: the document's current status is not
                ``processing`` or ``completed`` (self-claiming mode only).
            ExtractionFailedError: storage or extraction failed; the failed
                status and safe error fields were recorded on the Document.
            DocumentStateConflictError: ownership could not be claimed (another
                attempt owns the document), the externally supplied token does
                not match the persisted ownership, or was lost during the run;
                nothing was persisted.
        """
        if processing_token is None:
            token, checksum = await self._load_and_claim(document_id)
        else:
            token = processing_token
            checksum = await self._verify_external_ownership(document_id, token)

        try:
            dto = await asyncio.to_thread(self._read_and_extract, checksum)
        except Exception as exc:
            await self._handle_failure(document_id, token, exc)

        result = _build_extraction_result(document_id, dto)
        if self._structurer is None:
            async with self._session.begin():
                await self._results.add(result)
                completed = await self._documents.complete_processing(document_id, token)
                if completed is None:
                    # Stale attempt: ownership was stolen or replaced during
                    # extraction, so the token guard matches zero rows and both
                    # writes roll back together.
                    raise DocumentStateConflictError(
                        f"document {document_id} ownership was lost during processing"
                    )
            return result

        # Staged flow (worker): persist the extraction and advance the stage
        # to structuring in one token-guarded transaction.
        async with self._session.begin():
            await self._results.add(result)
            advanced = await self._documents.set_processing_stage(
                document_id,
                token,
                DocumentProcessingStage.STRUCTURING,
                datetime.now(timezone.utc),
            )
            if advanced is None:
                raise DocumentStateConflictError(
                    f"document {document_id} ownership was lost during processing"
                )

        structured = await self._run_structuring_stage(document_id, token, result)

        async with self._session.begin():
            await self._structured.create(
                source_extraction_id=structured.source_extraction_id,
                structurer_name=structured.structurer_name,
                structurer_version=structured.structurer_version,
                input_sha256=structured.input_sha256,
                structured_data=structured.structured_data,
                warnings=structured.warnings,
            )
            completed = await self._documents.complete_processing(document_id, token)
            if completed is None:
                raise DocumentStateConflictError(
                    f"document {document_id} ownership was lost during processing"
                )
        return result

    async def _run_structuring_stage(
        self, document_id: int, token: str, result: ExtractionResult
    ) -> _StructuredArtifact:
        """Run the automatic structuring stage over one fresh extraction.

        Segmentation and serialization are CPU-bound and synchronous, so they
        run in a worker thread exactly like the extractor; no database
        transaction is open while they execute. Any failure is recorded as a
        ``structuring_failed`` document failure (the already-persisted
        extraction artifact is preserved) and raised as
        :class:`ExtractionFailedError`.

        Returns the keyword arguments for
        :meth:`StructuredExtractionRepository.create` (deduplicated by the
        repository against earlier identical runs).
        """
        structurer = self._structurer
        if structurer is None:  # pragma: no cover - guarded by the caller
            raise RuntimeError("structuring stage requires an injected structurer")
        try:
            pages = pages_from_extraction(result)
            input_sha256 = compute_input_sha256(pages)
            dto = await asyncio.to_thread(structurer.structure, pages)
            return _StructuredArtifact(
                source_extraction_id=result.id,
                structurer_name=dto.structurer_name,
                structurer_version=dto.structurer_version,
                input_sha256=input_sha256,
                structured_data=structured_document_to_json(dto),
                warnings=structuring_warnings_to_json(dto.warnings),
            )
        except Exception as exc:
            await self._record_failure(
                document_id,
                token,
                ProcessingErrorCode.STRUCTURING_FAILED,
                "Document structuring failed.",
                cause=exc,
            )

    def _read_and_extract(self, checksum: str) -> ExtractedDocumentDTO:
        """Open the stored object and extract its content; runs in a thread.

        Synchronous by design: both the storage read and ``pypdf`` parsing
        are blocking operations. The stream is closed on every path and the
        PDF is read exactly once.
        """
        with self._storage.open_read(checksum) as stream:
            return self._extractor.extract(stream)

    async def _load_and_claim(self, document_id: int) -> tuple[str, str]:
        """Phase A: validate the document and claim ownership atomically.

        The status validation and the conditional token claim run in the
        same short transaction, so two concurrent attempts can never both
        own the document: the loser's claim UPDATE matches zero rows (its
        transaction waits for the winner's row lock under READ COMMITTED,
        then re-evaluates the ``processing_token IS NULL`` predicate).

        Returns ``(token, sha256_checksum)``; the transaction is closed
        before any blocking work happens.
        """
        token = uuid4().hex
        async with self._session.begin():
            document = await self._documents.get_by_id(document_id)
            if document is None:
                raise DocumentNotFoundError(f"document {document_id} does not exist")
            if document.status not in _PROCESSABLE_STATUSES:
                raise InvalidDocumentStatusError(
                    f"document {document_id} cannot be processed from status {document.status!r}"
                )
            claimed = await self._documents.acquire_processing(
                document_id, token, sorted(_PROCESSABLE_STATUSES)
            )
            if claimed is None:
                raise DocumentStateConflictError(
                    f"document {document_id} is already owned by another processing attempt"
                )
            return token, document.sha256_checksum

    async def _verify_external_ownership(self, document_id: int, token: str) -> str:
        """Phase A variant for externally claimed attempts (the worker).

        Verifies — in one short read transaction — that the document is in
        ``processing`` and carries exactly *token*. No claim UPDATE is
        issued: the worker already acquired ownership atomically, and a
        second claim here would let worker and service compete for the same
        attempt. A stale or mismatched token is rejected before any storage
        access; the caller's token is never cleared or replaced here.

        Returns the document's ``sha256_checksum``.
        """
        async with self._session.begin():
            document = await self._documents.get_by_id(document_id)
            if document is None:
                raise DocumentNotFoundError(f"document {document_id} does not exist")
            if document.status != DocumentStatus.PROCESSING.value:
                raise DocumentStateConflictError(
                    f"document {document_id} is not owned for processing (status {document.status!r})"
                )
            if document.processing_token != token:
                raise DocumentStateConflictError(
                    f"document {document_id} ownership token does not match the claimed attempt"
                )
            return document.sha256_checksum

    async def _handle_failure(self, document_id: int, token: str, exc: Exception) -> None:
        """Record a storage/extraction failure and raise the service error."""
        code, message = _classify_failure(exc)
        await self._record_failure(document_id, token, code, message, cause=exc)

    async def _record_failure(
        self,
        document_id: int,
        token: str,
        code: ProcessingErrorCode,
        message: str,
        *,
        cause: Exception,
    ) -> NoReturn:
        """Record a failure on the Document and raise :class:`ExtractionFailedError`.

        The failure state is written in its own short transaction guarded by
        the ownership token: an attempt whose ownership was replaced leaves
        the document untouched. When recording itself fails (e.g. the
        database is unavailable) the failure is *not* claimed as persisted:
        the original error still propagates with the recording failure
        attached as implicit exception context.
        """
        try:
            async with self._session.begin():
                updated = await self._documents.fail_processing(
                    document_id,
                    token,
                    error_code=str(code),
                    error_message=message,
                )
        except Exception:
            # Recording the failed status itself failed (e.g. the database is
            # unavailable). The failure is NOT claimed as persisted: the
            # original processing error propagates, and this recording failure
            # stays attached as its implicit ``__context__`` because the raise
            # happens while the recording exception is being handled.
            raise ExtractionFailedError(str(code), message) from cause
        if updated is None:
            # The token guard matched zero rows: ownership was stolen,
            # recovered (lease expiry) or replaced during processing. A stale
            # attempt must not persist a failed outcome either, so the run is
            # reported as an ownership conflict instead.
            raise DocumentStateConflictError(
                f"document {document_id} ownership was lost during processing"
            )
        raise ExtractionFailedError(str(code), message) from cause
