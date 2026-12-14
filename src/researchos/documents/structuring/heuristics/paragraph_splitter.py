"""Paragraph splitting over raw source lines.

Paragraph boundaries are blank lines: consecutive runs of non-blank lines
form one paragraph. Paragraph text is verbatim (source lines joined with
``\\n``); spans are merged across adjacent lines within the same page and
split at page boundaries, so a paragraph spanning pages carries one span
per page and no span crosses a page boundary.
"""

from collections.abc import Mapping, Sequence

from ..dto import ParagraphDTO, SourceLine, SourceSpan

#: Line separators recognized between adjacent lines: ``\\n`` (1 code unit)
#: or ``\\r\\n`` (2 code units). A gap of exactly this size means the lines
#: are physically adjacent in the page text and their spans can be merged.
_MAX_SEPARATOR_GAP = 2


def _merge_spans(
    group: Sequence[SourceLine], page_texts: Mapping[int, str]
) -> tuple[SourceSpan, ...]:
    """Merge consecutive lines of one paragraph into per-page spans.

    Lines are grouped by page; within a page, a line whose start offset is
    at most ``_MAX_SEPARATOR_GAP`` code units after the current run's end
    extends that run. Each resulting run is sliced verbatim from the page
    text, guaranteeing the ``raw_text`` invariant by construction.
    """
    page_text_cache: dict[int, str] = {}
    spans: list[SourceSpan] = []
    run_page = group[0].page_number
    run_start = group[0].start_offset
    run_end = group[0].end_offset
    for line in group[1:]:
        if line.page_number == run_page and line.start_offset - run_end <= _MAX_SEPARATOR_GAP:
            run_end = line.end_offset
            continue
        if run_page not in page_text_cache:
            page_text_cache[run_page] = page_texts[run_page]
        spans.append(
            SourceSpan(
                page_number=run_page,
                start_offset=run_start,
                end_offset=run_end,
                raw_text=page_text_cache[run_page][run_start:run_end],
            )
        )
        run_page = line.page_number
        run_start = line.start_offset
        run_end = line.end_offset
    if run_page not in page_text_cache:
        page_text_cache[run_page] = page_texts[run_page]
    spans.append(
        SourceSpan(
            page_number=run_page,
            start_offset=run_start,
            end_offset=run_end,
            raw_text=page_text_cache[run_page][run_start:run_end],
        )
    )
    return tuple(spans)


def split_paragraphs(
    lines: Sequence[SourceLine], page_texts: Mapping[int, str]
) -> tuple[ParagraphDTO, ...]:
    """Split *lines* into paragraphs separated by blank lines.

    Blank lines are paragraph separators and contribute no text; every
    non-blank line belongs to exactly one paragraph. Indices are 0-based
    and follow source order.
    """
    paragraphs: list[ParagraphDTO] = []
    group: list[SourceLine] = []
    for line in lines:
        if line.is_blank:
            if group:
                paragraphs.append(
                    ParagraphDTO(
                        index=len(paragraphs),
                        text="\n".join(item.text for item in group),
                        spans=_merge_spans(group, page_texts),
                    )
                )
                group = []
        else:
            group.append(line)
    if group:
        paragraphs.append(
            ParagraphDTO(
                index=len(paragraphs),
                text="\n".join(item.text for item in group),
                spans=_merge_spans(group, page_texts),
            )
        )
    return tuple(paragraphs)
