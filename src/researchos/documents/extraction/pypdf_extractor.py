"""``pypdf``-based implementation of the :class:`PdfExtractor` contract.

Memory note: ``pypdf`` loads the whole PDF object structure into memory when
the document is opened, and this extractor additionally materializes all page
texts. This is acceptable for the Sprint 2 scope (bounded 50 MiB uploads),
but large documents are fully in-memory; no streaming page-by-page file mode
is provided.

Text fidelity note: extracted text is returned as produced by ``pypdf`` with
no whitespace normalization, character stripping or formula repair. Scientific
formulas embedded as glyph runs may extract imperfectly; that is an upstream
library limitation, not something this extractor tries to fix.
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version
from typing import BinaryIO

import pypdf
from pypdf._page import PageObject
from pypdf.errors import EmptyFileError
from pypdf.errors import PdfReadError as PypdfReadError
from pypdf.generic import ContentStream, NullObject

from .dto import (
    ExtractedDocumentDTO,
    ExtractedPageDTO,
    ExtractionWarningCode,
    ExtractionWarningDTO,
)
from .exceptions import EncryptedPdfError, InvalidPdfError, PdfReadError

PARSER_NAME = "pypdf"

# Internal PDF metadata keys mapped to stable JSON-safe field names.
_METADATA_FIELDS: tuple[tuple[str, str], ...] = (
    ("title", "/Title"),
    ("author", "/Author"),
    ("subject", "/Subject"),
    ("creator", "/Creator"),
    ("producer", "/Producer"),
    ("creation_date", "/CreationDate"),
    ("modification_date", "/ModDate"),
)


def _get_parser_version() -> str:
    """Return the actually installed pypdf version, never a hardcoded one."""
    try:
        return version(PARSER_NAME)
    except PackageNotFoundError:
        # Fall back to the module attribute when distribution metadata is
        # unavailable (e.g. source checkout without an installed dist).
        return str(getattr(pypdf, "__version__", "unknown"))


def _metadata_value(value: object) -> str | None:
    """Convert a raw pypdf metadata value into a JSON-safe string or ``None``.

    ``pypdf`` returns ``TextStringObject`` (a ``str`` subclass) for most
    fields but may return raw bytes for exotic encodings; anything that is
    not text is decoded defensively so extraction never fails on metadata.
    """
    if value is None or isinstance(value, NullObject):
        return None
    if isinstance(value, str):
        return str(value)
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", errors="replace")
    return str(value)


def _page_has_content(page: PageObject) -> bool:
    """Return whether *page* carries any content stream data.

    Used to distinguish a truly empty page (``page_empty``) from a page with
    content but no extractable text (``page_no_text``, e.g. scanned images).
    When the check itself fails, the page is conservatively treated as having
    content so real content is never mislabeled as empty.
    """
    try:
        contents = page.get_contents()
    except Exception:
        return True
    if contents is None:
        return False
    try:
        data = contents.get_data() if isinstance(contents, ContentStream) else bytes(contents)
    except Exception:
        return True
    if isinstance(data, (bytes, bytearray)):
        return len(data) > 0
    return True


class PypdfExtractor:
    """Synchronous PDF extractor backed by the ``pypdf`` library.

    Stateless and infrastructure-free: it accepts any binary stream, reads
    the document, and returns an :class:`ExtractedDocumentDTO`. The caller's
    stream is never closed by the extractor.
    """

    def extract(self, content: BinaryIO) -> ExtractedDocumentDTO:
        reader = self._open(content)
        warnings: list[ExtractionWarningDTO] = []
        metadata = self._extract_metadata(reader, warnings)
        pages = [
            self._extract_page(page, page_number, warnings)
            for page_number, page in enumerate(reader.pages, start=1)
        ]
        return ExtractedDocumentDTO(
            parser_name=PARSER_NAME,
            parser_version=_get_parser_version(),
            page_count=len(pages),
            extracted_metadata=metadata,
            pages=pages,
            warnings=warnings,
        )

    def _open(self, content: BinaryIO) -> pypdf.PdfReader:
        """Open *content* as a PDF, mapping upstream errors to engine errors.

        No partially readable document is ever returned: unreadable input
        raises before any extraction happens.
        """
        try:
            reader = pypdf.PdfReader(content)
        except EmptyFileError:
            raise InvalidPdfError("PDF content is empty") from None
        except PypdfReadError:
            raise PdfReadError("PDF structure could not be parsed") from None
        except Exception:
            # Untrusted-input boundary: corrupted PDFs can surface arbitrary
            # upstream errors (codec, structure recovery). They are mapped to
            # a controlled engine error; original details stay in __context__.
            raise PdfReadError("PDF content could not be parsed") from None
        if reader.is_encrypted:
            # Passwords are never guessed or supplied automatically.
            raise EncryptedPdfError("PDF is encrypted; decryption is not attempted")
        return reader

    def _extract_metadata(
        self,
        reader: pypdf.PdfReader,
        warnings: list[ExtractionWarningDTO],
    ) -> dict[str, str | None]:
        """Extract JSON-safe document metadata without fabricating values."""
        info = reader.metadata
        values: dict[str, str | None] = {
            field_name: _metadata_value(info.get(pdf_key)) if info is not None else None
            for field_name, pdf_key in _METADATA_FIELDS
        }
        if info is None or all(value is None for value in values.values()):
            warnings.append(
                ExtractionWarningDTO(
                    code=ExtractionWarningCode.METADATA_MISSING,
                    message="PDF document carries no usable metadata",
                )
            )
        return values

    def _extract_page(
        self,
        page: PageObject,
        page_number: int,
        warnings: list[ExtractionWarningDTO],
    ) -> ExtractedPageDTO:
        """Extract text of one page; per-page failures become warnings.

        A page-level failure never aborts the whole document as long as the
        remaining pages can still be processed; the failed page is kept in
        the result with empty text so page ordering and page_count stay
        faithful to the original document.
        """
        try:
            text = page.extract_text()
        except Exception:
            warnings.append(
                ExtractionWarningDTO(
                    code=ExtractionWarningCode.PAGE_EXTRACTION_FAILED,
                    message="Text extraction failed for this page",
                    page_number=page_number,
                )
            )
            return ExtractedPageDTO(page_number=page_number, text="")
        if text is None or not text.strip():
            code = (
                ExtractionWarningCode.PAGE_NO_TEXT
                if _page_has_content(page)
                else ExtractionWarningCode.PAGE_EMPTY
            )
            message = (
                "Page has content but no extractable text"
                if code is ExtractionWarningCode.PAGE_NO_TEXT
                else "Page is empty"
            )
            warnings.append(
                ExtractionWarningDTO(
                    code=code,
                    message=message,
                    page_number=page_number,
                )
            )
        # The original text is preserved verbatim; no normalization is applied.
        return ExtractedPageDTO(page_number=page_number, text=text if text is not None else "")


__all__ = ["PARSER_NAME", "PypdfExtractor"]
