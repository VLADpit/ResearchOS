"""Visual Assets module (Tasks 07.4-V1/V2/V3/V6).

V1 (persistence foundations): ORM models for ``visual_extraction_runs`` and
``visual_assets`` plus their repositories.

V2 (embedded raster extraction): the ``pypdf``-based extractor, the Pillow
normalizer, resource limits and the synchronous extraction service.

V3 (geometric region rendering): the pdfplumber-based ``RegionDetector``, the
pypdfium2-based ``RegionRenderer`` and the synchronous ``RegionExtractionService``
persisting ``rendered_region`` assets with exact bboxes and provenance.

V6 (worker + API): the persistent PostgreSQL-backed ``VisualExtractionWorker``
(claim/lease/heartbeat/fencing/recovery, dispatching V2 and V3 runs by their
frozen extractor identity), the API enqueue/query services and the HTTP
routes of ``router.py``.

Extractor, normalizer, detector, renderer and services are infrastructure-free
and shared by the synchronous and worker invocation paths (design
``docs/visual_assets_design.md`` §13: captioning (V4), tables (V5), Reader
integration (V7) and the visual benchmark (V8) are not implemented yet).
"""

from .dto import (
    DiscoveredRasterImage,
    EmbeddedRasterExtractionDTO,
    NormalizedRasterImage,
    RasterWarningDTO,
    RegionCandidate,
    RegionDetectionDTO,
    RegionDetectionStats,
    RegionPageGeometry,
    RegionRenderOutcome,
    RenderedRegionDTO,
)
from .exceptions import (
    AssetFailureCode,
    RunErrorCode,
    VisualAssetError,
    VisualDocumentNotFoundError,
    VisualExtractionError,
    VisualExtractionFailedError,
    VisualRunConflictError,
    VisualSourceExtractionMismatchError,
)
from .extractor import EXTRACTOR_NAME, EXTRACTOR_VERSION, EmbeddedRasterExtractor
from .limits import ExtractionLimits, RegionExtractionLimits
from .models import (
    VisualAsset,
    VisualAssetMethod,
    VisualAssetType,
    VisualExtractionRun,
    VisualExtractionRunStatus,
)
from .normalizer import ImageNormalizer
from .query_service import VisualQueryService
from .region_detector import REGION_EXTRACTOR_NAME, REGION_EXTRACTOR_VERSION, RegionDetector
from .region_renderer import RENDERER_NAME, RegionRenderer
from .region_service import RegionExtractionOutcome, RegionExtractionService
from .repository import (
    VisualAssetInput,
    VisualAssetRepository,
    VisualExtractionRunInput,
    VisualExtractionRunRepository,
)
from .service import (
    ClaimedRunOutcome,
    VisualExtractionOutcome,
    VisualExtractionService,
    VisualRunEnqueueOutcome,
)
from .worker import RETRYABLE_VISUAL_ERROR_CODES, VisualExtractionWorker

__all__ = [
    "EXTRACTOR_NAME",
    "EXTRACTOR_VERSION",
    "REGION_EXTRACTOR_NAME",
    "REGION_EXTRACTOR_VERSION",
    "RENDERER_NAME",
    "RETRYABLE_VISUAL_ERROR_CODES",
    "AssetFailureCode",
    "ClaimedRunOutcome",
    "DiscoveredRasterImage",
    "EmbeddedRasterExtractionDTO",
    "EmbeddedRasterExtractor",
    "ExtractionLimits",
    "ImageNormalizer",
    "NormalizedRasterImage",
    "RasterWarningDTO",
    "RegionCandidate",
    "RegionDetectionDTO",
    "RegionDetectionStats",
    "RegionExtractionOutcome",
    "RegionExtractionService",
    "RegionExtractionLimits",
    "RegionDetector",
    "RegionPageGeometry",
    "RegionRenderOutcome",
    "RegionRenderer",
    "RenderedRegionDTO",
    "RunErrorCode",
    "VisualAsset",
    "VisualAssetError",
    "VisualAssetInput",
    "VisualAssetMethod",
    "VisualAssetRepository",
    "VisualAssetType",
    "VisualDocumentNotFoundError",
    "VisualExtractionError",
    "VisualExtractionFailedError",
    "VisualExtractionOutcome",
    "VisualExtractionRun",
    "VisualExtractionRunInput",
    "VisualExtractionRunRepository",
    "VisualExtractionRunStatus",
    "VisualExtractionService",
    "VisualExtractionWorker",
    "VisualQueryService",
    "VisualRunConflictError",
    "VisualRunEnqueueOutcome",
    "VisualSourceExtractionMismatchError",
]
