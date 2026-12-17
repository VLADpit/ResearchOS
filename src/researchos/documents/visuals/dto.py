"""Provider-independent DTOs for embedded raster extraction (Task 07.4-V2).

Frozen, stdlib-only dataclasses form the extractor → normalizer → service
boundary. No ORM types, no FastAPI and no filesystem paths cross it, exactly
like the text-layer extraction DTOs.

Honesty constraints inherited from the pypdf capability audit
(``docs/visual_assets_design.md`` §1.5):

- there is **no placement information**: no bbox or coordinates are ever
  produced or fabricated;
- one discovered object is *not* guaranteed to be one physical placement:
  ``page_number``/``ordinal`` describe the discovered object, not a drawn
  rectangle.
"""

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class DiscoveredRasterImage:
    """One raster image object discovered in a PDF (per discovery, not placement).

    Attributes:
        page_number: 1-based page where the object was first discovered.
        data: Raw image payload bytes as delivered by pypdf. Untrusted input;
            the real format is only known after decoding (never from ``name``).
        source_xref: PDF object id number (``indirect_reference.idnum``) when
            the object identity is reliably known, else ``None``. A dedupe
            hint only — pypdf gives no per-placement identity.
        is_inline: True for inline images (no XObject identity at all).
    """

    page_number: int
    data: bytes
    source_xref: int | None
    is_inline: bool


@dataclass(frozen=True, slots=True)
class RasterWarningDTO:
    """One discovery-level warning with a stable code.

    ``count`` aggregates repeated identical warnings (e.g. several skipped
    non-displayed images on one page) into a single entry.
    """

    code: str
    page_number: int | None = None
    count: int = 1

    def to_json(self) -> dict[str, Any]:
        """Render a JSON-safe warning entry for the run ``warnings`` JSONB."""
        entry: dict[str, Any] = {"code": self.code, "count": self.count}
        if self.page_number is not None:
            entry["page_number"] = self.page_number
        return entry


@dataclass(frozen=True, slots=True)
class EmbeddedRasterExtractionDTO:
    """Complete discovery outcome for one PDF document.

    ``images`` holds one entry per *unique* discovered object (XObject
    identity dedupe already applied); ``warnings`` lists stable discovery
    codes. Partial per-item failures never empty the whole outcome.
    """

    images: tuple[DiscoveredRasterImage, ...]
    warnings: tuple[RasterWarningDTO, ...]


@dataclass(frozen=True, slots=True)
class NormalizedRasterImage:
    """One successfully normalized raster image ready for storage.

    The canonical storage format is PNG: lossless (no quality degradation),
    alpha-preserving and universally supported. ``extension`` always matches
    the actual encoded bytes, so the storage key suffix is truthful.
    """

    content: bytes
    content_sha256: str
    pixel_width: int
    pixel_height: int
    mime_type: str
    extension: str
    warnings: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# Task 07.4-V3: geometric region detection and rendering DTOs.
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RegionPageGeometry:
    """Coordinate-system metadata of the page a region candidate belongs to.

    All values are in the pdfplumber coordinate system: PDF points (1 pt =
    1/72 inch), top-left origin, coordinates absolute within the page's
    MediaBox and **already rotated** into the page's visible orientation
    (verified against pdfplumber 0.11.11: ``page.rects``/``page.cropbox`` on a
    ``/Rotate 90`` page report rotated dimensions and rotated coordinates).

    Attributes:
        page_number: 1-based page number (backend-wide convention).
        cropbox: ``(x0, top, x1, bottom)`` of the visible crop area in the
            same coordinate system; equals the MediaBox extent when no
            explicit CropBox is set.
        rotation: stored page rotation (0/90/180/270).
        width: visible (post-crop, post-rotation) page width in points.
        height: visible (post-crop, post-rotation) page height in points.
    """

    page_number: int
    cropbox: tuple[float, float, float, float]
    rotation: int
    width: float
    height: float


@dataclass(frozen=True, slots=True)
class RegionCandidate:
    """One candidate visual region discovered by geometric analysis (V3).

    A candidate is **not** an assertion that the region is a figure: no
    semantic classification exists in V3. ``bbox`` is
    ``(x0, top, x1, bottom)`` in the pdfplumber system documented on
    :class:`RegionPageGeometry` — never mixed with renderer coordinates.
    """

    page_number: int
    bbox: tuple[float, float, float, float]
    width: float
    height: float
    area: float
    detection_method: str
    geometry_sources: tuple[str, ...]
    algorithm_id: str
    object_count: int
    page_geometry: RegionPageGeometry
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RegionDetectionStats:
    """Candidate funnel counts of one detection pass.

    ``candidates_found`` counts every cluster formed before filtering;
    ``candidates_filtered`` how many clusters were dropped; ``candidates_kept``
    how many candidates are returned.
    """

    candidates_found: int
    candidates_filtered: int
    candidates_kept: int


@dataclass(frozen=True, slots=True)
class RegionDetectionDTO:
    """Complete geometric detection outcome for one PDF document.

    ``candidates`` are deterministically ordered by (page, top, x0, x1,
    bottom). Partial per-page failures never abort the whole document: they
    surface as stable warning codes.
    """

    candidates: tuple[RegionCandidate, ...]
    warnings: tuple[RasterWarningDTO, ...]
    stats: RegionDetectionStats


@dataclass(frozen=True, slots=True)
class RenderedRegionDTO:
    """One successfully rendered region ready for storage (canonical PNG).

    ``content`` is the deterministic PNG encoding of the rendered crop; the
    checksum identifies the exact bytes stored through the ``StorageAdapter``.
    """

    content: bytes
    content_sha256: str
    pixel_width: int
    pixel_height: int
    mime_type: str
    extension: str


@dataclass(frozen=True, slots=True)
class RegionRenderOutcome:
    """Per-candidate rendering result: success payload or a stable failure.

    Exactly one of ``rendered`` / ``failure_code`` is set; a failed region is
    always a partial outcome and never aborts the remaining regions.
    """

    candidate: RegionCandidate
    rendered: RenderedRegionDTO | None
    failure_code: str | None
