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
