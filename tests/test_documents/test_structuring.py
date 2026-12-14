"""Unit tests for the deterministic structural segmenter.

All inputs are synthetic plain-text pages (no PDFs, no database, no
network). Every test asserts observable behavior of the public contract:
sections, paragraphs, provenance spans and warnings.
"""

import pytest

from researchos.documents.structuring import (
    ClassificationEvidence,
    HeuristicSegmenter,
    InvalidStructuringInputError,
    ProvenanceInvariantError,
    SectionLabel,
    SourcePageDTO,
    SourceSpan,
    StructuredDocumentDTO,
    StructuringWarningCode,
    check_document_provenance,
    check_span_invariant,
)

IMRAD_TEXT = """Introduction
Scientific research requires clear structure.
We propose a method for organizing it.

Methods
We collected twelve papers from three venues.
The analysis followed standard procedures.

Results
The method works well on the sample.
Accuracy improved by twelve percent.

Discussion
These findings suggest practical promise.

Conclusion
Future work will extend the approach."""

NON_IMRAD_TEXT = """Problem Setting
The scheduling problem is defined as follows.

Case Study
We examine three factories in detail.

Closing Thoughts
The study demonstrated practical value."""


def _pages(*texts: str) -> list[SourcePageDTO]:
    """Build source pages with consecutive 1-based numbers."""
    return [SourcePageDTO(page_number=index, text=text) for index, text in enumerate(texts, 1)]


def _line_ranges(text: str) -> list[tuple[str, int, int]]:
    """Recompute non-blank line stripped ranges of a page text (test helper)."""
    ranges: list[tuple[str, int, int]] = []
    start = 0
    for index, char in enumerate(text):
        if char != "\n":
            continue
        raw = text[start:index]
        if raw.strip():
            ranges.append(
                (
                    raw.strip(),
                    start + (len(raw) - len(raw.lstrip())),
                    start + len(raw.rstrip()),
                )
            )
        start = index + 1
    raw = text[start:]
    if raw.strip():
        ranges.append(
            (
                raw.strip(),
                start + (len(raw) - len(raw.lstrip())),
                start + len(raw.rstrip()),
            )
        )
    return ranges


def _all_spans(document: StructuredDocumentDTO) -> list[SourceSpan]:
    """Collect every heading and paragraph span of the document."""
    spans: list[SourceSpan] = []
    for section in document.sections:
        if section.heading_span is not None:
            spans.append(section.heading_span)
        for paragraph in section.paragraphs:
            spans.extend(paragraph.spans)
    return spans


class TestEmptyAndMalformedInput:
    def test_empty_document(self) -> None:
        document = HeuristicSegmenter().structure([])
        assert document.page_count == 0
        assert document.sections == ()
        assert [warning.code for warning in document.warnings] == [
            StructuringWarningCode.EMPTY_DOCUMENT
        ]

    def test_empty_pages_are_kept_and_warned(self) -> None:
        pages = _pages("   \n  ", "Introduction\nBody text of the paper.")
        document = HeuristicSegmenter().structure(pages)
        assert document.page_count == 2
        page_empty = [
            warning
            for warning in document.warnings
            if warning.code == StructuringWarningCode.PAGE_EMPTY
        ]
        assert len(page_empty) == 1
        assert page_empty[0].page_number == 1
        # The non-empty page still produces its section.
        assert [section.heading for section in document.sections] == ["Introduction"]

    @pytest.mark.parametrize(
        "pages",
        [
            [SourcePageDTO(page_number=0, text="x")],
            [SourcePageDTO(page_number=-1, text="x")],
            [SourcePageDTO(page_number=2, text="x"), SourcePageDTO(page_number=1, text="y")],
            [SourcePageDTO(page_number=1, text="x"), SourcePageDTO(page_number=1, text="y")],
            [SourcePageDTO(page_number=1, text=123)],  # type: ignore[arg-type]
        ],
    )
    def test_malformed_input_raises(self, pages: list[SourcePageDTO]) -> None:
        with pytest.raises(InvalidStructuringInputError):
            HeuristicSegmenter().structure(pages)


