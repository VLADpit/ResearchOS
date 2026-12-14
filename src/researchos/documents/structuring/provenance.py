"""Validation helpers for the structuring provenance contract.

The provenance invariant is hard: every :class:`SourceSpan` must reproduce
exactly ``page.text[start_offset:end_offset]`` from the *original* page
text, and no span may cross a page boundary. These helpers let any caller
(representatively the test suite) verify that invariant without trusting
the structurer implementation.
"""

from collections.abc import Sequence

from .dto import SourcePageDTO, SourceSpan, StructuredDocumentDTO
from .exceptions import ProvenanceInvariantError


def check_span_invariant(page_number: int, page_text: str, span: SourceSpan) -> None:
    """Verify that *span* exactly matches its slice of the original page text.

    Checks, in order: the span's page number matches *page_number*; the
    offsets are a valid non-empty half-open interval inside the page text;
    and ``page_text[start_offset:end_offset] == span.raw_text``.

    Raises:
        ProvenanceInvariantError: any of the checks fails. The message never
            embeds page text (untrusted input).
    """
    if span.page_number != page_number:
        raise ProvenanceInvariantError(
            f"span page {span.page_number} does not match expected page {page_number}"
        )
    if not 0 <= span.start_offset < span.end_offset <= len(page_text):
        raise ProvenanceInvariantError(
            f"span [{span.start_offset}, {span.end_offset}) is out of bounds "
            f"for page {page_number} of length {len(page_text)}"
        )
    if page_text[span.start_offset : span.end_offset] != span.raw_text:
        raise ProvenanceInvariantError(
            f"span raw_text does not equal page text slice for page {page_number}"
        )


def check_document_provenance(
    pages: Sequence[SourcePageDTO], document: StructuredDocumentDTO
) -> None:
    """Verify every heading and paragraph span of *document* against *pages*.

    Raises:
        ProvenanceInvariantError: on the first violating span. Unknown page
            numbers (a span pointing at a page absent from the input) are
            treated as violations: provenance must resolve to real source.
    """
    page_texts = {page.page_number: page.text for page in pages}
    for section in document.sections:
        if section.heading_span is not None:
            span = section.heading_span
            if span.page_number not in page_texts:
                raise ProvenanceInvariantError(
                    f"heading span references unknown page {span.page_number}"
                )
            check_span_invariant(span.page_number, page_texts[span.page_number], span)
        for paragraph in section.paragraphs:
            for span in paragraph.spans:
                if span.page_number not in page_texts:
                    raise ProvenanceInvariantError(
                        f"paragraph span references unknown page {span.page_number}"
                    )
                check_span_invariant(span.page_number, page_texts[span.page_number], span)
