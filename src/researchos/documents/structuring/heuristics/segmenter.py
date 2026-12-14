"""Deterministic heuristic structural segmenter.

Pipeline (all steps pure, no randomness, no timestamps, no I/O):

1. Validate the page sequence (positive, strictly increasing page numbers;
   string text). An empty document yields an ``empty_document`` warning.
2. Split every page into raw lines with exact code-point offsets into the
   original page text (the line builder is the single source of all spans).
3. Detect headings per line via :mod:`heading_detector`.
4. Classify each heading via :mod:`section_classifier` (alias lookup only).
5. Split section bodies into paragraphs via :mod:`paragraph_splitter`.
6. Assemble sections: an optional preamble (text before the first heading),
   then one section per heading. No text is dropped: heading lines are
   represented by their heading span, all other non-blank lines belong to
   exactly one paragraph.

Deterministic ID strategy: ``sec-<position:03d>-<sha256 prefix>`` where
``position`` is the section's 0-based document order and the hash anchors
the section content (heading text plus the first paragraph's first span).
Position guarantees uniqueness and stable ordering; the content hash makes
IDs independent of any process state. Python's built-in ``hash()`` is never
used (it is randomized per process).

Section-level policy decisions:

- Text before the first heading becomes a preamble section
  (``heading=None``, label ``unclassified``, evidence
  ``no_heading_preamble``) when it carries content.
- Sections are a flat ordered list; ``heading_level`` records depth
  (numbered headings use their numbering depth) without building a tree.
- A heading with no body yields a section with zero paragraphs.
"""

import hashlib
from collections.abc import Mapping, Sequence

from ..dto import (
    ParagraphDTO,
    SectionDTO,
    SourceLine,
    SourcePageDTO,
    SourceSpan,
    StructuredDocumentDTO,
    StructuringWarningCode,
    StructuringWarningDTO,
)
from ..exceptions import InvalidStructuringInputError
from .heading_detector import HeadingCandidate, detect_heading
from .paragraph_splitter import split_paragraphs
from .section_classifier import classify_heading, classify_preamble

STRUCTURER_NAME = "heuristic-segmenter"
STRUCTURER_VERSION = "0.1.0"

#: A line text seen on this many distinct pages is reported as repeated
#: boilerplate (page headers/footers). Three is the smallest convincing
#: count; the threshold is a module constant so it stays tunable and tested.
_REPEATED_TEXT_PAGE_THRESHOLD = 3
#: Minimum stripped line length considered for repeated-text detection.
_REPEATED_TEXT_MIN_LENGTH = 4


def _validate_pages(pages: Sequence[SourcePageDTO]) -> None:
    """Reject malformed page sequences before any processing happens."""
    previous_number = 0
    for page in pages:
        number = page.page_number
        if not isinstance(number, int) or isinstance(number, bool) or number < 1:
            raise InvalidStructuringInputError("page numbers must be positive integers")
        if number <= previous_number:
            raise InvalidStructuringInputError(
                "page numbers must be strictly increasing and unique"
            )
        if not isinstance(page.text, str):
            raise InvalidStructuringInputError("page text must be a string")
        previous_number = number


def _build_lines(page: SourcePageDTO) -> list[SourceLine]:
    """Split one page's text into raw lines with exact offsets.

    Lines are separated by ``\\n``; a trailing ``\\r`` (CRLF documents) stays
    inside the line text so rejoining lines verbatim reproduces the source.
    A trailing empty line after a final newline is kept as a blank line.
    """
    text = page.text
    lines: list[SourceLine] = []
    start = 0
    for index, char in enumerate(text):
        if char != "\n":
            continue
        raw = text[start:index]
        stripped = raw.strip()
        lines.append(
            SourceLine(
                page_number=page.page_number,
                text=raw,
                start_offset=start,
                end_offset=index,
                stripped_text=stripped,
                stripped_start=start + (len(raw) - len(raw.lstrip())),
                stripped_end=start + len(raw.rstrip()),
            )
        )
        start = index + 1
    raw = text[start:]
    stripped = raw.strip()
    lines.append(
        SourceLine(
            page_number=page.page_number,
            text=raw,
            start_offset=start,
            end_offset=len(text),
            stripped_text=stripped,
            stripped_start=start + (len(raw) - len(raw.lstrip())),
            stripped_end=start + len(raw.rstrip()),
        )
    )
    return lines


