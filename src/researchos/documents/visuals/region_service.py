"""Application service coordinating one synchronous region extraction run.

Task 07.4-V3 scope: geometric region detection (pdfplumber) + region rendering
(pypdfium2) persisted as ``rendered_region`` assets. This is a **separate
service** from :class:`~researchos.documents.visuals.service.
VisualExtractionService` (which stays the V2 embedded-raster pipeline
untouched): a run has exactly one extractor identity and one engine-params
snapshot, and V2/V3 runs must never share a dedupe key or asset semantics.
The "both extraction kinds" mode is therefore expressed as two independent
runs (one ``embedded_raster``, one ``rendered_region``) over the same source
extraction — the existing model supports that natively.

Task 07.4-V6 added the integration entry points on top of the unchanged
algorithms: :meth:`RegionExtractionService.enqueue_region_extraction` (API
enqueue without claiming) and
:meth:`RegionExtractionService.process_claimed_run` (worker entry for an
already-claimed run); :meth:`run_region_extraction` keeps its historical
synchronous behaviour through the same phases.

Transaction discipline is identical to the V2 service:

- Phase A (short transaction): validate sources, enqueue the run via
  race-safe ``create_or_reuse_active`` and claim it with a unique token.
- Phase B (no transaction, worker thread): open the stored PDF once; run
  geometric detection, then render and store every candidate PNG through the
  ``StorageAdapter``. Per-region failures become run warnings; only
  source/storage/renderer-open failures are fatal.
- Phase C (short transaction): insert asset rows, complete the run and record
  run-level stats/warnings (token-guarded, committed together).

Fatal failures map to stable :class:`RunErrorCode` values (the classification
helpers are shared with the V2 service). Per-region failures never fail the
run. Re-running never mutates previous results (append-only §4.1).
"""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from io import BytesIO
from typing import Any, NoReturn
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from researchos.core.config import get_settings
from researchos.documents.models import Document
from researchos.documents.repository import DocumentRepository, ExtractionResultRepository
from researchos.documents.storage import StorageAdapter
from researchos.documents.structuring.serialization import compute_input_sha256
from researchos.documents.structuring.service import pages_from_extraction

from . import service as _v2_service
from .dto import RegionDetectionDTO, RegionDetectionStats
from .exceptions import (
    VisualDocumentNotFoundError,
    VisualExtractionFailedError,
    VisualRunConflictError,
    VisualSourceExtractionMismatchError,
)
from .limits import RegionExtractionLimits
from .models import AssetTypeSource, VisualAssetMethod, VisualAssetType
from .region_detector import REGION_EXTRACTOR_NAME, REGION_EXTRACTOR_VERSION, RegionDetector
from .region_renderer import RENDERER_NAME, RegionRenderer, renderer_version
from .repository import (
    VisualAssetInput,
    VisualAssetRepository,
    VisualExtractionRunInput,
    VisualExtractionRunRepository,
)

# Run-level informational entry: the candidate/render funnel of one run, so
# the persisted run records found/filtered/rendered/failed counts (§7 task).
WARNING_RUN_STATS = "region_run_stats"

# Default ownership lease for the synchronous invocation (shared value with
# the V2 service; there is no concurrent worker racing for the same run yet).
_DEFAULT_LEASE_DURATION = _v2_service._DEFAULT_LEASE_DURATION


@dataclass(frozen=True, slots=True)
class RegionExtractionOutcome:
    """Typed result of one synchronous region extraction run.

    ``created`` is True when this call inserted the run row, False when it
    reused and claimed an already enqueued active run. The funnel counters
    mirror the persisted ``region_run_stats`` warning entry.
    """

    run_id: int
    created: bool
    asset_count: int
    candidates_found: int
    candidates_filtered: int
    render_failures: int
    warnings: tuple[dict[str, Any], ...]


@dataclass(frozen=True, slots=True)
class _RegionThreadWork:
    """Blocking-work result carried back from the worker thread."""

    assets: tuple[VisualAssetInput, ...]
    run_warnings: tuple[dict[str, Any], ...]
    stats: RegionDetectionStats
    render_failures: int


def _engine_params(limits: RegionExtractionLimits) -> dict[str, Any]:
    """Frozen output-affecting snapshot of a region run.

    Combines the detection/rendering limits with the engine identities and
    library versions, so any stored run records exactly the recipe its assets
    were produced under (design §16 provenance).
    """
    return {
        "limits": limits.to_engine_params(),
        "detector": {"name": REGION_EXTRACTOR_NAME, "version": REGION_EXTRACTOR_VERSION},
        "renderer": {
            "name": RENDERER_NAME,
            "version": renderer_version(),
            "dpi": limits.render_dpi,
        },
    }


