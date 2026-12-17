"""Application service coordinating one visual extraction run.

Task 07.4-V2 scope: embedded raster extraction. Task 07.4-V6 added the two
integration entry points on top of the unchanged extraction algorithm:

- :meth:`VisualExtractionService.enqueue_extraction` — the API path: it
  validates the sources and race-safe enqueues a ``pending`` run **without
  claiming it**; the persistent worker
  (:class:`~researchos.documents.visuals.worker.VisualExtractionWorker`)
  claims and processes it asynchronously.
- :meth:`VisualExtractionService.process_claimed_run` — the worker path: it
  processes a run the worker already claimed with its ownership token.

:meth:`VisualExtractionService.run_extraction` keeps the historical
synchronous behaviour (enqueue + claim + process in one call) and is now
expressed through the same two phases.

Transaction discipline mirrors ``DocumentProcessingService``: no database
transaction stays open while blocking file I/O, PDF parsing or image
decoding happens.

- Phase A (short transaction): load the Document and the source ExtractionResult
  (validated to belong to the document), enqueue the run via race-safe
  ``create_or_reuse_active`` and (synchronous path only) atomically claim it
  with a unique ownership token. The transaction closes before any storage
  access.
- Phase B (no transaction, worker thread): open the stored PDF, discover
  images, normalize each one and store normalized payloads through the
  ``StorageAdapter`` — all inside one ``asyncio.to_thread`` call. Per-image
  failures become run-level warnings; only source/storage failures are fatal.
- Phase C (short transaction): insert the asset rows and complete the run
  (both token-guarded, committed together). A stale token matches zero rows
  and the whole phase rolls back.

Fatal failures (missing/corrupted stored object, invalid/encrypted/unreadable
PDF, storage backend errors) are recorded on the run with a stable error code
in their own token-guarded transaction and re-raised as
:class:`VisualExtractionFailedError`. Per-image failures never fail the run:
successfully normalized and stored assets are persisted even when other
images were skipped.

Re-running extraction never mutates previous results: a terminal run is
continued only by inserting a new run (§4.1), and content-addressed storage
makes identical normalized bytes idempotent.
"""

import asyncio
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from io import BytesIO
from typing import Any, NoReturn
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from researchos.core.config import get_settings
from researchos.documents.extraction import EncryptedPdfError, InvalidPdfError, PdfReadError
from researchos.documents.models import Document
from researchos.documents.repository import DocumentRepository, ExtractionResultRepository
from researchos.documents.storage import (
    ChecksumMismatchError,
    ObjectNotFoundError,
    StorageAdapter,
    StorageError,
)
from researchos.documents.structuring.serialization import compute_input_sha256
from researchos.documents.structuring.service import pages_from_extraction

from .dto import EmbeddedRasterExtractionDTO
from .exceptions import (
    RunErrorCode,
    VisualAssetError,
    VisualDocumentNotFoundError,
    VisualExtractionFailedError,
    VisualRunConflictError,
    VisualSourceExtractionMismatchError,
)
from .extractor import EXTRACTOR_NAME, EXTRACTOR_VERSION, EmbeddedRasterExtractor
from .limits import ExtractionLimits
from .models import AssetTypeSource, VisualAssetMethod, VisualAssetType
from .normalizer import ImageNormalizer
from .repository import (
    VisualAssetInput,
    VisualAssetRepository,
    VisualExtractionRunInput,
    VisualExtractionRunRepository,
)

# Run-level warning code emitted when the per-run asset budget is exhausted.
WARNING_ASSET_LIMIT_REACHED = "asset_limit_reached"

# Default ownership lease for the synchronous invocation. Generous because
# there is no concurrent worker racing for the same run; the token guard
# still protects every state mutation.
_DEFAULT_LEASE_DURATION = timedelta(minutes=10)


@dataclass(frozen=True, slots=True)
class VisualExtractionOutcome:
    """Typed result of one synchronous visual extraction run.

    ``created`` is True when this call inserted the run row (a fresh run),
    False when it reused and claimed an already enqueued active run.
    """

    run_id: int
    created: bool
    asset_count: int
    warnings: tuple[dict[str, Any], ...]


@dataclass(frozen=True, slots=True)
class VisualRunEnqueueOutcome:
    """Typed result of an API enqueue (Task 07.4-V6).

    ``created`` is True exactly when this call inserted a new ``pending``
    run; False when an identical active run was reused (the dedupe contract
    of §4.1). The run is never claimed here: the persistent worker owns the
    claim/lease lifecycle.
    """

    run_id: int
    created: bool