class TestHeadingDetection:
    def test_document_without_headings(self) -> None:
        pages = _pages("Some prose without any heading structure.\nIt continues on line two.")
        document = HeuristicSegmenter().structure(pages)
        assert len(document.sections) == 1
        preamble = document.sections[0]
        assert preamble.heading is None
        assert preamble.heading_span is None
        assert preamble.classification.evidence == ClassificationEvidence.NO_HEADING_PREAMBLE
        assert [warning.code for warning in document.warnings] == [
            StructuringWarningCode.NO_HEADINGS
        ]
        assert len(preamble.paragraphs) == 1

    def test_standard_imrad_paper(self) -> None:
        document = HeuristicSegmenter().structure(_pages(IMRAD_TEXT))
        labels = [section.classification.label for section in document.sections]
        assert labels == [
            SectionLabel.INTRODUCTION.value,
            SectionLabel.METHODS.value,
            SectionLabel.RESULTS.value,
            SectionLabel.DISCUSSION.value,
            SectionLabel.CONCLUSION.value,
        ]
        headings = [section.heading for section in document.sections]
        assert headings == ["Introduction", "Methods", "Results", "Discussion", "Conclusion"]

    def test_non_imrad_paper_keeps_unknown_headings(self) -> None:
        document = HeuristicSegmenter().structure(_pages(NON_IMRAD_TEXT))
        assert [section.heading for section in document.sections] == [
            "Problem Setting",
            "Case Study",
            "Closing Thoughts",
        ]
        assert all(
            section.classification.label == SectionLabel.UNCLASSIFIED.value
            for section in document.sections
        )
        assert all(
            section.classification.evidence == ClassificationEvidence.UNKNOWN_HEADING.value
            for section in document.sections
        )

    def test_numbered_headings_and_subsections(self) -> None:
        pages = _pages(
            """1 Introduction
Text of the introduction.

1.1 Motivation
Text of the motivation.

2 Methods
Text of the methods."""
        )
        document = HeuristicSegmenter().structure(pages)
        levels = [section.heading_level for section in document.sections]
        assert levels == [1, 2, 1]
        labels = [section.classification.label for section in document.sections]
        assert labels == [
            SectionLabel.INTRODUCTION.value,
            SectionLabel.UNCLASSIFIED.value,
            SectionLabel.METHODS.value,
        ]

    def test_unknown_heading_is_unclassified_and_preserved(self) -> None:
        pages = _pages("Quantum Widgets\nThe widget analysis follows below.\n")
        document = HeuristicSegmenter().structure(pages)
        assert len(document.sections) == 1
        section = document.sections[0]
        assert section.heading == "Quantum Widgets"
        assert section.classification.label == SectionLabel.UNCLASSIFIED.value

    def test_russian_headings(self) -> None:
        pages = _pages(
            """Введение
Текст исследования.

Методы
Описание подхода.

Результаты
Полученные данные.

Заключение
Итоги работы.

Список литературы
1. Author A, Title, Journal, 2020."""
        )
        document = HeuristicSegmenter().structure(pages)
        labels = [section.classification.label for section in document.sections]
        assert labels == [
            SectionLabel.INTRODUCTION.value,
            SectionLabel.METHODS.value,
            SectionLabel.RESULTS.value,
            SectionLabel.CONCLUSION.value,
            SectionLabel.REFERENCES.value,
        ]
        # The bibliographic entry is body text, not a heading.
        references = document.sections[-1]
        assert references.paragraphs[0].text.startswith("1. Author A")

    def test_numbered_list_items_are_not_headings(self) -> None:
        pages = _pages(
            """Introduction
The procedure follows these steps:
1. First, collect the raw dataset from the repository.
2. Second, clean the collected records carefully.
3. Third, run the standard analysis pipeline.

Results
Everything worked as expected."""
        )
        document = HeuristicSegmenter().structure(pages)
        assert [section.heading for section in document.sections] == ["Introduction", "Results"]
        introduction = document.sections[0]
        # The whole numbered list stays inside the introduction paragraph.
        assert len(introduction.paragraphs) == 1
        assert "1. First, collect" in introduction.paragraphs[0].text

    def test_figure_captions_are_not_headings(self) -> None:
        pages = _pages(
            """Introduction
Figure 1: The overall architecture of the system.

The model consists of three parts."""
        )
        document = HeuristicSegmenter().structure(pages)
        assert [section.heading for section in document.sections] == ["Introduction"]
        assert "Figure 1:" in document.sections[0].paragraphs[0].text

    def test_repeated_boilerplate_warns_but_is_kept(self) -> None:
        header = "Journal of Examples"
        pages = _pages(
            f"{header}\nIntroduction\nBody text of the paper.",
            f"{header}\nMethods\nMore body text here.",
            f"{header}\nResults\nEven more body text.",
        )
        document = HeuristicSegmenter().structure(pages)
        repeated = [
            warning
            for warning in document.warnings
            if warning.code == StructuringWarningCode.REPEATED_TEXT_DETECTED
        ]
        assert len(repeated) == 1
        # Boilerplate text is never silently removed: it stays in a preamble.
        preamble = document.sections[0]
        assert preamble.heading is None
        assert header in preamble.paragraphs[0].text


