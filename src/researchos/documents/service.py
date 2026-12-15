"""Application service layer for document ingestion.

The service coordinates upload validation, streaming checksum computation,
physical file storage and Document persistence. It is independent of
FastAPI: validation failures raise typed service exceptions and mapping to
HTTP status codes is the API layer's responsibility.

Sequence per upload: verify the referenced paper exists (short read
transaction), validate and spool the incoming stream (bounded memory),
compute SHA-256 incrementally, store the physical object through
the :class:`~researchos.documents.storage.base.StorageAdapter`, then open
one explicit database transaction that atomically creates the Document,
marks a new row as ``pending`` and commits. No database transaction is
open while reading the upload or writing the physical file.

``upload`` opens explicit transactions with ``session.begin()`` and
therefore requires a session that is free of an already-open transaction
(per-request session lifecycle). In particular, the router must not run its
own paper-existence read before calling ``upload``: such a SELECT would
autobegin a transaction on the shared request session and the service's
``session.begin()`` would raise ``InvalidRequestError``. The existence
check therefore lives inside the service's own first (read) transaction.
"""

import asyncio
import hashlib
import tempfile
from typing import BinaryIO, cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.documents.models import (
    Document,
    DocumentOrigin,
    DocumentStatus,
    ExtractionResult,
)
from researchos.documents.repository import DocumentRepository, ExtractionResultRepository
from researchos.documents.storage.base import StorageAdapter, build_storage_key
from researchos.papers.models import Paper

_MAX_FILE_SIZE_BYTES = 50 * 1024 * 1024
_SPOOL_MEMORY_LIMIT_BYTES = 1024 * 1024
_COPY_CHUNK_SIZE = 64 * 1024
_PDF_SIGNATURE = b"%PDF-"
_SIGNATURE_SCAN_BYTES = 1024
_MAX_FILENAME_LENGTH = 255
_PDF_MIME_TYPE = "application/pdf"


class DocumentServiceError(ValueError):
    """Base class for document ingestion service errors.

    Deliberately not a FastAPI exception: mapping to HTTP status codes is
    the API layer's responsibility.
    """


class InvalidDocumentError(DocumentServiceError):
    """Raised for unusable uploads: empty files or empty filenames."""


class FileTooLargeError(DocumentServiceError):
    """Raised when the upload exceeds the maximum allowed size."""


class UnsupportedFileTypeError(DocumentServiceError):
    """Raised when the content does not carry a PDF signature."""


class DuplicateDocumentError(DocumentServiceError):
    """Raised when the same file is already attached to the same paper."""


class PaperNotFoundError(DocumentServiceError):
    """Raised when an upload references a paper that does not exist locally.

    The API layer maps it to HTTP 404; keeping it a service-level error
    preserves the FastAPI-free service boundary.
    """


class DocumentNotFoundError(DocumentServiceError):
    """Raised when reprocessing references a document that does not exist."""


class DocumentNotReprocessableError(DocumentServiceError):
    """Raised when a document cannot be requeued for manual reprocessing.

    Only unowned ``failed`` documents can be requeued; anything else (an
    already-pending, in-flight or successfully completed document) is
    rejected so reprocessing stays explicit and race-free.
    """


