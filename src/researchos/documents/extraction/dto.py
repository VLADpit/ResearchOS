"""Parser-independent data transfer objects for the extraction engine.

These DTOs are the contract between any :class:`~researchos.documents.extraction.base.PdfExtractor`
implementation and future processing orchestration. They intentionally avoid
binary payloads, local file references and provider-specific types, and every
field maps directly onto the JSON-friendly columns of the
``ExtractionResult`` ORM model (``parser_name``, ``parser_version``,
``page_count``, ``extracted_metadata``, ``pages``, ``warnings``). A DTO is
JSON-serializable via :func:`dataclasses.asdict` without loss of data.
"""

from dataclasses import dataclass, field
from enum import StrEnum


class ExtractionWarningCode(StrEnum):
    """Stable machine-readable warning codes emitted by extraction parsers.

    Codes are part of the parser contract: downstream consumers may rely on
    them, so existing values must never be renamed or repurposed.
    """

    #: The page carries no content stream at all (truly empty page).
    PAGE_EMPTY = "page_empty"
    #: The page has content but no extractable text (e.g. image-only pages).
    PAGE_NO_TEXT = "page_no_text"
    #: Text extraction failed for this single page; other pages were processed.
    PAGE_EXTRACTION_FAILED = "page_extraction_failed"
    #: The document carries no usable metadata (missing or all-empty fields).
    METADATA_MISSING = "metadata_missing"


@dataclass(slots=True)
class ExtractedPageDTO:
    """Text extracted from a single PDF page.

    Attributes:
        page_number: 1-based page number matching the original PDF order.
        text: Extracted text, always a string; empty pages keep an empty
            string instead of being dropped.
    """

    page_number: int
    text: str


@dataclass(slots=True)
class ExtractionWarningDTO:
    """A structured, non-fatal extraction warning.

    Attributes:
        code: Stable machine-readable :class:`ExtractionWarningCode` value.
        message: Human-readable description safe to persist and display.
        page_number: 1-based page number when the warning is page-scoped,
            ``None`` for document-level warnings.
    """

    code: str
    message: str
    page_number: int | None = None


@dataclass(slots=True)
class ExtractedDocumentDTO:
    """Successful outcome of a single parser run over one PDF document.

    Attributes:
        parser_name: Stable parser identifier (e.g. ``"pypdf"``).
        parser_version: Actual installed library version; never hardcoded.
        page_count: Number of pages in the original document; matches
            ``len(pages)`` because no page is ever dropped.
        extracted_metadata: Document metadata fields as JSON-safe strings;
            absent fields are ``None`` and are never fabricated.
        pages: Per-page text in original PDF order, page numbers 1-based.
        warnings: Structured non-fatal warnings collected during extraction.
    """

    parser_name: str
    parser_version: str
    page_count: int
    extracted_metadata: dict[str, str | None] = field(default_factory=dict)
    pages: list[ExtractedPageDTO] = field(default_factory=list)
    warnings: list[ExtractionWarningDTO] = field(default_factory=list)
