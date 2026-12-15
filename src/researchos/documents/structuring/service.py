"""Application service coordinating one structural segmentation run.

:class:`StructuringService` ties together existing abstractions —
:class:`~researchos.documents.models.ExtractionResult` lookup, the
:class:`~researchos.documents.structuring.base.DocumentStructurer`
segmentation contract and
:class:`~researchos.documents.structuring.repository.StructuredExtractionRepository`
persistence — without duplicating any of their logic. It is independent of
FastAPI and never creates sessions itself.

The workflow is explicitly phased so that no database transaction stays open
while segmentation runs (mirroring
:class:`~researchos.documents.processing.service.DocumentProcessingService`):

- Phase A (short read transaction): load the source ExtractionResult, verify
  its owning document still exists and convert ``ExtractionResult.pages``
  into validated :class:`~researchos.documents.structuring.dto.SourcePageDTO`
  objects. The transaction is closed before segmentation starts.
- Phase B (no transaction): run the structurer via ``asyncio.to_thread``
  (segmentation is synchronous CPU-bound work) and hash the canonical input
  pages with ``compute_input_sha256``.
- Phase C (no database work): render the DTO with
  ``structured_document_to_json`` and the warnings with
  ``structuring_warnings_to_json`` (each into its own JSONB column).
- Phase D (short write transaction): insert the artifact through the
  repository. The repository deduplicates on
  ``(source_extraction_id, structurer_name, structurer_version,
  input_sha256)``, so a repeated identical run returns the existing record
  with ``inserted=False``.

The service never touches ``Document.status``, ``processing_token``, lease
fields or ``ExtractionResult`` rows: structuring is a pure append operation
over already-persisted extraction artifacts, and the owning paper stays
reachable through ``Document.paper_id``.
"""

import asyncio
from collections.abc import Mapping
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from researchos.documents.models import ExtractionResult, StructuredExtraction
from researchos.documents.repository import DocumentRepository, ExtractionResultRepository

from .base import DocumentStructurer
from .dto import SourcePageDTO, StructuredDocumentDTO
from .exceptions import (
    ExtractionResultNotFoundError,
    InvalidExtractionPagesError,
    StructuringError,
    StructuringRunError,
    StructuringSerializationError,
)
from .repository import StructuredExtractionRepository
from .serialization import (
    compute_input_sha256,
    structured_document_to_json,
    structuring_warnings_to_json,
)


def pages_from_extraction(extraction: ExtractionResult) -> list[SourcePageDTO]:
    """Convert stored ``ExtractionResult.pages`` JSON rows into source DTOs.

    Public contract shared with the processing service, which feeds the same
    validated page conversion into its automatic structuring stage.

    Each row must carry an ``int`` page number (booleans rejected) and a
    ``str`` text; anything else means the stored artifact is malformed and is
    rejected as a controlled domain error. Offending values are never echoed
    into the message because page text is untrusted input. An empty page list
    is valid input: the structurer emits an ``empty_document`` warning.
    """
    pages: list[SourcePageDTO] = []
    for index, row in enumerate(extraction.pages):
        if not isinstance(row, Mapping):
            raise InvalidExtractionPagesError(
                f"extraction result {extraction.id} has a malformed page entry at index {index}"
            )
        page_number = row.get("page_number")
        text = row.get("text")
        if (
            isinstance(page_number, bool)
            or not isinstance(page_number, int)
            or not isinstance(text, str)
        ):
            raise InvalidExtractionPagesError(
                f"extraction result {extraction.id} has invalid page fields at index {index}"
            )
        pages.append(SourcePageDTO(page_number=page_number, text=text))
    return pages