class TestParagraphsAndPreamble:
    def test_paragraph_spanning_pages_has_one_span_per_page(self) -> None:
        pages = _pages(
            "Introduction\nFirst part of the paragraph continues",
            "and finishes here.\n\nSecond paragraph starts fresh.",
        )
        document = HeuristicSegmenter().structure(pages)
        introduction = document.sections[0]
        assert len(introduction.paragraphs) == 2
        spanning = introduction.paragraphs[0]
        assert [span.page_number for span in spanning.spans] == [1, 2]
        # Paragraph text is verbatim: source lines joined with newlines.
        assert spanning.text == "First part of the paragraph continues\nand finishes here."

    def test_text_before_first_heading_becomes_preamble(self) -> None:
        pages = _pages(
            """A short note about this draft.
It carries two lines of preamble.

Introduction
Body of the introduction."""
        )
        document = HeuristicSegmenter().structure(pages)
        preamble = document.sections[0]
        assert preamble.heading is None
        assert preamble.heading_level is None
        assert preamble.heading_span is None
        assert preamble.classification.label == SectionLabel.UNCLASSIFIED.value
        assert preamble.classification.evidence == ClassificationEvidence.NO_HEADING_PREAMBLE
        assert len(preamble.paragraphs) == 1
        assert document.sections[1].heading == "Introduction"

    def test_heading_without_body_yields_empty_paragraphs(self) -> None:
        pages = _pages("Introduction\nMethods\nConclusion")
        document = HeuristicSegmenter().structure(pages)
        assert [section.paragraphs for section in document.sections] == [(), (), ()]
        assert [section.heading for section in document.sections] == [
            "Introduction",
            "Methods",
            "Conclusion",
        ]


class TestProvenance:
    def test_unicode_and_cyrillic_offsets(self) -> None:
        page_text = "Введение\nТекст на русском языке с ünicode символами.\n"
        document = HeuristicSegmenter().structure(_pages(page_text))
        heading_span = document.sections[0].heading_span
        assert heading_span is not None
        assert heading_span.raw_text == "Введение"
        # Offsets are code points: the heading is 8 characters long.
        assert heading_span.end_offset - heading_span.start_offset == 8
        assert page_text[heading_span.start_offset : heading_span.end_offset] == "Введение"
        check_document_provenance(_pages(page_text), document)

    def test_span_invariant_holds_for_every_output_span(self) -> None:
        pages = _pages(
            "Journal of Examples\n1 Introduction\nText of the introduction.\n",
            "1.1 Motivation\nMotivation continues here.\n\n2 Methods\nMethod text.",
        )
        document = HeuristicSegmenter().structure(pages)
        # Raises nothing when every span reproduces its source slice exactly.
        check_document_provenance(pages, document)
        for span in _all_spans(document):
            page_text = pages[span.page_number - 1].text
            check_span_invariant(span.page_number, page_text, span)

    def test_check_span_invariant_rejects_tampered_span(self) -> None:
        page_text = "Introduction\nBody text."
        good = SourceSpan(page_number=1, start_offset=0, end_offset=12, raw_text="Introduction")
        check_span_invariant(1, page_text, good)
        tampered = SourceSpan(
            page_number=1, start_offset=0, end_offset=12, raw_text="IntroductionX"
        )
        with pytest.raises(ProvenanceInvariantError):
            check_span_invariant(1, page_text, tampered)
        with pytest.raises(ProvenanceInvariantError):
            check_span_invariant(2, page_text, good)
        out_of_bounds = SourceSpan(
            page_number=1, start_offset=0, end_offset=999, raw_text="Introduction"
        )
        with pytest.raises(ProvenanceInvariantError):
            check_span_invariant(1, page_text, out_of_bounds)

    def test_no_source_text_is_duplicated_or_lost(self) -> None:
        pages = _pages(
            "Journal of Examples\nIntroduction\nFirst paragraph line.\n",
            "Journal of Examples\nSecond paragraph line.\n\nMethods\nMethod text here.",
        )
        document = HeuristicSegmenter().structure(pages)
        spans_by_page: dict[int, list[SourceSpan]] = {page.page_number: [] for page in pages}
        for span in _all_spans(document):
            spans_by_page[span.page_number].append(span)
        for page in pages:
            for _text, start, end in _line_ranges(page.text):
                covering = [
                    span
                    for span in spans_by_page[page.page_number]
                    if span.start_offset <= start and span.end_offset >= end
                ]
                # Every non-blank source line is covered by exactly one span.
                assert len(covering) == 1

    def test_heading_span_equals_heading_text(self) -> None:
        document = HeuristicSegmenter().structure(_pages(IMRAD_TEXT))
        for section in document.sections:
            assert section.heading_span is not None
            assert section.heading_span.raw_text == section.heading


