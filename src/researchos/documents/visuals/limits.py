"""Resource limits for embedded raster extraction (Task 07.4-V2).

One frozen dataclass holds every output-affecting and security-relevant
bound; it is frozen into the run's ``engine_params`` snapshot (canonical
hash ``engine_params_sha256``), so any stored run records exactly the limits
its assets were produced under. Defaults are conservative for the project's
hardware (16 GB RAM, no GPU): a decoded RGB frame at 4096×4096 ≈ 48 MiB raw,
well inside budget; Pillow's own decompression-bomb guard stays enabled as a
second, independent layer (it is never disabled globally).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ...core.config import Settings


@dataclass(frozen=True, slots=True)
class ExtractionLimits:
    """All configurable bounds of one visual extraction run.

    - ``max_source_image_bytes``: hard cap on the raw image payload handed to
      Pillow (defense before any decoding attempt).
    - ``max_image_side_px`` / ``max_image_pixels``: decoded-dimension bounds
      checked from the image header *before* pixel data is allocated.
    - ``max_normalized_bytes``: hard cap on the encoded canonical file size;
      oversized outputs are rejected instead of stored.
    - ``max_assets_per_run``: asset budget per run; exceeding it stops the
      run with an ``asset_limit_reached`` warning instead of unbounded work.
    """

    max_source_image_bytes: int = 25 * 1024 * 1024
    max_image_side_px: int = 4096
    max_image_pixels: int = 40_000_000
    max_normalized_bytes: int = 10 * 1024 * 1024
    max_assets_per_run: int = 500

    @classmethod
    def from_settings(cls, settings: Settings) -> ExtractionLimits:
        """Build limits from the application settings (single source of truth)."""
        return cls(
            max_source_image_bytes=settings.visual_max_source_image_bytes,
            max_image_side_px=settings.visual_max_image_side_px,
            max_image_pixels=settings.visual_max_image_pixels,
            max_normalized_bytes=settings.visual_max_normalized_bytes,
            max_assets_per_run=settings.visual_max_assets_per_run,
        )

    def to_engine_params(self) -> dict[str, Any]:
        """Render the JSON-safe frozen engine-params snapshot for persistence.

        Only plain data (ints) crosses into JSONB: the snapshot is hashed into
        ``engine_params_sha256`` and is part of the run dedupe key (§4.1).
        """
        return {
            "max_source_image_bytes": self.max_source_image_bytes,
            "max_image_side_px": self.max_image_side_px,
            "max_image_pixels": self.max_image_pixels,
            "max_normalized_bytes": self.max_normalized_bytes,
            "max_assets_per_run": self.max_assets_per_run,
        }

    @classmethod
    def from_engine_params(cls, params: Mapping[str, Any]) -> ExtractionLimits:
        """Rebuild the exact limits of an enqueued run from its frozen snapshot.

        The worker executes a claimed run under the limits recorded at enqueue
        time — never under newer application settings — so the persisted
        ``engine_params`` stays the truthful recipe of the produced assets
        (design §4.1/§15). Missing or invalid values raise ``KeyError`` /
        ``TypeError`` / ``ValueError``; the caller treats that as an
        unresolvable engine identity, not a settings problem.
        """
        return cls(
            max_source_image_bytes=int(params["max_source_image_bytes"]),
            max_image_side_px=int(params["max_image_side_px"]),
            max_image_pixels=int(params["max_image_pixels"]),
            max_normalized_bytes=int(params["max_normalized_bytes"]),
            max_assets_per_run=int(params["max_assets_per_run"]),
        )


@dataclass(frozen=True, slots=True)
class RegionExtractionLimits:
    """All configurable bounds of one geometric region extraction run.

    Detection thresholds and rendering bounds are kept apart so each engine
    records exactly the rules it ran under (design ``docs/visual_assets_design.md``
    §16). Every value is frozen into the run's ``engine_params`` snapshot.

    Detection bounds:

    - ``max_pages`` / ``max_objects_per_page``: analysis work budget per run
      and per page.
    - ``max_candidates_per_page`` / ``max_candidates_per_run``: candidate
      budget; exceeding it stops keeping new candidates with a warning instead
      of unbounded work.
    - ``min_area_pt2`` / ``max_area_fraction``: reject specks and page-filling
      regions.
    - ``cluster_gap_pt``: proximity used to group drawing objects.
    - ``text_dominance_threshold``: chars coverage above which a candidate is
      treated as a text block instead of a visual region.
    - ``overlap_threshold``: overlap ratio above which a candidate is a
      duplicate of an already kept one.
    - ``rule_thickness_pt`` / ``rule_span_fraction``: page-decoration rules
      (thin objects spanning nearly the whole page).

    Rendering bounds:

    - ``render_dpi`` / ``max_dpi``: crop resolution and hard DPI ceiling.
    - ``max_side_px`` / ``max_pixels``: output dimension bounds checked before
      rendering (a crop can never exceed the visible page area at that scale).
    - ``max_png_bytes``: hard cap on the encoded PNG size.
    """

    max_pages: int = 200
    max_objects_per_page: int = 1500
    max_candidates_per_page: int = 20
    max_candidates_per_run: int = 200
    min_area_pt2: float = 900.0
    max_area_fraction: float = 0.85
    cluster_gap_pt: float = 6.0
    text_dominance_threshold: float = 0.35
    overlap_threshold: float = 0.6
    rule_thickness_pt: float = 2.0
    rule_span_fraction: float = 0.9
    render_dpi: int = 150
    max_dpi: int = 300
    max_side_px: int = 4096
    max_pixels: int = 40_000_000
    max_png_bytes: int = 10 * 1024 * 1024

    @classmethod
    def from_settings(cls, settings: Settings) -> RegionExtractionLimits:
        """Build limits from the application settings (single source of truth)."""
        return cls(
            max_pages=settings.visual_region_max_pages,
            max_objects_per_page=settings.visual_region_max_objects_per_page,
            max_candidates_per_page=settings.visual_region_max_candidates_per_page,
            max_candidates_per_run=settings.visual_region_max_candidates_per_run,
            min_area_pt2=settings.visual_region_min_area_pt2,
            max_area_fraction=settings.visual_region_max_area_fraction,
            cluster_gap_pt=settings.visual_region_cluster_gap_pt,
            text_dominance_threshold=settings.visual_region_text_dominance_threshold,
            overlap_threshold=settings.visual_region_overlap_threshold,
            rule_thickness_pt=settings.visual_region_rule_thickness_pt,
            rule_span_fraction=settings.visual_region_rule_span_fraction,
            render_dpi=settings.visual_region_render_dpi,
            max_dpi=settings.visual_region_max_dpi,
            max_side_px=settings.visual_region_max_side_px,
            max_pixels=settings.visual_region_max_pixels,
            max_png_bytes=settings.visual_region_max_png_bytes,
        )

    def to_engine_params(self) -> dict[str, Any]:
        """Render the JSON-safe frozen engine-params snapshot for persistence.

        Only plain data crosses into JSONB: the snapshot is hashed into
        ``engine_params_sha256`` and is part of the run dedupe key (§4.1).
        """
        return {
            "max_pages": self.max_pages,
            "max_objects_per_page": self.max_objects_per_page,
            "max_candidates_per_page": self.max_candidates_per_page,
            "max_candidates_per_run": self.max_candidates_per_run,
            "min_area_pt2": self.min_area_pt2,
            "max_area_fraction": self.max_area_fraction,
            "cluster_gap_pt": self.cluster_gap_pt,
            "text_dominance_threshold": self.text_dominance_threshold,
            "overlap_threshold": self.overlap_threshold,
            "rule_thickness_pt": self.rule_thickness_pt,
            "rule_span_fraction": self.rule_span_fraction,
            "render_dpi": self.render_dpi,
            "max_dpi": self.max_dpi,
            "max_side_px": self.max_side_px,
            "max_pixels": self.max_pixels,
            "max_png_bytes": self.max_png_bytes,
        }

    @classmethod
    def from_engine_params(cls, params: Mapping[str, Any]) -> RegionExtractionLimits:
        """Rebuild the exact limits of an enqueued region run from its snapshot.

        Parses the nested ``limits`` section of the region engine-params
        snapshot (design §16.5). The worker runs a claimed region run under
        these recorded bounds, never under newer settings. Missing or invalid
        values raise ``KeyError`` / ``TypeError`` / ``ValueError``; the caller
        treats that as an unresolvable engine identity.
        """
        section = params["limits"]
        return cls(
            max_pages=int(section["max_pages"]),
            max_objects_per_page=int(section["max_objects_per_page"]),
            max_candidates_per_page=int(section["max_candidates_per_page"]),
            max_candidates_per_run=int(section["max_candidates_per_run"]),
            min_area_pt2=float(section["min_area_pt2"]),
            max_area_fraction=float(section["max_area_fraction"]),
            cluster_gap_pt=float(section["cluster_gap_pt"]),
            text_dominance_threshold=float(section["text_dominance_threshold"]),
            overlap_threshold=float(section["overlap_threshold"]),
            rule_thickness_pt=float(section["rule_thickness_pt"]),
            rule_span_fraction=float(section["rule_span_fraction"]),
            render_dpi=int(section["render_dpi"]),
            max_dpi=int(section["max_dpi"]),
            max_side_px=int(section["max_side_px"]),
            max_pixels=int(section["max_pixels"]),
            max_png_bytes=int(section["max_png_bytes"]),
        )
