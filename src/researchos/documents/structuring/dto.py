"""Data transfer objects of the scientific document structuring layer.

These DTOs are the contract between any
:class:`~researchos.documents.structuring.base.DocumentStructurer`
implementation and future persistence or orchestration code. They depend
only on the standard library: no ORM models, no FastAPI, no extraction
package types. Every field is JSON-friendly and the DTOs are immutable
(frozen dataclasses) so a structuring result can be compared, cached and
serialized without loss.

Provenance semantics (hard contract):

- offsets in :class:`SourceSpan` are zero-based Python string indices
  (Unicode code points) into the *exact original* ``page.text``;
- the interval is half-open: ``[start_offset, end_offset)``;
- ``raw_text`` always equals ``page.text[start_offset:end_offset]``;
- a span never crosses a page boundary; elements spanning multiple pages
  carry multiple spans.
"""

from dataclasses import dataclass
from enum import StrEnum


class SectionLabel(StrEnum):
    """Normalized section labels produced by the section classifier.

    Unknown headings map to ``unclassified``; the original heading text is
    always preserved separately, so classification never rewrites sources.
    """

    ABSTRACT = "abstract"
    INTRODUCTION = "introduction"
    BACKGROUND = "background"
    RELATED_WORK = "related_work"
    METHODS = "methods"
    MATERIALS = "materials"
    EXPERIMENTS = "experiments"
    RESULTS = "results"
    DISCUSSION = "discussion"
    LIMITATIONS = "limitations"
    CONCLUSION = "conclusion"
    ACKNOWLEDGEMENTS = "acknowledgements"
    REFERENCES = "references"
    UNCLASSIFIED = "unclassified"


class ClassificationEvidence(StrEnum):
    """Why a section received its label.

    - ``alias_match``: the heading text matched a known alias exactly.
    - ``unknown_heading``: the section has a heading, but no known alias
      matched it; the label stays ``unclassified``.
    - ``no_heading_preamble``: the section is the document preamble (text
      before the first recognized heading) and carries no heading at all.
    """

    ALIAS_MATCH = "alias_match"
    UNKNOWN_HEADING = "unknown_heading"
    NO_HEADING_PREAMBLE = "no_heading_preamble"


class StructuringWarningCode(StrEnum):
    """Stable machine-readable warning codes emitted by structurers.

    Codes are part of the structuring contract: existing values must never
    be renamed or repurposed.
    """

    #: The input contained no pages at all.
    EMPTY_DOCUMENT = "empty_document"
    #: A page carries no text content (whitespace only).
    PAGE_EMPTY = "page_empty"
    #: The document has content but no heading was recognized anywhere.
    NO_HEADINGS = "no_headings"
    #: Numbered headings appeared in a non-increasing top-level order, a
    #: common symptom of unreliable multi-column reading order.
    READING_ORDER_UNCERTAIN = "reading_order_uncertain"
    #: The same line text appears on many distinct pages, typical for page
    #: headers and footers. The text is kept in place; only a warning is
    #: emitted because removing it would silently alter source coverage.
    REPEATED_TEXT_DETECTED = "repeated_text_detected"


@dataclass(frozen=True, slots=True)
class SourcePageDTO:
    """One input page: a 1-based page number and its verbatim text.

    The structurer never modifies ``text``; it only reads offsets into it.
    """

    page_number: int
    text: str


@dataclass(frozen=True, slots=True)
class SourceSpan:
    """A half-open slice ``[start_offset, end_offset)`` of one page's text.

    Attributes:
        page_number: 1-based page number the slice belongs to.
        start_offset: Inclusive zero-based code-point offset.
        end_offset: Exclusive zero-based code-point offset.
        raw_text: The exact slice ``page.text[start_offset:end_offset]``;
            verified by
            :func:`~researchos.documents.structuring.provenance.check_span_invariant`.
    """

    page_number: int
    start_offset: int
    end_offset: int
    raw_text: str


@dataclass(frozen=True, slots=True)
class SourceLine:
    """One raw line of a page with its offsets in the original page text.

    Internal contract between the heuristic modules of this package.
    ``text`` is the raw line content without the line terminator (it may
    still carry a trailing ``\\r``); ``stripped_*`` fields address the same
    line with surrounding whitespace removed. Blank lines are kept so
    paragraph boundaries stay derivable.
    """

    page_number: int
    text: str
    start_offset: int
    end_offset: int
    stripped_text: str
    stripped_start: int
    stripped_end: int

    @property
    def is_blank(self) -> bool:
        """Whether the line carries no visible text."""
        return not self.stripped_text


@dataclass(frozen=True, slots=True)
class StructuringWarningDTO:
    """A structured, non-fatal structuring warning.

    Attributes:
        code: Stable machine-readable :class:`StructuringWarningCode` value.
        message: Human-readable description safe to persist and display.
        page_number: 1-based page number when the warning is page-scoped,
            ``None`` for document-level warnings.
    """

    code: str
    message: str
    page_number: int | None = None


@dataclass(frozen=True, slots=True)
class ParagraphDTO:
    """One paragraph of a section.

    Attributes:
        index: 0-based position of the paragraph within its section.
        text: Verbatim paragraph text: the source lines joined with ``\\n``
            exactly as extracted (no normalization is applied).
        spans: One :class:`SourceSpan` per contiguous source run; a
            paragraph spanning several pages carries one span per page.
            Spans never overlap and never cross page boundaries.
    """

    index: int
    text: str
    spans: tuple[SourceSpan, ...]


@dataclass(frozen=True, slots=True)
class SectionClassificationDTO:
    """How a section received its normalized label.

    Attributes:
        label: :class:`SectionLabel` value; ``unclassified`` on no match.
        method: Identifier of the classification mechanism
            (e.g. ``"alias-map-1"`` or ``"none"`` for the preamble).
        evidence: :class:`ClassificationEvidence` value describing why.
    """

    label: str
    method: str
    evidence: str


@dataclass(frozen=True, slots=True)
class SectionDTO:
    """One structural section of the document.

    Attributes:
        section_id: Deterministic identifier (see the segmenter's documented
            ID strategy); identical inputs always yield identical IDs.
        heading: Original heading text exactly as extracted (whitespace
            stripped only), or ``None`` for the preamble section.
        heading_level: 1-based heading depth (numbered headings use their
            numbering depth, e.g. ``2.3.1`` -> 3); ``None`` for preamble.
        heading_span: Source provenance of the heading, or ``None``.
        classification: Label, method and evidence of the classification.
        paragraphs: Ordered paragraphs of the section body; a heading with
            no body yields an empty tuple.
    """

    section_id: str
    heading: str | None
    heading_level: int | None
    heading_span: SourceSpan | None
    classification: SectionClassificationDTO
    paragraphs: tuple[ParagraphDTO, ...]


@dataclass(frozen=True, slots=True)
class StructuredDocumentDTO:
    """Successful outcome of one structural segmentation run.

    Attributes:
        structurer_name: Stable structurer identifier.
        structurer_version: Version of the structuring ruleset.
        page_count: Number of input pages; empty pages are never dropped.
        sections: Ordered sections; the optional preamble (text before the
            first heading) comes first when it carries content.
        warnings: Structured non-fatal warnings collected during run.
    """

    structurer_name: str
    structurer_version: str
    page_count: int
    sections: tuple[SectionDTO, ...]
    warnings: tuple[StructuringWarningDTO, ...]
