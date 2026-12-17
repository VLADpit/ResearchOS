"""pypdfium2-based rendering of geometric region candidates (Task 07.4-V3).

Renders each :class:`RegionCandidate` to a deterministic canonical PNG crop
of the source PDF. Coordinate handling (the critical V3 contract):

- Candidate bboxes are in the pdfplumber system (PDF points, top-left origin,
  absolute within the MediaBox, rotation applied — see
  :class:`~researchos.documents.visuals.dto.RegionPageGeometry`).
- ``PdfPage.render(crop=...)`` in pypdfium2 cuts *margins* off the rendered
  bitmap **after** page rotation is applied (verified in the installed
  pypdfium2 5.15.2 source), and the rendered canvas equals the visible
  (CropBox, rotated) page size.
- Therefore the crop margins follow directly from the candidate bbox and the
  page cropbox, both already in the same (rotated, visible) space:
  ``left = x0 - cropbox.x0``, ``bottom = cropbox.bottom - y1``,
  ``right = cropbox.x1 - x1``, ``top = y0 - cropbox.top``.
  No hidden rotation or box conversion happens anywhere.

Resource safety: only the cropped bitmap is allocated (PDFium creates the
bitmap at the post-crop size), the DPI is bounded, expected output dimensions
are checked against the limits **before** rendering, every bitmap and document
handle is closed, and one broken region never aborts the others. There is no
reliable Python-level timeout for a native PDFium call, so per-region work is
bounded through these deterministic size bounds instead.
"""

import hashlib
import math
from io import BytesIO
from typing import BinaryIO, Sequence

import pypdfium2 as pdfium
from pypdfium2.version import PYPDFIUM_INFO

from ..extraction import PdfReadError
from .dto import RegionCandidate, RegionRenderOutcome, RenderedRegionDTO
from .exceptions import AssetFailureCode, VisualAssetError
from .limits import RegionExtractionLimits

#: Rendering engine identity persisted in the run engine_params snapshot.
RENDERER_NAME = "pypdfium2"

# Canonical output format for rendered regions (same decision as V2).
CANONICAL_MIME_TYPE = "image/png"
CANONICAL_EXTENSION = "png"

# Regions smaller than this (in points, after clamping to the cropbox) are
# rejected as invalid geometry rather than rendered into sub-pixel crops.
_MIN_REGION_PT = 1.0


def renderer_version() -> str:
    """pypdfium2 package version (frozen into the run engine params)."""
    return str(PYPDFIUM_INFO)