def _heading_span(candidate: HeadingCandidate) -> SourceSpan:
    """Build the provenance span of a heading over its stripped text."""
    line = candidate.line
    return SourceSpan(
        page_number=line.page_number,
        start_offset=line.stripped_start,
        end_offset=line.stripped_end,
        raw_text=line.stripped_text,
    )


def _section_id(position: int, heading_text: str | None, paragraphs: Sequence[ParagraphDTO]) -> str:
    """Compute the deterministic section identifier (see module docstring)."""
    anchor = ""
    if paragraphs and paragraphs[0].spans:
        span = paragraphs[0].spans[0]
        anchor = f"{span.page_number}:{span.start_offset}:{span.end_offset}"
    digest = hashlib.sha256(f"{heading_text or ''}|{anchor}".encode("utf-8")).hexdigest()
    return f"sec-{position:03d}-{digest[:12]}"


def _repeated_text_warnings(lines: Sequence[SourceLine]) -> list[StructuringWarningDTO]:
    """Warn about non-blank line texts repeated across many pages.

    Repeated boilerplate (headers/footers) is *not* removed: removal would
    silently alter source coverage. Each offending text is reported once,
    in first-appearance order, with its occurrence count.
    """
    pages_per_text: dict[str, set[int]] = {}
    for line in lines:
        if line.is_blank or len(line.stripped_text) < _REPEATED_TEXT_MIN_LENGTH:
            continue
        pages_per_text.setdefault(line.stripped_text, set()).add(line.page_number)
    warnings: list[StructuringWarningDTO] = []
    for _text, page_numbers in pages_per_text.items():
        if len(page_numbers) >= _REPEATED_TEXT_PAGE_THRESHOLD:
            warnings.append(
                StructuringWarningDTO(
                    code=StructuringWarningCode.REPEATED_TEXT_DETECTED,
                    message=(
                        "Line text appears on "
                        f"{len(page_numbers)} distinct pages (possible page header "
                        "or footer); text was kept in place"
                    ),
                    page_number=None,
                )
            )
    return warnings


def _reading_order_warning(
    headings: Sequence[tuple[int, HeadingCandidate]],
) -> StructuringWarningDTO | None:
    """Warn once when numbered heading top-level numbers decrease.

    Decreasing top-level numbering is a symptom of unreliable reading order
    (e.g. interleaved multi-column extraction). The warning reports
    uncertainty; it never reorders or drops content.
    """
    last_top: int | None = None
    for _, candidate in headings:
        if candidate.numbering is None:
            continue
        top = candidate.numbering[0]
        if last_top is not None and top < last_top:
            return StructuringWarningDTO(
                code=StructuringWarningCode.READING_ORDER_UNCERTAIN,
                message=(
                    "Numbered heading top-level number decreased during the run; "
                    "reading order may be unreliable"
                ),
                page_number=candidate.line.page_number,
            )
        last_top = top
    return None


def _make_section(
    position: int,
    heading_text: str | None,
    heading_level: int | None,
    heading_span: SourceSpan | None,
    classification_text: str | None,
    body_lines: Sequence[SourceLine],
    page_texts: Mapping[int, str],
) -> SectionDTO:
    """Assemble one section from its heading metadata and body lines."""
    paragraphs = split_paragraphs(list(body_lines), page_texts)
    classification = (
        classify_preamble()
        if classification_text is None
        else classify_heading(classification_text)
    )
    return SectionDTO(
        section_id=_section_id(position, heading_text, paragraphs),
        heading=heading_text,
        heading_level=heading_level,
        heading_span=heading_span,
        classification=classification,
        paragraphs=paragraphs,
    )