@dataclass(frozen=True, slots=True)
class ClaimedRunOutcome:
    """Typed result of one already-claimed run attempt (worker entry point).

    Returned by :meth:`VisualExtractionService.process_claimed_run` and its
    V3 counterpart; the funnel/statistics details of a V3 run stay inside
    :class:`RegionExtractionOutcome` for the synchronous path.
    """

    run_id: int
    asset_count: int
    warnings: tuple[dict[str, Any], ...]


@dataclass(frozen=True, slots=True)
class _ThreadWork:
    """Blocking-work result carried back from the worker thread."""

    assets: tuple[VisualAssetInput, ...]
    run_warnings: tuple[dict[str, Any], ...]


def _canonical_sha256(payload: dict[str, Any]) -> str:
    """Canonical SHA-256 of a JSON snapshot (sorted keys, compact separators).

    Same canonicalization discipline as ``compute_input_sha256``: the digest
    is a dedupe key member and must never change silently.
    """
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _classify_failure(exc: BaseException) -> tuple[RunErrorCode, str]:
    """Map a source/storage failure to a stable code and a generic message.

    Upstream exception text may contain internal details (paths, parser
    internals) and is never persisted in ``error_message``.
    """
    if isinstance(exc, ObjectNotFoundError):
        return RunErrorCode.STORAGE_OBJECT_MISSING, "Stored document object is missing."
    if isinstance(exc, ChecksumMismatchError):
        return (
            RunErrorCode.STORAGE_CHECKSUM_MISMATCH,
            "Stored document failed checksum verification.",
        )
    if isinstance(exc, StorageError):
        return RunErrorCode.STORAGE_ERROR, "Document storage backend error."
    if isinstance(exc, EncryptedPdfError):
        return RunErrorCode.PDF_ENCRYPTED, "Document PDF is encrypted."
    if isinstance(exc, InvalidPdfError):
        return RunErrorCode.PDF_INVALID, "Document content is not a valid PDF."
    if isinstance(exc, PdfReadError):
        return RunErrorCode.PDF_READ_FAILED, "Document PDF could not be parsed."
    return (
        RunErrorCode.VISUAL_EXTRACTION_UNEXPECTED,
        "Unexpected visual extraction failure.",
    )


