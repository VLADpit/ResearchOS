"""Visual Assets module (Tasks 07.4-V1/V2).

V1 (persistence foundations): ORM models for ``visual_extraction_runs`` and
``visual_assets`` plus their repositories.

V2 (embedded raster extraction): the ``pypdf``-based extractor, the Pillow
normalizer, resource limits and the synchronous extraction service. Extractor,
normalizer and service are infrastructure-free and ready for the future API
routes and worker (design ``docs/visual_assets_design.md`` §13 V3–V6: region
rendering, captioning, worker orchestration — not implemented yet).
"""

from .dto import (
    DiscoveredRasterImage,
    EmbeddedRasterExtractionDTO,
    NormalizedRasterImage,
    RasterWarningDTO,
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
from .limits import ExtractionLimits
from .models import (
    VisualAsset,
    VisualAssetMethod,
    VisualAssetType,
    VisualExtractionRun,
    VisualExtractionRunStatus,
)
from .normalizer import ImageNormalizer
from .repository import (
    VisualAssetInput,
    VisualAssetRepository,
    VisualExtractionRunInput,
    VisualExtractionRunRepository,
)
from .service import VisualExtractionOutcome, VisualExtractionService

__all__ = [
    "EXTRACTOR_NAME",
    "EXTRACTOR_VERSION",
    "AssetFailureCode",
    "DiscoveredRasterImage",
    "EmbeddedRasterExtractionDTO",
    "EmbeddedRasterExtractor",
    "ExtractionLimits",
    "ImageNormalizer",
    "NormalizedRasterImage",
    "RasterWarningDTO",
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
    "VisualRunConflictError",
    "VisualSourceExtractionMismatchError",
]
