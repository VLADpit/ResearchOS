"""pypdf-based discovery of embedded raster images (Task 07.4-V2).

Synchronous, stateless and infrastructure-free: it accepts any binary stream,
reads the document and returns an :class:`EmbeddedRasterExtractionDTO`. The
caller's stream is never closed by the extractor. PDF-parsing failures reuse
the existing ``documents.extraction`` exception types
(:class:`InvalidPdfError`, :class:`EncryptedPdfError`, :class:`PdfReadError`)
so classification stays uniform with the text-layer pipeline.

Discovery semantics (verified against installed pypdf 7.3.1):

- ``page.images`` yields :class:`pypdf._page.ImageFile` objects; iteration is
  per-item-fatal (documented pypdf behavior), so every item access is wrapped
  individually and failures become stable warnings instead of aborting the
  document.
- **Dedupe**: an XObject's ``(idnum, generation)`` indirect reference is a
  reliable object identity — the same reference always denotes the same PDF
  stream, hence the same bytes. When the identity is available, only the
  first discovery of each XObject is kept for the run. Inline images and
  objects without an indirect reference have no reliable identity: they are
  *never* merged (merging by name or content equality could delete
  potentially different images), so every occurrence stays a separate entry.
- ``is_displayed`` (when pypdf can determine it) filters out images never
  drawn in the page content stream; skipped counts aggregate into one warning
  per page. pypdf cannot distinguish "not drawn" from "unknown", and a
  discovered object is not a guaranteed physical placement — neither fact is
  hidden: it is documented and surfaced as warnings.
- No bbox/coordinates are produced: pypdf does not expose placement.
"""

from typing import BinaryIO

import pypdf
from pypdf.errors import EmptyFileError
from pypdf.errors import PdfReadError as PypdfReadError

from ..extraction import EncryptedPdfError, InvalidPdfError, PdfReadError
from .dto import DiscoveredRasterImage, EmbeddedRasterExtractionDTO, RasterWarningDTO

#: Engine identity persisted in ``visual_extraction_runs``: name + ruleset
#: version. The version identifies the extraction ruleset (dedupe key member),
#: never a runtime value.
EXTRACTOR_NAME = "pypdf-embedded"
EXTRACTOR_VERSION = "0.2.0"

# Stable discovery warning codes.
WARNING_PAGE_IMAGE_SCAN_FAILED = "page_image_scan_failed"
WARNING_IMAGE_READ_FAILED = "image_read_failed"
WARNING_NON_DISPLAYED_SKIPPED = "non_displayed_images_skipped"


class EmbeddedRasterExtractor:
    """Discovers embedded raster images of a PDF via ``pypdf`` ``page.images``.

    Stateless and infrastructure-free; the caller owns the input stream.
    """

    def extract(self, content: BinaryIO) -> EmbeddedRasterExtractionDTO:
        """Discover every unique embedded raster object of *content*.

        Raises:
            InvalidPdfError: content is empty or not a PDF at all.
            EncryptedPdfError: the document is encrypted (never decrypted).
            PdfReadError: the PDF structure could not be parsed.
        """
        reader = self._open(content)
        warnings: list[RasterWarningDTO] = []
        images: list[DiscoveredRasterImage] = []
        # Reliable object identities seen so far: (idnum, generation) of the
        # XObject indirect reference. Same key => same stream => same bytes.
        seen_identities: set[tuple[int, int]] = set()

        for page_number, page in enumerate(reader.pages, start=1):
            page_warnings, page_images = self._scan_page(page, page_number, seen_identities)
            warnings.extend(page_warnings)
            images.extend(page_images)

        return EmbeddedRasterExtractionDTO(
            images=tuple(images),
            warnings=tuple(warnings),
        )

    def _scan_page(
        self,
        page: pypdf._page.PageObject,
        page_number: int,
        seen_identities: set[tuple[int, int]],
    ) -> tuple[list[RasterWarningDTO], list[DiscoveredRasterImage]]:
        """Scan one page with strict per-item error isolation.

        Returns ``(warnings, images)`` for this page: a broken item or a
        broken image listing never aborts the document scan.
        """
        warnings: list[RasterWarningDTO] = []
        images: list[DiscoveredRasterImage] = []
        non_displayed = 0

        try:
            # len() only lists the image ids; individual access triggers the
            # (potentially failing) decode, hence the explicit index loop.
            image_files = page.images
            total = len(image_files)
        except Exception:
            warnings.append(
                RasterWarningDTO(code=WARNING_PAGE_IMAGE_SCAN_FAILED, page_number=page_number)
            )
            return warnings, images

        for index in range(total):
            try:
                image_file = image_files[index]
                data = image_file.data
                # is_displayed may be absent on other pypdf versions; an
                # undeterminable flag must never hide an image (default True).
                displayed = getattr(image_file, "is_displayed", True)
                indirect = image_file.indirect_reference
                identity: tuple[int, int] | None = None
                source_xref: int | None = None
                if indirect is not None:
                    identity = (int(indirect.idnum), int(indirect.generation))
                    source_xref = int(indirect.idnum)
            except Exception:
                # Per-item isolation: pypdf decoding of one broken image
                # raises; the rest of the page is still processed.
                warnings.append(
                    RasterWarningDTO(code=WARNING_IMAGE_READ_FAILED, page_number=page_number)
                )
                continue

            if not displayed:
                non_displayed += 1
                continue

            if identity is not None:
                if identity in seen_identities:
                    # Same XObject already discovered (possibly on another
                    # page): one record per unique object per run.
                    continue
                seen_identities.add(identity)

            images.append(
                DiscoveredRasterImage(
                    page_number=page_number,
                    data=data,
                    source_xref=source_xref,
                    is_inline=bool(getattr(image_file, "is_inline", False)),
                )
            )

        if non_displayed:
            warnings.append(
                RasterWarningDTO(
                    code=WARNING_NON_DISPLAYED_SKIPPED,
                    page_number=page_number,
                    count=non_displayed,
                )
            )
        return warnings, images

    def _open(self, content: BinaryIO) -> pypdf.PdfReader:
        """Open *content* as a PDF, mapping upstream errors to engine errors.

        Mirrors ``PypdfExtractor._open``: no partially readable document is
        ever returned, encrypted documents are rejected without decryption.
        """
        try:
            reader = pypdf.PdfReader(content)
        except EmptyFileError:
            raise InvalidPdfError("PDF content is empty") from None
        except PypdfReadError:
            raise PdfReadError("PDF structure could not be parsed") from None
        except Exception:
            # Untrusted-input boundary: corrupted PDFs surface arbitrary
            # upstream errors; map to a controlled engine error.
            raise PdfReadError("PDF content could not be parsed") from None
        if reader.is_encrypted:
            raise EncryptedPdfError("PDF is encrypted; decryption is not attempted")
        return reader


__all__ = [
    "EXTRACTOR_NAME",
    "EXTRACTOR_VERSION",
    "EmbeddedRasterExtractor",
]
