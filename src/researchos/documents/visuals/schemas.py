"""Public API request/response schemas for the Visual Assets module.

These Pydantic models form the HTTP contract of the visual asset endpoints.
They are deliberately separate from ORM models: ``processing_token``,
``lease_expires_at``, ``error_message``, ``engine_params`` (+ its hash),
``input_sha256`` and ``storage_key`` are intentionally absent — worker
ownership data, internal snapshots and physical storage paths must never be
exposed, while ``error_code`` exposes only a stable, safe failure
classification (same convention as ``researchos.documents.schemas``).

Progress honesty: no fabricated completion percentage is ever returned —
clients see the real run ``status`` plus the persisted counters
(``asset_count``/``page_count``) and the stable warning entries (e.g. the
``region_run_stats`` funnel of a V3 run).

**Public bbox coordinate contract** (``VisualAssetResponse.bbox``, design
``docs/visual_assets_design.md`` §16.3.1): for ``rendered_region`` assets the
bbox is ``[x0, y0, x1, y1]`` in PDF points (1 pt = 1/72 inch), top-left
origin, y growing downward, in the page's **visible (rotated) orientation**
and absolute within the page's **MediaBox** (a bbox may extend beyond the
CropBox; rendering clamps it into the visible area, and the persisted bbox
is rounded to 2 decimals while rendering used full precision).
``page_rotation`` is the stored source page ``/Rotate`` value
(0/90/180/270) — metadata only, the bbox is already rotated and must not be
rotated again. The CropBox and the visible page size are **not persisted**:
they are deterministic functions of the stored PDF and are recovered from it
via the run's frozen ``engine_params`` recipe. For ``embedded_raster`` assets
``bbox`` is always ``null``: pypdf exposes no placement information and
coordinates are never fabricated.
"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .models import (
    AssetTypeSource,
    VisualAssetMethod,
    VisualAssetType,
    VisualExtractionRunStatus,
)


class VisualWarningResponse(BaseModel):
    """One stable warning entry of a run or asset (§4.2).

    Mirrors the persisted JSONB warning structure: stable codes only
    (e.g. ``image_read_failed``, ``sparse_region``, ``region_run_stats``),
    never raw parser text. Extra keys of informational entries (like the
    V3 funnel counters of ``region_run_stats``) are preserved.
    """

    model_config = ConfigDict(extra="allow")

    code: str
    page_number: int | None = None
    count: int | None = None


class VisualRunResponse(BaseModel):
    """One visual extraction run as returned by the public API.

    Exposes the run status, the frozen extractor identity
    (``extractor_name``/``extractor_version`` — how the extraction kind stays
    distinguishable), the real progress counters, ``attempts``, timestamps
    and ``error_code`` — a stable, safe failure classification only. Worker
    ownership data, raw error text, engine-param hashes and the
    ``input_sha256`` text-version binding are absent by construction.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    document_id: int
    source_extraction_id: int
    extractor_name: str
    extractor_version: str
    status: VisualExtractionRunStatus
    attempts: int
    page_count: int
    asset_count: int
    error_code: str | None = None
    warnings: list[VisualWarningResponse] = Field(default_factory=list)
    completed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class VisualEnqueueResponse(BaseModel):
    """Response envelope of the two visual-run enqueue endpoints.

    ``created`` is ``true`` exactly when this call inserted a new ``pending``
    run (HTTP 202); ``false`` when an identical active run was reused (HTTP
    200) — the §4.1 dedupe contract. The run is processed asynchronously by
    the persistent visual extraction worker.
    """

    run: VisualRunResponse
    created: bool


class VisualRunListResponse(BaseModel):
    """Run history of one document, newest first.

    Compact run summaries only; each item's ``id`` identifies a run for full
    retrieval via ``GET /api/v1/documents/{document_id}/visual-runs/{run_id}``.
    """

    items: list[VisualRunResponse]
    total: int


class VisualAssetResponse(BaseModel):
    """One immutable visual asset of a run.

    Carries the honest classification fields (V2/V3 never classify beyond
    ``unknown``/``default`` until captioning exists), the byte identity
    (``content_sha256``, size, pixel dimensions) and the coordinate fields
    under the public bbox contract documented in this module's docstring.
    ``storage_key`` is absent by construction; the bytes are reachable only
    through the asset content endpoint.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    run_id: int
    page_number: int
    ordinal: int
    method: VisualAssetMethod
    asset_type: VisualAssetType
    type_source: AssetTypeSource
    type_confidence: float | None = None
    bbox: list[float] | None = Field(
        default=None,
        description=(
            "[x0, y0, x1, y1] in PDF points, top-left origin, visible (rotated) "
            "page orientation, absolute within the MediaBox, rounded to 2 "
            "decimals; null when placement is unknown (embedded_raster) — see "
            "the module docstring for the full contract."
        ),
    )
    page_rotation: int | None = None
    pixel_width: int | None = None
    pixel_height: int | None = None
    mime_type: str
    file_size_bytes: int
    content_sha256: str
    source_xref: int | None = None
    caption_text: str | None = None
    caption_number: int | None = None
    caption_kind: str | None = None
    caption_confidence: float | None = None
    caption_position: str | None = None
    caption_provenance: dict[str, Any] | None = None
    group_key: str | None = None
    ambiguity_flags: list[str] = Field(default_factory=list)
    warnings: list[VisualWarningResponse] = Field(default_factory=list)
    created_at: datetime


class VisualAssetListResponse(BaseModel):
    """Pagination envelope for asset listings.

    Assets arrive in the deterministic reading order of §4.2
    (``page_number`` then ``ordinal`` ascending).
    """

    items: list[VisualAssetResponse]
    total: int
    page: int
    per_page: int