class HeuristicSegmenter:
    """Deterministic, infrastructure-free structural segmenter.

    Stateless: identical input pages and this structurer version always
    produce an identical :class:`StructuredDocumentDTO`. It reads pages but
    never modifies them and raises only
    :class:`InvalidStructuringInputError` for malformed input.
    """

    def structure(self, pages: Sequence[SourcePageDTO]) -> StructuredDocumentDTO:
        """Segment *pages* into sections, paragraphs and provenance spans."""
        _validate_pages(pages)
        warnings: list[StructuringWarningDTO] = []
        if not pages:
            warnings.append(
                StructuringWarningDTO(
                    code=StructuringWarningCode.EMPTY_DOCUMENT,
                    message="Document contains no pages",
                    page_number=None,
                )
            )
            return StructuredDocumentDTO(
                structurer_name=STRUCTURER_NAME,
                structurer_version=STRUCTURER_VERSION,
                page_count=0,
                sections=(),
                warnings=tuple(warnings),
            )

        page_texts: dict[int, str] = {page.page_number: page.text for page in pages}
        for page in pages:
            if not page.text.strip():
                warnings.append(
                    StructuringWarningDTO(
                        code=StructuringWarningCode.PAGE_EMPTY,
                        message="Page carries no text content",
                        page_number=page.page_number,
                    )
                )

        lines: list[SourceLine] = []
        for page in pages:
            lines.extend(_build_lines(page))

        headings: list[tuple[int, HeadingCandidate]] = []
        for index, line in enumerate(lines):
            candidate = detect_heading(line)
            if candidate is not None:
                headings.append((index, candidate))

        warnings.extend(_repeated_text_warnings(lines))
        order_warning = _reading_order_warning(headings)
        if order_warning is not None:
            warnings.append(order_warning)
        if not headings and any(not line.is_blank for line in lines):
            warnings.append(
                StructuringWarningDTO(
                    code=StructuringWarningCode.NO_HEADINGS,
                    message="No headings were recognized in the document",
                    page_number=None,
                )
            )

        sections = self._build_sections(lines, headings, page_texts)
        return StructuredDocumentDTO(
            structurer_name=STRUCTURER_NAME,
            structurer_version=STRUCTURER_VERSION,
            page_count=len(pages),
            sections=tuple(sections),
            warnings=tuple(warnings),
        )

    def _build_sections(
        self,
        lines: Sequence[SourceLine],
        headings: Sequence[tuple[int, HeadingCandidate]],
        page_texts: Mapping[int, str],
    ) -> list[SectionDTO]:
        """Partition lines into a preamble section plus one section per heading."""
        sections: list[SectionDTO] = []
        boundary_indices = [index for index, _ in headings]

        preamble_lines = lines[: boundary_indices[0]] if boundary_indices else lines
        preamble_section = _make_section(
            position=len(sections),
            heading_text=None,
            heading_level=None,
            heading_span=None,
            classification_text=None,
            body_lines=preamble_lines,
            page_texts=page_texts,
        )
        if preamble_section.paragraphs:
            sections.append(preamble_section)

        for position_in_headings, (start_index, candidate) in enumerate(headings):
            next_index = (
                boundary_indices[position_in_headings + 1]
                if position_in_headings + 1 < len(boundary_indices)
                else len(lines)
            )
            sections.append(
                _make_section(
                    position=len(sections),
                    heading_text=candidate.line.stripped_text,
                    heading_level=candidate.level,
                    heading_span=_heading_span(candidate),
                    classification_text=candidate.heading_text,
                    body_lines=lines[start_index + 1 : next_index],
                    page_texts=page_texts,
                )
            )
        return sections


__all__ = ["STRUCTURER_NAME", "STRUCTURER_VERSION", "HeuristicSegmenter"]
