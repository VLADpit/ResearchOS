"""Geometric region detection via pdfplumber (Task 07.4-V3).

Synchronous, stateless detector: it accepts a binary PDF stream, runs a
deterministic heuristic clustering over the page's geometric objects
(``rects``, ``lines``, ``curves``, ``images``) and returns
:class:`RegionCandidate` values with exact pdfplumber coordinates.

Algorithm (documented, deterministic, heuristic):

1. Per page, collect every geometric object with its bbox and source kind;
   degenerate (zero/negative extent) objects are dropped; thin objects
   spanning nearly the whole page (header/footer rules, borders) are treated
   as page decoration and skipped.
2. Objects are sorted by ``(top, x0)`` and grouped by single-pass greedy
   agglomeration: an object joins the first existing cluster whose bbox
   expanded by ``cluster_gap_pt`` intersects it, otherwise it starts a new
   cluster. The merge is transitive along the sorted order, so nearby
   lines/curves/rects of one drawing become one candidate region.
3. Each cluster becomes one candidate; individual line/rect/curve objects are
   never candidates on their own.
4. Candidates are filtered: too small, page-filling, text-dominant (chars
   coverage above the threshold), duplicates of already kept candidates
   (overlap ratio), and clusters whose geometry matches an embedded image
   (already covered by the V2 embedded-raster extractor).
5. Page/run candidate budgets stop keeping new candidates with stable
   warnings instead of unbounded work.

Honesty constraints:

- A candidate is a *candidate*: no semantic claim (plot/diagram/chart/...) is
  made anywhere in this module.
- Coordinates are pdfplumber-native (PDF points, top-left origin, absolute
  within the MediaBox, rotation applied); they are never converted to
  renderer space here.
- When the heuristic cannot reliably separate a figure from decorative
  graphics, the candidate is kept with warnings rather than presented with
  false precision.

PDF-opening failures reuse the ``documents.extraction`` engine errors so
classification stays uniform with the text-layer and embedded-raster
pipelines.
"""

from io import BufferedReader
from typing import Any, BinaryIO, cast

import pdfplumber
from pdfminer.pdfdocument import PDFPasswordIncorrect
from pdfplumber.page import Page
from pdfplumber.pdf import PDF

from ..extraction import EncryptedPdfError, InvalidPdfError, PdfReadError
from .dto import (
    RasterWarningDTO,
    RegionCandidate,
    RegionDetectionDTO,
    RegionDetectionStats,
    RegionPageGeometry,
)
from .limits import RegionExtractionLimits

#: Engine identity persisted in ``visual_extraction_runs`` for V3 region runs.
REGION_EXTRACTOR_NAME = "pdfplumber-regions"
REGION_EXTRACTOR_VERSION = "0.3.0"

#: Detection method values recorded on every candidate.
METHOD_RECT_CONTOUR = "rect_contour"
METHOD_LINE_CURVE_CLUSTER = "line_curve_cluster"
METHOD_IMAGE_GEOMETRY = "image_geometry"
METHOD_MIXED = "mixed"

#: Stable warning codes emitted by the detector.
WARNING_PAGE_ANALYSIS_FAILED = "page_analysis_failed"
WARNING_PAGE_LIMIT_REACHED = "region_page_limit_reached"
WARNING_OBJECT_LIMIT_REACHED = "region_object_limit_reached"
WARNING_PAGE_DECORATION_SKIPPED = "page_decoration_skipped"
WARNING_REGION_TOO_SMALL = "region_too_small"
WARNING_REGION_PAGE_FILLING = "region_page_filling"
WARNING_REGION_TEXT_DOMINANT = "region_text_dominant"
WARNING_EMBEDDED_IMAGE_SKIPPED = "embedded_image_region_skipped"
WARNING_REGION_CONTAINS_EMBEDDED_IMAGE = "region_contains_embedded_image"
WARNING_DUPLICATE_REGION_MERGED = "duplicate_region_merged"
WARNING_PAGE_CANDIDATE_LIMIT = "page_candidate_limit_reached"
WARNING_CANDIDATE_LIMIT_REACHED = "candidate_limit_reached"
WARNING_SPARSE_REGION = "sparse_region"

# Geometry source kinds recorded on candidates.
SOURCE_RECT = "rect"
SOURCE_LINE = "line"
SOURCE_CURVE = "curve"
SOURCE_IMAGE = "image"