class StructuringService:
    """Coordinates segmentation and artifact persistence for one run.

    The session and the structurer are injected; the
    :class:`StructuredExtractionRepository` is constructed internally
    following the project convention
    (:class:`~researchos.papers.service.PaperService`,
    :class:`~researchos.documents.processing.service.DocumentProcessingService`).
    The service owns transaction boundaries and never commits partial state;
    the repository stays transaction-agnostic as always.

    Note: like :meth:`PaperService.search_papers`, this service starts
    explicit transactions with ``session.begin()`` around its database work,
    which requires the session to be free of an already-open transaction
    (SQLAlchemy autobegin).
    """

    def __init__(self, session: AsyncSession, structurer: DocumentStructurer) -> None:
        self._session = session
        self._structurer = structurer
        self._documents = DocumentRepository(session)
        self._extractions = ExtractionResultRepository(session)
        self._structured = StructuredExtractionRepository(session)

    async def structure_extraction(
        self,
        source_extraction_id: int,
        *,
        document_id: int | None = None,
    ) -> tuple[StructuredExtraction, bool]:
        """Structure one extraction result and persist its artifact.

        Args:
            source_extraction_id: Primary key of the source
                :class:`~researchos.documents.models.ExtractionResult`.
            document_id: Optional owning-document scope. When supplied, an
                extraction not owned by that document is rejected with
                :class:`ExtractionResultNotFoundError`. The scoped check runs
                inside the service's own Phase A transaction so API callers
                never need a separate read that would autobegin a transaction
                before this method calls ``session.begin()``.

        Returns:
            The persisted
            :class:`~researchos.documents.models.StructuredExtraction` record
            and ``True`` when this call inserted it, ``False`` when an earlier
            identical run (same structurer name/version and input hash)
            already produced the record.

        Raises:
            ExtractionResultNotFoundError: no extraction result with
                *source_extraction_id* exists, it is not owned by
                *document_id* (when supplied), or its document chain is
                broken.
            InvalidExtractionPagesError: the stored ``pages`` rows cannot be
                converted into source pages.
            StructuringRunError: segmentation or serialization failed; the
                original exception stays attached as context and its message
                is never re-raised verbatim.
        """
        pages = await self._load_source_pages(source_extraction_id, document_id)
        input_sha256 = compute_input_sha256(pages)

        dto = await self._run_structurer(pages)
        structured_data, warnings = self._serialize(dto)

        async with self._session.begin():
            record, inserted = await self._structured.create(
                source_extraction_id=source_extraction_id,
                structurer_name=dto.structurer_name,
                structurer_version=dto.structurer_version,
                input_sha256=input_sha256,
                structured_data=structured_data,
                warnings=warnings,
            )
        return record, inserted

    async def _load_source_pages(
        self, source_extraction_id: int, document_id: int | None = None
    ) -> list[SourcePageDTO]:
        """Phase A: load and validate the source artifact in a short transaction.

        Loads the source :class:`ExtractionResult`, optionally enforces the
        owning-document scope, verifies the owning document still exists (the
        paper is reachable through ``Document.paper_id`` and is not needed
        here). Reads and validation run in one short transaction that is
        closed before segmentation.
        """
        async with self._session.begin():
            extraction = await self._session.get(ExtractionResult, source_extraction_id)
            if extraction is None:
                raise ExtractionResultNotFoundError(
                    f"extraction result {source_extraction_id} does not exist"
                )
            if document_id is not None and extraction.document_id != document_id:
                # The extraction exists but belongs to another document: the
                # caller must not learn which document owns it.
                raise ExtractionResultNotFoundError(
                    f"extraction result {source_extraction_id} is not available "
                    f"for the requested document"
                )
            document = await self._documents.get_by_id(extraction.document_id)
            if document is None:
                # Unreachable under the RESTRICT foreign key, but a broken
                # chain must fail as a controlled error, never leak internals.
                raise ExtractionResultNotFoundError(
                    f"extraction result {source_extraction_id} has no owning document"
                )
            return pages_from_extraction(extraction)

    async def _run_structurer(self, pages: list[SourcePageDTO]) -> StructuredDocumentDTO:
        """Phase B: run the segmenter outside any database transaction.

        Segmentation is synchronous CPU-bound work, so it runs in a worker
        thread exactly like the processing service runs its extractor; no
        transaction is open while it executes.
        """
        try:
            return await asyncio.to_thread(self._structurer.structure, pages)
        except StructuringError as exc:
            raise StructuringRunError("document segmentation failed") from exc

    def _serialize(self, dto: StructuredDocumentDTO) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Phase C: render the DTO into its dedicated JSONB column payloads."""
        try:
            return (
                structured_document_to_json(dto),
                structuring_warnings_to_json(dto.warnings),
            )
        except StructuringSerializationError as exc:
            raise StructuringRunError("structuring result could not be serialized") from exc

    # -----------------------------------------------------------------------
    # Read-side accessors (used by the API layer)
    #
    # Thin, read-only delegations to the append-only repository so the API
    # routers never touch repositories directly (same rule as
    # ``DocumentService.list_documents``). All of them are scoped to a
    # document: an artifact of another document is never returned.
    # -----------------------------------------------------------------------

    async def list_for_document(
        self, document_id: int, page: int = 1, per_page: int = 20
    ) -> tuple[list[StructuredExtraction], int]:
        """Return one page of a document's artifacts plus the total count.

        Delegates to :meth:`StructuredExtractionRepository.list_by_document`
        (deterministic ``created_at DESC, id DESC`` ordering). Read-only; no
        transaction is committed.
        """
        return await self._structured.list_by_document(document_id, page=page, per_page=per_page)

    async def get_latest_for_document(self, document_id: int) -> StructuredExtraction | None:
        """Return the newest artifact of one document, or ``None``.

        Read-only delegation to
        :meth:`StructuredExtractionRepository.get_latest_by_document` (joined
        through ``extraction_results``, so the document scope is enforced).
        """
        return await self._structured.get_latest_by_document(document_id)

    async def get_for_document(
        self, document_id: int, structured_extraction_id: int
    ) -> StructuredExtraction | None:
        """Return one artifact scoped to its document, or ``None``.

        The artifact is loaded by primary key and then verified against the
        document: its source extraction must belong to *document_id*. An
        artifact of another document is therefore never returned through the
        wrong document id. Read-only.
        """
        record = await self._structured.get_by_id(structured_extraction_id)
        if record is None:
            return None
        source = await self._extractions.get_by_id_and_document_id(
            document_id, record.source_extraction_id
        )
        return record if source is not None else None