class DocumentService:
    """Coordinates upload validation, storage and :class:`DocumentRepository`.

    The service receives an :class:`AsyncSession` (typically per request via
    FastAPI dependency injection) and a storage adapter; it owns write
    transaction boundaries and never creates sessions itself.
    """

    def __init__(self, session: AsyncSession, storage: StorageAdapter) -> None:
        self._session = session
        self._storage = storage
        self._repository = DocumentRepository(session)
        self._extractions = ExtractionResultRepository(session)

    async def upload(
        self,
        *,
        paper_id: int,
        original_filename: str,
        mime_type: str | None,
        content: BinaryIO,
        origin: DocumentOrigin | str = DocumentOrigin.MANUAL_UPLOAD,
        source_url: str | None = None,
    ) -> Document:
        """Validate, store and persist an uploaded PDF for one paper.

        The client-provided ``mime_type`` is informational only: the
        persisted MIME value is always ``application/pdf`` because the file
        content itself is signature-validated. The original filename is
        sanitized for metadata only and never influences the physical
        storage path. ``origin``/``source_url`` record safe provenance
        metadata (manual upload vs Open Access fetch); a ``source_url`` is
        only meaningful for the ``open_access`` origin.

        Returns:
            The persisted Document with ``pending`` status.

        Raises:
            PaperNotFoundError: no local paper carries ``paper_id``.
            InvalidDocumentError: empty upload or empty sanitized filename.
            FileTooLargeError: upload exceeds 50 MiB (enforced while
                copying, not after).
            UnsupportedFileTypeError: no ``%PDF-`` signature within the
                first 1024 bytes.
            DuplicateDocumentError: ``(paper_id, sha256_checksum)`` already
                exists; the existing record is left untouched.
        """
        # The paper existence check runs before any storage write so a
        # missing paper never leaves an orphan physical object behind, and
        # its 404 keeps precedence over upload-level validation (matching
        # the previous router-level check order).
        await self._ensure_paper_exists(paper_id)
        filename = self._sanitize_filename(original_filename)
        # All synchronous file work (reading the upload, spooling, hashing,
        # signature validation and the physical storage write) runs in a
        # worker thread so the event loop stays responsive. The database
        # transaction opens only afterwards, inside this event loop.
        checksum, file_size = await asyncio.to_thread(self._store_upload, content)

        storage_key = build_storage_key(checksum)
        async with self._session.begin():
            document, inserted = await self._repository.create(
                paper_id=paper_id,
                original_filename=filename,
                mime_type=_PDF_MIME_TYPE,
                file_size_bytes=file_size,
                sha256_checksum=checksum,
                storage_key=storage_key,
                origin=origin,
                source_url=source_url,
            )
            if not inserted:
                raise DuplicateDocumentError(
                    f"a document with this checksum is already attached to paper {paper_id}"
                )
            pending = await self._repository.update_status(document.id, DocumentStatus.PENDING)
        if pending is None:
            raise RuntimeError(f"document {document.id} vanished right after creation")
        return pending

    async def _ensure_paper_exists(self, paper_id: int) -> None:
        """Verify the referenced paper exists inside a short read transaction.

        The check runs inside its own ``session.begin()`` block so the block
        closes (commits) before the write transaction opens. Reading via the
        session's autobegin instead would leave a transaction open on the
        shared request session, and the subsequent ``session.begin()`` in
        :meth:`upload` would raise ``InvalidRequestError``.

        Raises:
            PaperNotFoundError: no local paper carries *paper_id*.
        """
        async with self._session.begin():
            exists = await self._session.scalar(select(Paper.id).where(Paper.id == paper_id))
        if exists is None:
            raise PaperNotFoundError(f"paper {paper_id} does not exist")

    def _store_upload(self, content: BinaryIO) -> tuple[str, int]:
        """Validate, spool and store the upload; runs inside a worker thread.

        Synchronous by design: every operation here is blocking file I/O
        (reading the incoming stream, hashing, signature scanning and the
        storage write) and must not run on the event loop. The spool is
        closed on every success and failure path.

        Returns:
            ``(checksum, file_size)`` of the stored object.

        Raises:
            InvalidDocumentError / FileTooLargeError / UnsupportedFileTypeError:
                on validation failure.
            StorageError: if the physical storage write fails; the spool is
                still cleaned up and the stored object (if any) is kept.
        """
        spool = tempfile.SpooledTemporaryFile(max_size=_SPOOL_MEMORY_LIMIT_BYTES)
        try:
            total_size = 0
            digest = hashlib.sha256()
            while True:
                chunk = content.read(_COPY_CHUNK_SIZE)
                if not chunk:
                    break
                total_size += len(chunk)
                if total_size > _MAX_FILE_SIZE_BYTES:
                    raise FileTooLargeError(
                        f"uploaded file exceeds the {_MAX_FILE_SIZE_BYTES} byte limit"
                    )
                digest.update(chunk)
                spool.write(chunk)
            if total_size == 0:
                raise InvalidDocumentError("uploaded file is empty")

            spool.seek(0)
            header = spool.read(_SIGNATURE_SCAN_BYTES)
            if _PDF_SIGNATURE not in header:
                raise UnsupportedFileTypeError("content does not contain a PDF signature")
            spool.seek(0)
            self._storage.save(digest.hexdigest(), cast(BinaryIO, spool))
            return digest.hexdigest(), total_size
        finally:
            # The spool (and any spilled temp file) is closed on every path.
            spool.close()

    @staticmethod
    def _sanitize_filename(original_filename: str) -> str:
        """Normalize a client filename for metadata-only persistence.

        Directory components are stripped (POSIX and Windows separators),
        the name is trimmed, and values longer than the database column
        limit are truncated from the front so the file extension survives.
        The result never reaches the filesystem as a path.
        """
        name = original_filename.replace("\\", "/").rsplit("/", 1)[-1].strip()
        if not name:
            raise InvalidDocumentError("filename must not be empty")
        if len(name) > _MAX_FILENAME_LENGTH:
            name = name[-_MAX_FILENAME_LENGTH:]
        return name

    async def list_documents(
        self, paper_id: int, page: int = 1, per_page: int = 20
    ) -> tuple[list[Document], int]:
        """Return one page of a paper's documents plus the total count.

        Thin delegation to :meth:`DocumentRepository.list_by_paper`; the
        router must not touch the repository directly. Read-only.
        """
        return await self._repository.list_by_paper(paper_id, page=page, per_page=per_page)

    async def get_document(self, document_id: int) -> Document | None:
        """Return one document by primary key, or ``None``. Pure lookup."""
        return await self._repository.get_by_id(document_id)

    async def get_latest_extraction(self, document_id: int) -> ExtractionResult | None:
        """Return the newest successful extraction artifact, or ``None``.

        Read-only delegation to :meth:`ExtractionResultRepository.get_latest_by_document_id`.
        A ``None`` result means no successful extraction exists **yet**; it does
        not depend on the document's current ``status`` (a ``failed`` latest
        attempt never hides earlier successful results).
        """
        return await self._extractions.get_latest_by_document_id(document_id)

    async def list_extractions(self, document_id: int) -> list[ExtractionResult]:
        """Return all successful extraction runs of one document, newest first.

        Read-only delegation to :meth:`ExtractionResultRepository.list_by_document_id`.
        Includes runs produced before later failed attempts.
        """
        return await self._extractions.list_by_document_id(document_id)

    async def get_extraction(self, document_id: int, extraction_id: int) -> ExtractionResult | None:
        """Return one extraction artifact scoped to its document, or ``None``.

        The document-id predicate guarantees an artifact of another document is
        never returned through the wrong document id.
        """
        return await self._extractions.get_by_id_and_document_id(document_id, extraction_id)

    async def reprocess(self, document_id: int) -> Document:
        """Requeue a failed document for user-initiated reprocessing.

        One short write transaction performs the atomic ``failed`` ->
        ``pending`` transition (guarded by status and the absence of an
        ownership token), so a concurrent worker claim or a double reprocess
        request loses the race instead of duplicating work. The attempt
        budget and the previous error fields are preserved for visibility.

        Raises:
            DocumentNotFoundError: no document with *document_id* exists.
            DocumentNotReprocessableError: the document is not an unowned
                ``failed`` document (already queued, in flight, completed or
                owned by an active attempt).
        """
        async with self._session.begin():
            document = await self._repository.get_by_id(document_id)
            if document is None:
                raise DocumentNotFoundError(f"document {document_id} does not exist")
            requeued = await self._repository.requeue_failed_document(document_id)
            if requeued is None:
                raise DocumentNotReprocessableError(
                    f"document {document_id} cannot be reprocessed from status {document.status!r}"
                )
        return requeued