class TestDeterminismAndPolicy:
    RICH_PAGES = (
        "Journal of Examples\n"
        "A note before the first heading.\n"
        "\n"
        "1 Introduction\n"
        "Introduction body text.\n"
        "\n"
        "1.1 Motivation\n"
        "Motivation body.\n"
        "\n"
        "2 Related Work\n"
        "Related work body.\n"
    )

    def test_repeated_runs_produce_identical_output(self) -> None:
        pages = _pages(self.RICH_PAGES)
        first = HeuristicSegmenter().structure(pages)
        second = HeuristicSegmenter().structure(_pages(self.RICH_PAGES))
        assert first == second
        assert [s.section_id for s in first.sections] == [s.section_id for s in second.sections]

    def test_section_ids_are_unique_and_stable(self) -> None:
        document = HeuristicSegmenter().structure(_pages(self.RICH_PAGES))
        ids = [section.section_id for section in document.sections]
        assert len(ids) == len(set(ids))
        assert all(section_id.startswith("sec-") for section_id in ids)

    def test_decreasing_numbered_headings_warn_about_reading_order(self) -> None:
        pages = _pages(
            """3 Results
Results body text.

2 Methods
Methods body text."""
        )
        document = HeuristicSegmenter().structure(pages)
        codes = [warning.code for warning in document.warnings]
        assert StructuringWarningCode.READING_ORDER_UNCERTAIN in codes

    def test_labels_are_from_the_defined_set(self) -> None:
        document = HeuristicSegmenter().structure(_pages(self.RICH_PAGES))
        allowed = {label.value for label in SectionLabel}
        assert all(section.classification.label in allowed for section in document.sections)
        related = next(
            section
            for section in document.sections
            if section.classification.label == SectionLabel.RELATED_WORK.value
        )
        assert related.heading == "2 Related Work"

    def test_structurer_identity_is_reported(self) -> None:
        document = HeuristicSegmenter().structure(_pages(self.RICH_PAGES))
        assert document.structurer_name == "heuristic-segmenter"
        assert document.structurer_version


class TestAuditHardening:
    """Regression tests for defects discovered in Task 05.11.0.1 audit."""

    def test_colon_terminated_heading_is_detected(self) -> None:
        """Headings ending with colon (e.g. "Results: An Overview") must be detected."""
        pages = _pages("Results: An Overview\nBody text follows here.")
        document = HeuristicSegmenter().structure(pages)
        assert len(document.sections) == 1
        section = document.sections[0]
        assert section.heading == "Results: An Overview"
        assert section.classification.label == SectionLabel.UNCLASSIFIED.value

    def test_short_bibliography_entry_is_not_a_heading(self) -> None:
        """Short bibliographic entries like "1. Smith J 2020." must not be headings."""
        pages = _pages("References\n1. Smith J 2020.\n2. Lee K, Wang H, 2021.")
        document = HeuristicSegmenter().structure(pages)
        assert len(document.sections) == 1
        assert document.sections[0].heading == "References"
        # Bibliographic entries stay in the paragraph, not as headings.
        assert "1. Smith J 2020." in document.sections[0].paragraphs[0].text

    def test_reading_order_warning_across_pages(self) -> None:
        """Reading order warning must work across page boundaries (not just within one)."""
        pages = _pages("3 Results\nResults body.", "2 Methods\nMethods body.")
        document = HeuristicSegmenter().structure(pages)
        codes = [warning.code for warning in document.warnings]
        assert StructuringWarningCode.READING_ORDER_UNCERTAIN in codes
        # The warning should identify the page where the decrease occurred.
        order_warnings = [
            w for w in document.warnings if w.code == StructuringWarningCode.READING_ORDER_UNCERTAIN
        ]
        assert order_warnings[0].page_number == 2

    def test_ascending_numbered_headings_produce_no_order_warning(self) -> None:
        """Ascending numbered headings must not trigger reading order warnings."""
        pages = _pages("1 Introduction\nBody.\n\n1.1 Motivation\nBody.\n\n2 Methods\nBody.")
        document = HeuristicSegmenter().structure(pages)
        codes = [warning.code for warning in document.warnings]
        assert StructuringWarningCode.READING_ORDER_UNCERTAIN not in codes