# A single-member non-image cluster is kept but flagged: one lone rect or
# line is weak evidence for a visual region.
_SPARSE_OBJECT_COUNT = 2

# IoU above which a candidate's geometry is considered the same placement as
# an embedded image (V2 already extracts the image bytes there).
_EMBEDDED_IMAGE_IOU = 0.9

BBox = tuple[float, float, float, float]


def _bbox_of(obj: dict[str, Any]) -> BBox:
    """Extract ``(x0, top, x1, bottom)`` from a pdfplumber layout object."""
    return (float(obj["x0"]), float(obj["top"]), float(obj["x1"]), float(obj["bottom"]))


def _intersection_area(a: BBox, b: BBox) -> float:
    """Area of the intersection of two bboxes (0 when they do not overlap)."""
    width = min(a[2], b[2]) - max(a[0], b[0])
    height = min(a[3], b[3]) - max(a[1], b[1])
    if width <= 0 or height <= 0:
        return 0.0
    return width * height


def _detection_method(sources: set[str]) -> str:
    """Derive the detection method label from a cluster's geometry sources."""
    if sources == {SOURCE_IMAGE}:
        return METHOD_IMAGE_GEOMETRY
    non_image = sources - {SOURCE_IMAGE}
    if non_image == {SOURCE_RECT}:
        return METHOD_RECT_CONTOUR
    if non_image <= {SOURCE_LINE, SOURCE_CURVE}:
        return METHOD_LINE_CURVE_CLUSTER
    return METHOD_MIXED


class _Cluster:
    """Mutable accumulator of one agglomeration cluster (internal)."""

    __slots__ = ("bbox", "sources", "object_count")

    def __init__(self, bbox: BBox, source: str) -> None:
        self.bbox = bbox
        self.sources: set[str] = {source}
        self.object_count = 1

    def expanded_by_gap(self, gap: float) -> BBox:
        """Return the cluster bbox expanded on every side by ``gap``."""
        x0, top, x1, bottom = self.bbox
        return (x0 - gap, top - gap, x1 + gap, bottom + gap)

    def merge(self, bbox: BBox, source: str) -> None:
        self.bbox = (
            min(self.bbox[0], bbox[0]),
            min(self.bbox[1], bbox[1]),
            max(self.bbox[2], bbox[2]),
            max(self.bbox[3], bbox[3]),
        )
        self.sources.add(source)
        self.object_count += 1


class _MergedRegion:
    """Mutable accumulation of one kept candidate plus absorbed duplicates.

    A cluster whose bbox heavily overlaps an already kept candidate is the
    same region seen twice (containment is the extreme case): instead of
    dropping it — which would lose the geometry evidence of nested drawing
    elements — its bbox, sources and object count are merged into the keeper.
    """

    __slots__ = ("bbox", "sources", "object_count", "warnings", "algorithm_id", "page_geometry")

    def __init__(self, candidate: RegionCandidate) -> None:
        self.bbox = candidate.bbox
        self.sources: set[str] = set(candidate.geometry_sources)
        self.object_count = candidate.object_count
        self.warnings: list[str] = list(candidate.warnings)
        self.algorithm_id = candidate.algorithm_id
        self.page_geometry = candidate.page_geometry

    def overlaps(self, other: RegionCandidate, threshold: float) -> bool:
        """True when *other* mostly lies inside this region."""
        other_area = max((other.bbox[2] - other.bbox[0]) * (other.bbox[3] - other.bbox[1]), 1e-9)
        return _intersection_area(other.bbox, self.bbox) / other_area >= threshold

    def absorb(self, other: RegionCandidate) -> None:
        self.bbox = (
            min(self.bbox[0], other.bbox[0]),
            min(self.bbox[1], other.bbox[1]),
            max(self.bbox[2], other.bbox[2]),
            max(self.bbox[3], other.bbox[3]),
        )
        self.sources.update(other.geometry_sources)
        self.object_count += other.object_count
        for warning in other.warnings:
            if warning not in self.warnings:
                self.warnings.append(warning)

    def to_candidate(self) -> RegionCandidate:
        width = self.bbox[2] - self.bbox[0]
        height = self.bbox[3] - self.bbox[1]
        # The sparse-evidence flag depends on the FINAL merged object count:
        # a lone rect/line is weak evidence, absorbed clusters are not.
        warnings = list(self.warnings)
        if self.object_count < _SPARSE_OBJECT_COUNT and SOURCE_IMAGE not in self.sources:
            warnings.append(WARNING_SPARSE_REGION)
        return RegionCandidate(
            page_number=self.page_geometry.page_number,
            bbox=self.bbox,
            width=width,
            height=height,
            area=width * height,
            detection_method=_detection_method(self.sources),
            geometry_sources=tuple(sorted(self.sources)),
            algorithm_id=self.algorithm_id,
            object_count=self.object_count,
            page_geometry=self.page_geometry,
            warnings=tuple(warnings),
        )