class VisualExtractionService:
    """Coordinates run lifecycle, extraction, normalization, storage and persistence.

    Dependencies (session, storage adapter) are injected; extractor, normalizer
    and limits are optional for tests/di. The service owns transaction
    boundaries and never commits partial state.
    """

    def __init__(
        self,
        session: AsyncSession,
        storage: StorageAdapter,
        *,
        extractor: EmbeddedRasterExtractor | None = None,
        normalizer: ImageNormalizer | None = None,
        limits: ExtractionLimits | None = None,
        lease_duration: timedelta = _DEFAULT_LEASE_DURATION,
    ) -> None:
        self._session = session
        self._storage = storage
        self._extractor = extractor if extractor is not None else EmbeddedRasterExtractor()
        self._limits = (
            limits if limits is not None else ExtractionLimits.from_settings(get_settings())
        )
        self._normalizer = normalizer if normalizer is not None else ImageNormalizer(self._limits)
        self._lease_duration = lease_duration
        self._documents = DocumentRepository(session)
        self._extraction_results = ExtractionResultRepository(session)
        self._runs = VisualExtractionRunRepository(session)
        self._assets = VisualAssetRepository(session)

    async def run_extraction(
        self, document_id: int, source_extraction_id: int
    ) -> VisualExtractionOutcome:
        """Run one full synchronous embedded-raster extraction for a document.

        Args:
            document_id: Target document primary key.
            source_extraction_id: The text-layer extraction artifact the run is
                bound to (§4.1); must belong to *document_id*.

        Returns:
            :class:`VisualExtractionOutcome` with the run id, whether this call
            created the run, the persisted asset count and run-level warnings.

        Raises:
            VisualDocumentNotFoundError: no document with *document_id*.
            VisualSourceExtractionMismatchError: the source extraction does not
                exist or belongs to another document.
            VisualRunConflictError: the run could not be claimed (an active run
                is owned by another attempt) or ownership was lost mid-run.
            VisualExtractionFailedError: fatal source/storage failure; the
                ``failed`` status and stable error fields were recorded.
        """
        token = uuid4().hex
        run_id, created, checksum = await self._enqueue_and_claim(
            document_id, source_extraction_id, token
        )

        outcome = await self._process_claimed(run_id, token, checksum)
        return VisualExtractionOutcome(
            run_id=run_id,
            created=created,
            asset_count=outcome.asset_count,
            warnings=outcome.warnings,
        )

    async def enqueue_extraction(
        self, document_id: int, source_extraction_id: int
    ) -> VisualRunEnqueueOutcome:
        """API entry point (Task 07.4-V6): enqueue a ``pending`` run without claiming.

        Validates the document/extraction scope and race-safe enqueues the
        run through ``create_or_reuse_active``: identical parameters reuse
        the existing active run (the §4.1 dedupe contract). The persistent
        worker claims and processes the run asynchronously; nothing blocking
        happens inside this call.

        Raises:
            VisualDocumentNotFoundError: no document with *document_id*.
            VisualSourceExtractionMismatchError: the source extraction does
                not exist or belongs to another document.
        """
        async with self._session.begin():
            run_input, _document = await self._validated_run_input(
                document_id, source_extraction_id
            )
            run, created = await self._runs.create_or_reuse_active(run_input)
            return VisualRunEnqueueOutcome(run_id=run.id, created=created)

    async def process_claimed_run(self, run_id: int, token: str) -> ClaimedRunOutcome:
        """Worker entry point (Task 07.4-V6): process an already-claimed run.

        Expects the run to be ``processing`` and owned by *token* (claimed
        via :meth:`VisualExtractionRunRepository.claim_run`). The blocking
        phase runs in a worker thread with no open transaction; asset
        insertion and ``complete_run`` form one token-guarded transaction, so
        an attempt whose lease was lost or whose token was replaced persists
        nothing.

        Raises:
            VisualDocumentNotFoundError: the run or its document vanished.
            VisualRunConflictError: ownership was lost during the attempt.
            VisualExtractionFailedError: fatal source/storage failure; the
                ``failed`` status and stable error fields were recorded.
        """
        checksum = await self._load_document_checksum(run_id)
        return await self._process_claimed(run_id, token, checksum)

    async def _load_document_checksum(self, run_id: int) -> str:
        """Resolve the run's stored PDF checksum in one short read transaction."""
        async with self._session.begin():
            run = await self._runs.get_by_id(run_id)
            if run is None:
                raise VisualDocumentNotFoundError(f"visual run {run_id} does not exist")
            document = await self._documents.get_by_id(run.document_id)
            if document is None:
                raise VisualDocumentNotFoundError(
                    f"document {run.document_id} of visual run {run_id} does not exist"
                )
            return document.sha256_checksum

    async def _validated_run_input(
        self, document_id: int, source_extraction_id: int
    ) -> tuple[VisualExtractionRunInput, Document]:
        """Phase A validation shared by enqueue and enqueue-and-claim paths.

        Must run inside the caller's transaction. Returns the run input plus
        the owning document (its checksum is the Phase B storage identity).
        """
        document = await self._documents.get_by_id(document_id)
        if document is None:
            raise VisualDocumentNotFoundError(f"document {document_id} does not exist")
        extraction = await self._extraction_results.get_by_id_and_document_id(
            document_id, source_extraction_id
        )
        if extraction is None:
            raise VisualSourceExtractionMismatchError(
                f"extraction {source_extraction_id} does not belong to document {document_id}"
            )
        limits_params = self._limits.to_engine_params()
        run_input = VisualExtractionRunInput(
            document_id=document_id,
            source_extraction_id=source_extraction_id,
            extractor_name=EXTRACTOR_NAME,
            extractor_version=EXTRACTOR_VERSION,
            input_sha256=compute_input_sha256(pages_from_extraction(extraction)),
            engine_params_sha256=_canonical_sha256(limits_params),
            page_count=extraction.page_count,
            engine_params=limits_params,
        )
        return run_input, document

    async def _process_claimed(self, run_id: int, token: str, checksum: str) -> ClaimedRunOutcome:
        """Phases B+C for an already-claimed run (shared by both entry points)."""
        try:
            work = await asyncio.to_thread(self._discover_normalize_store, checksum)
        except Exception as exc:
            await self._record_fatal_failure(run_id, token, exc)

        async with self._session.begin():
            await self._assets.insert_assets(run_id, work.assets)
            completed = await self._runs.complete_run(
                run_id,
                token,
                asset_count=len(work.assets),
                warnings=list(work.run_warnings),
            )
            if completed is None:
                # Stale attempt: ownership was stolen or replaced during the
                # blocking phase; both writes roll back together.
                raise VisualRunConflictError(
                    f"visual run {run_id} ownership was lost during extraction"
                )

        return ClaimedRunOutcome(
            run_id=run_id,
            asset_count=len(work.assets),
            warnings=work.run_warnings,
        )

    async def _enqueue_and_claim(
        self, document_id: int, source_extraction_id: int, token: str
    ) -> tuple[int, bool, str]:
        """Phase A: load sources, enqueue the run and claim ownership atomically.

        Returns ``(run_id, created, document_checksum)``; the transaction is
        closed before any blocking work happens.
        """
        async with self._session.begin():
            run_input, document = await self._validated_run_input(document_id, source_extraction_id)
            run, created = await self._runs.create_or_reuse_active(run_input)
            claimed = await self._runs.claim_run(
                run.id,
                token,
                datetime.now(timezone.utc) + self._lease_duration,
            )
            if claimed is None:
                raise VisualRunConflictError(f"visual run {run.id} is owned by another attempt")
            return run.id, created, document.sha256_checksum

    def _discover_normalize_store(self, checksum: str) -> _ThreadWork:
        """Phase B: discover, normalize and store every image; runs in a thread.

        Synchronous by design: storage reads, pypdf parsing and Pillow
        decoding are blocking. The PDF stream is closed on every path.
        Per-image failures (``VisualAssetError``) become run-level warnings;
        storage failures propagate as fatal.
        """
        with self._storage.open_read(checksum) as stream:
            discovery: EmbeddedRasterExtractionDTO = self._extractor.extract(stream)

        run_warnings: list[dict[str, Any]] = [warning.to_json() for warning in discovery.warnings]
        assets: list[VisualAssetInput] = []
        ordinals_by_page: dict[int, int] = {}
        limit_reached = False

        for image in discovery.images:
            if len(assets) >= self._limits.max_assets_per_run:
                limit_reached = True
                break
            try:
                normalized = self._normalizer.normalize(image.data)
            except VisualAssetError as exc:
                run_warnings.append(
                    {"code": exc.failure_code.value, "page_number": image.page_number, "count": 1}
                )
                continue

            storage_key = self._storage.save(
                normalized.content_sha256,
                BytesIO(normalized.content),
                extension=normalized.extension,
            )
            page_number = image.page_number
            ordinal = ordinals_by_page.get(page_number, 0)
            ordinals_by_page[page_number] = ordinal + 1
            assets.append(
                VisualAssetInput(
                    page_number=page_number,
                    ordinal=ordinal,
                    method=VisualAssetMethod.EMBEDDED_RASTER.value,
                    # No classifier exists in V2: every asset is honestly
                    # ``unknown`` with source ``default`` — never fabricated.
                    asset_type=VisualAssetType.UNKNOWN.value,
                    type_source=AssetTypeSource.DEFAULT.value,
                    mime_type=normalized.mime_type,
                    file_size_bytes=len(normalized.content),
                    content_sha256=normalized.content_sha256,
                    storage_key=storage_key,
                    pixel_width=normalized.pixel_width,
                    pixel_height=normalized.pixel_height,
                    source_xref=image.source_xref,
                    warnings=[{"code": code, "count": 1} for code in normalized.warnings],
                )
            )

        if limit_reached:
            run_warnings.append({"code": WARNING_ASSET_LIMIT_REACHED, "count": 1})

        return _ThreadWork(assets=tuple(assets), run_warnings=tuple(run_warnings))

    async def _record_fatal_failure(self, run_id: int, token: str, exc: BaseException) -> NoReturn:
        """Record a stable failed outcome on the run and raise the service error.

        When recording itself fails (e.g. the database is unavailable) the
        original error still propagates with the recording failure attached as
        implicit context — the failure is never claimed as persisted falsely.
        """
        code, message = _classify_failure(exc)
        try:
            async with self._session.begin():
                failed = await self._runs.fail_run(run_id, token, str(code), message)
        except Exception:
            raise VisualExtractionFailedError(code, message) from exc
        if failed is None:
            # Ownership was stolen or replaced: a stale attempt must not
            # persist a failed outcome either.
            raise VisualRunConflictError(
                f"visual run {run_id} ownership was lost during extraction"
            )
        raise VisualExtractionFailedError(code, message) from exc


__all__ = [
    "ClaimedRunOutcome",
    "VisualExtractionOutcome",
    "VisualExtractionService",
    "VisualRunEnqueueOutcome",
]