class RegionExtractionService:
    """Coordinates run lifecycle, region detection, rendering, storage, persistence.

    Dependencies (session, storage adapter) are injected; detector, renderer
    and limits are optional for tests/di. The service owns transaction
    boundaries and never commits partial state.
    """

    def __init__(
        self,
        session: AsyncSession,
        storage: StorageAdapter,
        *,
        detector: RegionDetector | None = None,
        renderer: RegionRenderer | None = None,
        limits: RegionExtractionLimits | None = None,
        lease_duration: timedelta = _DEFAULT_LEASE_DURATION,
    ) -> None:
        self._session = session
        self._storage = storage
        self._detector = detector if detector is not None else RegionDetector()
        self._limits = (
            limits if limits is not None else RegionExtractionLimits.from_settings(get_settings())
        )
        self._renderer = renderer if renderer is not None else RegionRenderer(self._limits)
        self._lease_duration = lease_duration
        self._documents = DocumentRepository(session)
        self._extraction_results = ExtractionResultRepository(session)
        self._runs = VisualExtractionRunRepository(session)
        self._assets = VisualAssetRepository(session)

    async def run_region_extraction(
        self, document_id: int, source_extraction_id: int
    ) -> RegionExtractionOutcome:
        """Run one full synchronous region extraction for a document.

        Args:
            document_id: Target document primary key.
            source_extraction_id: The text-layer extraction artifact the run is
                bound to (§4.1); must belong to *document_id*.

        Raises:
            VisualDocumentNotFoundError: no document with *document_id*.
            VisualSourceExtractionMismatchError: the source extraction does not
                exist or belongs to another document.
            VisualRunConflictError: the run could not be claimed or ownership
                was lost mid-run.
            VisualExtractionFailedError: fatal source/storage/renderer failure;
                the ``failed`` status and stable error fields were recorded.
        """
        token = uuid4().hex
        run_id, created, checksum = await self._enqueue_and_claim(
            document_id, source_extraction_id, token
        )
        work = await self._process_claimed_work(run_id, token, checksum)
        return RegionExtractionOutcome(
            run_id=run_id,
            created=created,
            asset_count=len(work.assets),
            candidates_found=work.stats.candidates_found,
            candidates_filtered=work.stats.candidates_filtered,
            render_failures=work.render_failures,
            warnings=work.run_warnings,
        )

    async def enqueue_region_extraction(
        self, document_id: int, source_extraction_id: int
    ) -> _v2_service.VisualRunEnqueueOutcome:
        """API entry point (Task 07.4-V6): enqueue a ``pending`` region run.

        Validates the document/extraction scope and race-safe enqueues the
        run without claiming it: the persistent worker claims and processes
        it asynchronously. Identical parameters reuse the existing active run
        (the §4.1 dedupe contract).
        """
        async with self._session.begin():
            run_input, _document = await self._validated_region_run_input(
                document_id, source_extraction_id
            )
            run, created = await self._runs.create_or_reuse_active(run_input)
            return _v2_service.VisualRunEnqueueOutcome(run_id=run.id, created=created)

    async def process_claimed_run(self, run_id: int, token: str) -> _v2_service.ClaimedRunOutcome:
        """Worker entry point (Task 07.4-V6): process an already-claimed region run.

        Expects the run to be ``processing`` and owned by *token*; the
        blocking detection/rendering phase runs in a worker thread with no
        open transaction and Phase C is token-guarded, so a stale attempt
        persists nothing.
        """
        checksum = await self._load_document_checksum(run_id)
        work = await self._process_claimed_work(run_id, token, checksum)
        return _v2_service.ClaimedRunOutcome(
            run_id=run_id,
            asset_count=len(work.assets),
            warnings=work.run_warnings,
        )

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

    async def _validated_region_run_input(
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
        engine_params = _engine_params(self._limits)
        run_input = VisualExtractionRunInput(
            document_id=document_id,
            source_extraction_id=source_extraction_id,
            extractor_name=REGION_EXTRACTOR_NAME,
            extractor_version=REGION_EXTRACTOR_VERSION,
            input_sha256=compute_input_sha256(pages_from_extraction(extraction)),
            engine_params_sha256=_v2_service._canonical_sha256(engine_params),
            page_count=extraction.page_count,
            engine_params=engine_params,
        )
        return run_input, document

    async def _process_claimed_work(
        self, run_id: int, token: str, checksum: str
    ) -> _RegionThreadWork:
        """Phases B+C for an already-claimed run (shared by both entry points)."""
        try:
            work = await asyncio.to_thread(self._detect_render_store, checksum)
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
                raise VisualRunConflictError(
                    f"visual run {run_id} ownership was lost during region extraction"
                )
        return work

    async def _enqueue_and_claim(
        self, document_id: int, source_extraction_id: int, token: str
    ) -> tuple[int, bool, str]:
        """Phase A: load sources, enqueue the run and claim ownership atomically."""
        async with self._session.begin():
            run_input, document = await self._validated_region_run_input(
                document_id, source_extraction_id
            )
            run, created = await self._runs.create_or_reuse_active(run_input)
            claimed = await self._runs.claim_run(
                run.id,
                token,
                datetime.now(timezone.utc) + self._lease_duration,
            )
            if claimed is None:
                raise VisualRunConflictError(f"visual run {run.id} is owned by another attempt")
            return run.id, created, document.sha256_checksum

    def _detect_render_store(self, checksum: str) -> _RegionThreadWork:
        """Phase B: detect, render and store every candidate; runs in a thread.

        Synchronous by design: storage reads, pdfplumber analysis and PDFium
        rendering are blocking and single-threaded (PDFium is not
        thread-safe). The PDF stream is opened once and rewound between the
        two engines. Per-region failures become run warnings; storage and
        renderer-open failures propagate as fatal.
        """
        with self._storage.open_read(checksum) as stream:
            detection: RegionDetectionDTO = self._detector.detect(stream)
            outcomes = self._renderer.render(stream, detection.candidates)

        run_warnings: list[dict[str, Any]] = [warning.to_json() for warning in detection.warnings]
        assets: list[VisualAssetInput] = []
        ordinals_by_page: dict[int, int] = {}
        render_failures = 0

        for outcome in outcomes:
            if outcome.failure_code is not None or outcome.rendered is None:
                render_failures += 1
                run_warnings.append(
                    {
                        "code": outcome.failure_code or "region_render_failed",
                        "page_number": outcome.candidate.page_number,
                        "count": 1,
                    }
                )
                continue
            rendered = outcome.rendered
            storage_key = self._storage.save(
                rendered.content_sha256,
                BytesIO(rendered.content),
                extension=rendered.extension,
            )
            candidate = outcome.candidate
            page_number = candidate.page_number
            ordinal = ordinals_by_page.get(page_number, 0)
            ordinals_by_page[page_number] = ordinal + 1
            asset_warnings: list[dict[str, Any]] = [
                {"code": code, "count": 1} for code in candidate.warnings
            ]
            assets.append(
                VisualAssetInput(
                    page_number=page_number,
                    ordinal=ordinal,
                    method=VisualAssetMethod.RENDERED_REGION.value,
                    # No classifier exists in V3: every asset is honestly
                    # ``unknown`` with source ``default`` — never fabricated.
                    asset_type=VisualAssetType.UNKNOWN.value,
                    type_source=AssetTypeSource.DEFAULT.value,
                    mime_type=rendered.mime_type,
                    file_size_bytes=len(rendered.content),
                    content_sha256=rendered.content_sha256,
                    storage_key=storage_key,
                    bbox=[round(value, 2) for value in candidate.bbox],
                    page_rotation=candidate.page_geometry.rotation,
                    pixel_width=rendered.pixel_width,
                    pixel_height=rendered.pixel_height,
                    warnings=asset_warnings,
                )
            )

        run_warnings.append(
            {
                "code": WARNING_RUN_STATS,
                "candidates_found": detection.stats.candidates_found,
                "candidates_filtered": detection.stats.candidates_filtered,
                "regions_rendered": len(assets),
                "render_failures": render_failures,
            }
        )
        return _RegionThreadWork(
            assets=tuple(assets),
            run_warnings=tuple(run_warnings),
            stats=detection.stats,
            render_failures=render_failures,
        )

    async def _record_fatal_failure(self, run_id: int, token: str, exc: BaseException) -> NoReturn:
        """Record a stable failed outcome on the run and raise the service error."""
        code, message = _v2_service._classify_failure(exc)
        try:
            async with self._session.begin():
                failed = await self._runs.fail_run(run_id, token, str(code), message)
        except Exception:
            raise VisualExtractionFailedError(code, message) from exc
        if failed is None:
            raise VisualRunConflictError(
                f"visual run {run_id} ownership was lost during region extraction"
            )
        raise VisualExtractionFailedError(code, message) from exc


__all__ = [
    "WARNING_RUN_STATS",
    "RegionExtractionOutcome",
    "RegionExtractionService",
]