class RegionRenderer:
    """Renders region candidates of one PDF to deterministic PNG crops.

    Stateless; the caller owns the input stream (it is rewound to 0 before
    every use). PDFium is documented as not thread-safe: this renderer must
    be used from a single thread per document (the service guarantees it via
    one ``asyncio.to_thread`` call per run).
    """

    def __init__(self, limits: RegionExtractionLimits | None = None) -> None:
        self._limits = limits if limits is not None else RegionExtractionLimits()

    def render(
        self, content: BinaryIO, candidates: Sequence[RegionCandidate]
    ) -> list[RegionRenderOutcome]:
        """Render every candidate; results are returned in input order.

        Raises:
            PdfReadError: the rendering engine could not open the document
                (fatal, run-level).
        """
        content.seek(0)
        try:
            document = pdfium.PdfDocument(content)
        except Exception:
            # Untrusted-input boundary: map arbitrary PDFium failures to one
            # controlled engine error.
            raise PdfReadError("PDF content could not be rendered") from None
        outcomes: list[RegionRenderOutcome] = []
        try:
            for candidate in candidates:
                outcomes.append(self._render_candidate(document, candidate))
        finally:
            document.close()
        return outcomes

    def _render_candidate(
        self, document: pdfium.PdfDocument, candidate: RegionCandidate
    ) -> RegionRenderOutcome:
        """Render one candidate with strict per-region error isolation."""
        try:
            rendered = self._render_one(document, candidate)
        except VisualAssetError as exc:
            return RegionRenderOutcome(
                candidate=candidate, rendered=None, failure_code=exc.failure_code.value
            )
        except Exception:
            # Any other PDFium failure on one region stays a partial outcome.
            return RegionRenderOutcome(
                candidate=candidate,
                rendered=None,
                failure_code=AssetFailureCode.REGION_RENDER_FAILED.value,
            )
        return RegionRenderOutcome(candidate=candidate, rendered=rendered, failure_code=None)

    def _render_one(
        self, document: pdfium.PdfDocument, candidate: RegionCandidate
    ) -> RenderedRegionDTO:
        geometry = candidate.page_geometry
        x0, top, x1, bottom = candidate.bbox
        if not all(math.isfinite(value) for value in candidate.bbox):
            raise VisualAssetError(AssetFailureCode.REGION_BBOX_INVALID)
        if x1 <= x0 or bottom <= top:
            raise VisualAssetError(AssetFailureCode.REGION_BBOX_INVALID)
        if not 1 <= geometry.page_number <= len(document):
            raise VisualAssetError(AssetFailureCode.REGION_BBOX_INVALID)
        if self._limits.render_dpi > self._limits.max_dpi:
            raise VisualAssetError(AssetFailureCode.REGION_RENDER_LIMITS_EXCEEDED)

        page = document[geometry.page_number - 1]
        crop_x0, crop_top, crop_x1, crop_bottom = geometry.cropbox

        # Clamp the region into the visible crop area; coordinates are already
        # in the same rotated/visible space, so no rotation conversion applies.
        cx0 = max(x0, crop_x0)
        ctop = max(top, crop_top)
        cx1 = min(x1, crop_x1)
        cbottom = min(bottom, crop_bottom)
        if cx1 - cx0 < _MIN_REGION_PT or cbottom - ctop < _MIN_REGION_PT:
            raise VisualAssetError(AssetFailureCode.REGION_BBOX_INVALID)

        scale = self._limits.render_dpi / 72.0
        # Upper bound of any crop output at this scale: the full visible page.
        max_w = math.ceil(geometry.width * scale)
        max_h = math.ceil(geometry.height * scale)
        if max_w > self._limits.max_side_px or max_h > self._limits.max_side_px:
            raise VisualAssetError(AssetFailureCode.REGION_RENDER_LIMITS_EXCEEDED)
        if max_w * max_h > self._limits.max_pixels:
            raise VisualAssetError(AssetFailureCode.REGION_RENDER_LIMITS_EXCEEDED)

        # Crop margins in PDF canvas units (pre-scale): pypdfium2 applies them
        # on the bitmap level after rotation, in (left, bottom, right, top).
        margins = (cx0 - crop_x0, crop_bottom - cbottom, crop_x1 - cx1, ctop - crop_top)
        bitmap = page.render(scale=scale, crop=margins)
        try:
            image = bitmap.to_pil()
            width, height = image.size
            if width > self._limits.max_side_px or height > self._limits.max_side_px:
                raise VisualAssetError(AssetFailureCode.REGION_RENDER_LIMITS_EXCEEDED)
            if width * height > self._limits.max_pixels:
                raise VisualAssetError(AssetFailureCode.REGION_RENDER_LIMITS_EXCEEDED)
            rgb = image.convert("RGB")
            buffer = BytesIO()
            rgb.save(buffer, format="PNG")
            content_bytes = buffer.getvalue()
        finally:
            bitmap.close()

        if not content_bytes:
            raise VisualAssetError(AssetFailureCode.REGION_RENDER_FAILED)
        if len(content_bytes) > self._limits.max_png_bytes:
            raise VisualAssetError(AssetFailureCode.REGION_OUTPUT_TOO_LARGE)

        return RenderedRegionDTO(
            content=content_bytes,
            content_sha256=hashlib.sha256(content_bytes).hexdigest(),
            pixel_width=width,
            pixel_height=height,
            mime_type=CANONICAL_MIME_TYPE,
            extension=CANONICAL_EXTENSION,
        )


__all__ = [
    "CANONICAL_EXTENSION",
    "CANONICAL_MIME_TYPE",
    "RENDERER_NAME",
    "RegionRenderer",
    "renderer_version",
]
