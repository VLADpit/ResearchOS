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