class RegionDetector:
    """Detects candidate visual regions of a PDF via pdfplumber geometry.

    Stateless; every call is independent and bounded by the injected
    :class:`RegionExtractionLimits`. The caller owns the input stream.
    """

    def __init__(self, limits: RegionExtractionLimits | None = None) -> None:
        self._limits = limits if limits is not None else RegionExtractionLimits()
        self._algorithm_id = f"{REGION_EXTRACTOR_NAME}/{REGION_EXTRACTOR_VERSION}"

    def detect(self, content: BinaryIO) -> RegionDetectionDTO:
        """Detect every candidate visual region of *content*.

        Raises:
            InvalidPdfError: content is empty or not a PDF at all.
            EncryptedPdfError: the document is encrypted (never decrypted).
            PdfReadError: the PDF structure could not be parsed.
        """
        pdf = self._open(content)
        try:
            return self._detect_pages(pdf)
        finally:
            pdf.close()

    def _open(self, content: BinaryIO) -> PDF:
        """Open *content* with pdfplumber, mapping upstream errors.

        Mirrors ``EmbeddedRasterExtractor._open``: no partially readable
        document is ever returned, encrypted documents are rejected without
        decryption.
        """
        head = content.read(1024)
        content.seek(0)
        if not head.strip():
            raise InvalidPdfError("PDF content is empty")
        if b"%PDF" not in head:
            raise InvalidPdfError("PDF content does not start with a PDF signature")
        try:
            # pdfplumber.open is typed narrowly (str/Path/BufferedReader/
            # BytesIO) but accepts any seekable binary stream at runtime; the
            # storage adapter guarantees exactly that. The cast target is a
            # string because io.BufferedReader is not subscriptable at runtime.
            return pdfplumber.open(cast("BufferedReader[Any]", content))
        except PDFPasswordIncorrect:
            raise EncryptedPdfError("PDF is encrypted; decryption is not attempted") from None
        except Exception as exc:
            # pdfplumber wraps pdfminer failures in PdfminerException with the
            # original exception as the first argument; surface encrypted
            # documents as the dedicated engine error.
            wrapped = exc.args[0] if exc.args else None
            if isinstance(wrapped, PDFPasswordIncorrect):
                raise EncryptedPdfError("PDF is encrypted; decryption is not attempted") from None
            # Untrusted-input boundary: corrupted PDFs surface arbitrary
            # pdfminer errors; map to one controlled engine error.
            raise PdfReadError("PDF content could not be parsed") from None

    def _detect_pages(self, pdf: PDF) -> RegionDetectionDTO:
        warnings: list[RasterWarningDTO] = []
        candidates: list[RegionCandidate] = []
        found = 0
        filtered = 0
        total_pages = len(pdf.pages)

        for page_number, page in enumerate(pdf.pages, start=1):
            if page_number > self._limits.max_pages:
                warnings.append(
                    RasterWarningDTO(
                        code=WARNING_PAGE_LIMIT_REACHED,
                        page_number=self._limits.max_pages,
                        count=total_pages - self._limits.max_pages,
                    )
                )
                break
            try:
                page_result = self._analyze_page(page, page_number)
            except Exception:
                # Per-page isolation: one broken page never aborts the run.
                warnings.append(
                    RasterWarningDTO(code=WARNING_PAGE_ANALYSIS_FAILED, page_number=page_number)
                )
                continue
            page_warnings, page_candidates, page_found, page_filtered = page_result
            warnings.extend(page_warnings)
            found += page_found
            filtered += page_filtered
            remaining = self._limits.max_candidates_per_run - len(candidates)
            if len(page_candidates) > remaining:
                warnings.append(
                    RasterWarningDTO(
                        code=WARNING_CANDIDATE_LIMIT_REACHED,
                        page_number=page_number,
                        count=len(page_candidates) - remaining,
                    )
                )
                page_candidates = page_candidates[: max(remaining, 0)]
            candidates.extend(page_candidates)

        candidates.sort(key=lambda c: (c.page_number, c.bbox[1], c.bbox[0], c.bbox[2], c.bbox[3]))
        return RegionDetectionDTO(
            candidates=tuple(candidates),
            warnings=tuple(warnings),
            stats=RegionDetectionStats(
                candidates_found=found,
                candidates_filtered=filtered,
                candidates_kept=len(candidates),
            ),
        )

    def _analyze_page(
        self,
        page: Page,
        page_number: int,
    ) -> tuple[list[RasterWarningDTO], list[RegionCandidate], int, int]:
        """Analyze one page.

        Returns ``(warnings, candidates, clusters_found, clusters_filtered)``;
        a broken page is handled by the caller (per-page isolation).
        """
        warnings: list[RasterWarningDTO] = []
        raw_cropbox = page.cropbox
        cropbox: BBox = (
            float(raw_cropbox[0]),
            float(raw_cropbox[1]),
            float(raw_cropbox[2]),
            float(raw_cropbox[3]),
        )
        page_geometry = RegionPageGeometry(
            page_number=page_number,
            cropbox=cropbox,
            rotation=int(page.rotation),
            width=float(page.width),
            height=float(page.height),
        )

        objects = self._collect_objects(page, page_number, warnings)
        page_area = max(page_geometry.width * page_geometry.height, 1.0)
        clusters = self._cluster_objects(objects)
        found = len(clusters)

        page_candidates: list[RegionCandidate] = []
        kept: list[_MergedRegion] = []
        filtered = 0
        for cluster in clusters:
            candidate, warning_code = self._evaluate_cluster(
                cluster, page, page_geometry, page_area
            )
            if candidate is None:
                filtered += 1
                if warning_code is not None:
                    warnings.append(RasterWarningDTO(code=warning_code, page_number=page_number))
                continue
            if len(kept) >= self._limits.max_candidates_per_page:
                filtered += 1
                warnings.append(
                    RasterWarningDTO(code=WARNING_PAGE_CANDIDATE_LIMIT, page_number=page_number)
                )
                break
            # Duplicate suppression: a candidate that mostly lies inside an
            # already kept one is the same region seen twice (containment is
            # the extreme case); its geometry evidence is merged, not dropped.
            target = next(
                (
                    region
                    for region in kept
                    if region.overlaps(candidate, self._limits.overlap_threshold)
                ),
                None,
            )
            if target is not None:
                target.absorb(candidate)
                filtered += 1
                warnings.append(
                    RasterWarningDTO(code=WARNING_DUPLICATE_REGION_MERGED, page_number=page_number)
                )
                continue
            kept.append(_MergedRegion(candidate))

        page_candidates = [region.to_candidate() for region in kept]
        return warnings, page_candidates, found, filtered

    def _collect_objects(
        self,
        page: Page,
        page_number: int,
        warnings: list[RasterWarningDTO],
    ) -> list[tuple[BBox, str]]:
        """Collect non-degenerate geometric objects of one page.

        Thin objects spanning nearly the whole page (header/footer rules,
        page borders) are recorded as page decoration and skipped; the object
        budget truncates the page deterministically (sorted order) with a
        warning.
        """
        collected: list[tuple[BBox, str]] = []
        decorations = 0
        page_width = max(float(page.width), 1.0)
        page_height = max(float(page.height), 1.0)
        span_fraction = self._limits.rule_span_fraction
        thickness = self._limits.rule_thickness_pt

        for source, objects in (
            (SOURCE_RECT, page.rects),
            (SOURCE_LINE, page.lines),
            (SOURCE_CURVE, page.curves),
            (SOURCE_IMAGE, page.images),
        ):
            for obj in objects:
                bbox = _bbox_of(obj)
                width = bbox[2] - bbox[0]
                height = bbox[3] - bbox[1]
                # Single horizontal/vertical lines have one zero extent; only
                # truly degenerate single-point objects are dropped.
                if width <= 0 and height <= 0:
                    continue
                if (height <= thickness and width >= span_fraction * page_width) or (
                    width <= thickness and height >= span_fraction * page_height
                ):
                    decorations += 1
                    continue
                collected.append((bbox, source))

        if decorations:
            warnings.append(
                RasterWarningDTO(
                    code=WARNING_PAGE_DECORATION_SKIPPED,
                    page_number=page_number,
                    count=decorations,
                )
            )

        collected.sort(key=lambda item: (item[0][1], item[0][0], item[0][2], item[0][3]))
        if len(collected) > self._limits.max_objects_per_page:
            warnings.append(
                RasterWarningDTO(
                    code=WARNING_OBJECT_LIMIT_REACHED,
                    page_number=page_number,
                    count=len(collected) - self._limits.max_objects_per_page,
                )
            )
            collected = collected[: self._limits.max_objects_per_page]
        return collected

    def _cluster_objects(self, objects: list[tuple[BBox, str]]) -> list[_Cluster]:
        """Single-pass greedy agglomeration of nearby objects.

        Objects arrive sorted by ``(top, x0)``; each joins the first cluster
        whose gap-expanded bbox intersects it, otherwise it opens a new
        cluster. Deterministic for a given input order and gap.
        """
        gap = self._limits.cluster_gap_pt
        clusters: list[_Cluster] = []
        for bbox, source in objects:
            target: _Cluster | None = None
            for cluster in clusters:
                expanded = cluster.expanded_by_gap(gap)
                if (
                    bbox[0] <= expanded[2]
                    and bbox[2] >= expanded[0]
                    and bbox[1] <= expanded[3]
                    and bbox[3] >= expanded[1]
                ):
                    target = cluster
                    break
            if target is None:
                clusters.append(_Cluster(bbox, source))
            else:
                target.merge(bbox, source)
        return clusters

    def _evaluate_cluster(
        self,
        cluster: _Cluster,
        page: Page,
        page_geometry: RegionPageGeometry,
        page_area: float,
    ) -> tuple[RegionCandidate | None, str | None]:
        """Filter one cluster; return ``(candidate, warning_code_or_None)``.

        ``warning_code`` is set only when the cluster was rejected with a
        stable, meaningful code (budget rejections carry ``None`` because the
        caller already emits its own warning for them).
        """
        bbox = cluster.bbox
        width = bbox[2] - bbox[0]
        height = bbox[3] - bbox[1]
        area = width * height

        if area < self._limits.min_area_pt2:
            return None, WARNING_REGION_TOO_SMALL
        if area > self._limits.max_area_fraction * page_area:
            return None, WARNING_REGION_PAGE_FILLING
        if self._is_text_dominant(page, bbox, area):
            return None, WARNING_REGION_TEXT_DOMINANT

        if SOURCE_IMAGE in cluster.sources:
            overlapping_images = [
                _bbox_of(obj) for obj in page.images if _intersection_area(_bbox_of(obj), bbox) > 0
            ]
            if any(
                self._bbox_iou(bbox, image_bbox) >= _EMBEDDED_IMAGE_IOU
                for image_bbox in overlapping_images
            ):
                # Geometry matches an embedded image placement: the V2
                # extractor already stores the image bytes; a rendered crop
                # of the same rectangle would duplicate it.
                return None, WARNING_EMBEDDED_IMAGE_SKIPPED

        candidate_warnings: list[str] = []
        if SOURCE_IMAGE in cluster.sources:
            candidate_warnings.append(WARNING_REGION_CONTAINS_EMBEDDED_IMAGE)

        return (
            RegionCandidate(
                page_number=page_geometry.page_number,
                bbox=bbox,
                width=width,
                height=height,
                area=area,
                detection_method=_detection_method(cluster.sources),
                geometry_sources=tuple(sorted(cluster.sources)),
                algorithm_id=self._algorithm_id,
                object_count=cluster.object_count,
                page_geometry=page_geometry,
                warnings=tuple(candidate_warnings),
            ),
            None,
        )

    def _is_text_dominant(self, page: Page, bbox: BBox, area: float) -> bool:
        """True when chars inside the bbox cover more than the threshold."""
        covered = 0.0
        for char in page.chars:
            covered += _intersection_area(_bbox_of(char), bbox)
        return covered / area > self._limits.text_dominance_threshold

    @staticmethod
    def _bbox_iou(a: BBox, b: BBox) -> float:
        """Intersection-over-union of two bboxes (0 when disjoint)."""
        intersection = _intersection_area(a, b)
        if intersection <= 0:
            return 0.0
        union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - intersection
        if union <= 0:
            return 0.0
        return intersection / union


__all__ = [
    "METHOD_IMAGE_GEOMETRY",
    "METHOD_LINE_CURVE_CLUSTER",
    "METHOD_MIXED",
    "METHOD_RECT_CONTOUR",
    "REGION_EXTRACTOR_NAME",
    "REGION_EXTRACTOR_VERSION",
    "RegionDetector",
]
