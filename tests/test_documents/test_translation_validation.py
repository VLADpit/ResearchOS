"""Unit tests for the translation domain validation (design contract §4.3,
§5.2, §6.1, §10).

No database, no network, no provider. Covers the expected-segment set and
total order, glossary normalization, request-level hard invariants and the
strict separation of hard validation errors from warnings. The numeric/
citation/formula invariant checks (§5.4, §10.3–10.5) live in the separate
numeric-validation module and are out of scope here.
"""

import pytest

from researchos.documents.structuring.dto import SectionLabel, SourceSpan
from researchos.documents.translation import (
    InvalidGlossaryError,
    InvalidTranslationRequestError,
    ParagraphContextDTO,
    PreservationFlagsDTO,
    SegmentValidationErrorCode,
    TranslationParagraphDTO,
    TranslationRequestDTO,
    TranslationSectionDTO,
    TranslationSegmentDTO,
    TranslationWarningCode,
    TranslationWarningDTO,
    compute_expected_segments,
    compute_paragraph_id,
    validate_request_dto,
    validate_segment_result,
)
from researchos.documents.translation.glossary import GlossaryEntryDTO, normalize_glossary

SOURCE_ID = 7
SPAN = SourceSpan(page_number=1, start_offset=0, end_offset=5, raw_text="Intro")


def _paragraph(
    section_id: str,
    kind: str,
    index: int,
    text: str = "Source text.",
    context: ParagraphContextDTO | None = None,
) -> TranslationParagraphDTO:
    return TranslationParagraphDTO(
        paragraph_id=compute_paragraph_id(SOURCE_ID, section_id, kind, index),
        kind=kind,
        index=index,
        text=text,
        spans=(SPAN,),
        context=context,
    )


def _section(
    section_id: str,
    heading: str | None,
    paragraphs: tuple[TranslationParagraphDTO, ...] = (),
    label: str = SectionLabel.METHODS.value,
) -> TranslationSectionDTO:
    return TranslationSectionDTO(
        section_id=section_id,
        heading=heading,
        heading_span=None if heading is None else SPAN,
        label=label,
        paragraphs=paragraphs,
    )


def _request(
    sections: tuple[TranslationSectionDTO, ...],
    glossary: tuple[GlossaryEntryDTO, ...] = (),
    source_language: str = "en",
    target_language: str = "ru",
    input_sha256: str = "a" * 64,
) -> TranslationRequestDTO:
    return TranslationRequestDTO(
        source_extraction_id=SOURCE_ID,
        source_language=source_language,
        target_language=target_language,
        sections=sections,
        glossary=glossary,
        input_sha256=input_sha256,
    )


def _standard_request() -> TranslationRequestDTO:
    return _request(
        sections=(
            _section(
                "sec-preamble",
                heading=None,
                paragraphs=(_paragraph("sec-preamble", "paragraph", 0),),
                label=SectionLabel.UNCLASSIFIED.value,
            ),
            _section(
                "sec-methods",
                heading="Methods",
                paragraphs=(
                    _paragraph("sec-methods", "heading", -1, text="Methods"),
                    _paragraph("sec-methods", "paragraph", 0),
                    _paragraph("sec-methods", "paragraph", 1),
                ),
            ),
        )
    )


def _result(
    paragraph_id: str,
    translated_text: str = "Перевод.",
    warnings: tuple[TranslationWarningDTO, ...] = (),
) -> TranslationSegmentDTO:
    return TranslationSegmentDTO(
        paragraph_id=paragraph_id,
        translated_text=translated_text,
        preservation=PreservationFlagsDTO(
            numbers_preserved=True,
            citations_preserved=True,
            formulas_preserved=True,
            unicode_preserved=True,
        ),
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# Glossary normalization (§6.1)
# ---------------------------------------------------------------------------


class TestGlossaryNormalization:
    def test_empty_glossary_normalizes_to_empty_tuple(self) -> None:
        assert normalize_glossary(()) == ()

    def test_entries_are_sorted_by_source_term(self) -> None:
        entries = (
            GlossaryEntryDTO("zebra", "зебра", None, True),
            GlossaryEntryDTO("apple", "яблоко", None, True),
        )
        normalized = normalize_glossary(entries)
        assert [entry.source_term for entry in normalized] == ["apple", "zebra"]

    def test_identical_duplicates_collapse(self) -> None:
        entry = GlossaryEntryDTO("model", "модель", None, True)
        assert normalize_glossary((entry, entry)) == (entry,)

    def test_conflicting_target_term_is_rejected(self) -> None:
        entries = (
            GlossaryEntryDTO("model", "модель", None, True),
            GlossaryEntryDTO("model", "модель2", None, True),
        )
        with pytest.raises(InvalidGlossaryError):
            normalize_glossary(entries)

    def test_conflicting_description_is_rejected(self) -> None:
        entries = (
            GlossaryEntryDTO("model", "модель", "keep", True),
            GlossaryEntryDTO("model", "модель", None, True),
        )
        with pytest.raises(InvalidGlossaryError):
            normalize_glossary(entries)

    def test_conflicting_case_sensitivity_is_rejected(self) -> None:
        entries = (
            GlossaryEntryDTO("model", "модель", None, True),
            GlossaryEntryDTO("model", "модель", None, False),
        )
        with pytest.raises(InvalidGlossaryError):
            normalize_glossary(entries)

    def test_distinct_source_terms_are_not_conflicts(self) -> None:
        entries = (
            GlossaryEntryDTO("model", "модель", None, True),
            GlossaryEntryDTO("models", "модели", None, True),
        )
        assert len(normalize_glossary(entries)) == 2


# ---------------------------------------------------------------------------
# Expected segment set and total order (§4.3)
# ---------------------------------------------------------------------------


class TestExpectedSegments:
    def test_preamble_without_heading_contributes_no_heading_segment(self) -> None:
        request = _request(
            sections=(
                _section(
                    "sec-preamble",
                    heading=None,
                    paragraphs=(_paragraph("sec-preamble", "paragraph", 0),),
                    label=SectionLabel.UNCLASSIFIED.value,
                ),
            )
        )
        expected = compute_expected_segments(request)
        assert len(expected) == 1
        assert expected[0].kind == "paragraph"
        assert expected[0].paragraph_index == 0

    def test_heading_section_starts_with_its_heading_segment(self) -> None:
        expected = compute_expected_segments(_standard_request())
        # preamble paragraph, then the methods heading (-1) before paragraph 0.
        assert [(s.section_position, s.kind, s.paragraph_index) for s in expected] == [
            (0, "paragraph", 0),
            (1, "heading", -1),
            (1, "paragraph", 0),
            (1, "paragraph", 1),
        ]

    def test_heading_only_section_contributes_exactly_one_segment(self) -> None:
        request = _request(sections=(_section("sec-1", heading="Methods"),))
        expected = compute_expected_segments(request)
        assert len(expected) == 1
        assert expected[0].kind == "heading"
        assert expected[0].paragraph_index == -1

    def test_empty_section_contributes_nothing(self) -> None:
        request = _request(sections=(_section("sec-1", heading=None),))
        assert compute_expected_segments(request) == ()

    def test_heading_segments_carry_their_identity_keys(self) -> None:
        expected = compute_expected_segments(_standard_request())
        heading = next(s for s in expected if s.kind == "heading")
        assert heading.paragraph_id == compute_paragraph_id(SOURCE_ID, "sec-methods", "heading", -1)

    def test_total_order_is_tie_free(self) -> None:
        expected = compute_expected_segments(_standard_request())
        coordinates = [(s.section_position, s.paragraph_index) for s in expected]
        assert coordinates == sorted(coordinates)
        assert len(set(coordinates)) == len(coordinates)
        ids = [s.paragraph_id for s in expected]
        assert len(set(ids)) == len(ids)


# ---------------------------------------------------------------------------
# Request-level domain invariants
# ---------------------------------------------------------------------------


class TestValidateRequestDto:
    def test_standard_request_passes(self) -> None:
        validate_request_dto(_standard_request())  # must not raise

    def test_wrong_source_language_is_rejected(self) -> None:
        request = _request(sections=_standard_request().sections, source_language="de")
        with pytest.raises(InvalidTranslationRequestError):
            validate_request_dto(request)

    def test_wrong_target_language_is_rejected(self) -> None:
        request = _request(sections=_standard_request().sections, target_language="uk")
        with pytest.raises(InvalidTranslationRequestError):
            validate_request_dto(request)

    @pytest.mark.parametrize(
        "digest",
        ["a" * 63, "a" * 65, "A" * 64, "z" * 64, "g" * 64, ""],
    )
    def test_malformed_input_sha256_is_rejected(self, digest: str) -> None:
        request = _request(sections=_standard_request().sections, input_sha256=digest)
        with pytest.raises(InvalidTranslationRequestError, match="input_sha256"):
            validate_request_dto(request)

    def test_paragraph_id_not_matching_coordinates_is_rejected(self) -> None:
        tampered = _paragraph("sec-methods", "paragraph", 0)
        object.__setattr__(tampered, "paragraph_id", "b" * 64)
        request = _request(sections=(_section("sec-methods", "Methods", (tampered,)),))
        with pytest.raises(InvalidTranslationRequestError, match="coordinates"):
            validate_request_dto(request)

    def test_non_hex_paragraph_id_is_rejected(self) -> None:
        tampered = _paragraph("sec-methods", "paragraph", 0)
        object.__setattr__(tampered, "paragraph_id", "not-a-hash")
        request = _request(sections=(_section("sec-methods", "Methods", (tampered,)),))
        with pytest.raises(InvalidTranslationRequestError, match="lowercase hex"):
            validate_request_dto(request)

    def test_heading_with_non_negative_index_is_rejected(self) -> None:
        bad = _paragraph("sec-methods", "heading", 0)
        request = _request(sections=(_section("sec-methods", "Methods", (bad,)),))
        with pytest.raises(InvalidTranslationRequestError, match="index -1"):
            validate_request_dto(request)

    def test_paragraph_with_negative_index_is_rejected(self) -> None:
        bad = _paragraph("sec-methods", "paragraph", -1)
        request = _request(sections=(_section("sec-methods", "Methods", (bad,)),))
        with pytest.raises(InvalidTranslationRequestError, match="non-negative"):
            validate_request_dto(request)

    def test_invalid_kind_is_rejected(self) -> None:
        bad = _paragraph("sec-methods", "table", 0)
        request = _request(sections=(_section("sec-methods", "Methods", (bad,)),))
        with pytest.raises(InvalidTranslationRequestError, match="kind"):
            validate_request_dto(request)

    def test_two_heading_segments_in_one_section_are_rejected(self) -> None:
        heading_a = _paragraph("sec-methods", "heading", -1)
        heading_b = TranslationParagraphDTO(
            paragraph_id=compute_paragraph_id(SOURCE_ID, "sec-methods", "heading", -1),
            kind="heading",
            index=-1,
            text="Second heading",
            spans=(),
            context=None,
        )
        request = _request(sections=(_section("sec-methods", "Methods", (heading_a, heading_b)),))
        with pytest.raises(InvalidTranslationRequestError, match="heading"):
            validate_request_dto(request)

    def test_duplicate_paragraph_index_is_rejected(self) -> None:
        first = _paragraph("sec-methods", "paragraph", 0)
        second = TranslationParagraphDTO(
            paragraph_id=compute_paragraph_id(SOURCE_ID, "sec-methods", "paragraph", 0),
            kind="paragraph",
            index=0,
            text="Duplicate position",
            spans=(),
            context=None,
        )
        request = _request(sections=(_section("sec-methods", "Methods", (first, second)),))
        with pytest.raises(InvalidTranslationRequestError, match="index"):
            validate_request_dto(request)

    def test_duplicate_section_id_is_rejected(self) -> None:
        request = _request(
            sections=(
                _section("sec-1", "Methods"),
                _section("sec-1", "Results", label=SectionLabel.RESULTS.value),
            )
        )
        with pytest.raises(InvalidTranslationRequestError, match="section_id"):
            validate_request_dto(request)

    def test_invalid_section_label_is_rejected(self) -> None:
        section = TranslationSectionDTO(
            section_id="sec-1",
            heading="Methods",
            heading_span=None,
            label="not-a-label",
            paragraphs=(),
        )
        request = _request(sections=(section,))
        with pytest.raises(InvalidTranslationRequestError, match="label"):
            validate_request_dto(request)

    def test_invalid_context_label_is_rejected(self) -> None:
        context = ParagraphContextDTO(
            section_heading="Methods",
            section_label="bogus",
            previous_paragraph_text=None,
            next_paragraph_text=None,
            prev_translated_text=None,
        )
        paragraph = _paragraph("sec-methods", "paragraph", 0, context=context)
        request = _request(sections=(_section("sec-methods", "Methods", (paragraph,)),))
        with pytest.raises(InvalidTranslationRequestError, match="label"):
            validate_request_dto(request)

    def test_unnormalized_glossary_is_rejected(self) -> None:
        entries = (
            GlossaryEntryDTO("zebra", "зебра", None, True),
            GlossaryEntryDTO("apple", "яблоко", None, True),
        )
        request = _request(sections=_standard_request().sections, glossary=entries)
        with pytest.raises(InvalidTranslationRequestError, match="normalized"):
            validate_request_dto(request)

    def test_normalized_glossary_passes(self) -> None:
        entries = normalize_glossary(
            (
                GlossaryEntryDTO("zebra", "зебра", None, True),
                GlossaryEntryDTO("apple", "яблоко", None, True),
            )
        )
        request = _request(sections=_standard_request().sections, glossary=entries)
        validate_request_dto(request)  # must not raise


# ---------------------------------------------------------------------------
# Segment result validation (§3.5, §5.2)
# ---------------------------------------------------------------------------


class TestValidateSegmentResult:
    def test_matching_result_is_valid(self) -> None:
        source = _paragraph("sec-methods", "paragraph", 0)
        outcome = validate_segment_result(source, _result(source.paragraph_id))
        assert outcome.valid is True
        assert outcome.errors == ()
        assert outcome.warnings == ()
        assert outcome.paragraph_id == source.paragraph_id

    def test_echoed_id_mismatch_is_a_hard_error(self) -> None:
        source = _paragraph("sec-methods", "paragraph", 0)
        outcome = validate_segment_result(source, _result("f" * 64))
        assert outcome.valid is False
        assert len(outcome.errors) == 1
        assert outcome.errors[0].code == SegmentValidationErrorCode.PARAGRAPH_ID_MISMATCH
        assert outcome.errors[0].paragraph_id == source.paragraph_id

    def test_empty_translated_text_is_a_hard_error(self) -> None:
        source = _paragraph("sec-methods", "paragraph", 0)
        outcome = validate_segment_result(source, _result(source.paragraph_id, ""))
        assert outcome.valid is False
        assert any(
            issue.code == SegmentValidationErrorCode.EMPTY_TRANSLATED_TEXT
            for issue in outcome.errors
        )

    def test_whitespace_only_translated_text_is_a_hard_error(self) -> None:
        source = _paragraph("sec-methods", "paragraph", 0)
        outcome = validate_segment_result(source, _result(source.paragraph_id, " \t\n "))
        assert outcome.valid is False
        assert any(
            issue.code == SegmentValidationErrorCode.EMPTY_TRANSLATED_TEXT
            for issue in outcome.errors
        )

    def test_whitespace_source_with_whitespace_translation_is_allowed(self) -> None:
        # Emptiness is never a reason to drop coverage silently (§4.3):
        # a whitespace-only source legitimately translates to whitespace.
        source = _paragraph("sec-methods", "paragraph", 0, text="   ")
        outcome = validate_segment_result(source, _result(source.paragraph_id, " "))
        assert outcome.valid is True

    def test_warnings_never_become_hard_errors(self) -> None:
        source = _paragraph("sec-methods", "paragraph", 0)
        warnings = (
            TranslationWarningDTO(
                code=TranslationWarningCode.NUMERIC_INVARIANT_WARNING,
                message="formatting drifted",
                paragraph_id=source.paragraph_id,
            ),
            TranslationWarningDTO(
                code=TranslationWarningCode.MIXED_LANGUAGE_RESIDUAL,
                message="possible untranslated fragment",
            ),
            TranslationWarningDTO(
                code=TranslationWarningCode.TABLE_STRUCTURE_WARNING,
                message="cell counts drifted",
            ),
            TranslationWarningDTO(
                code=TranslationWarningCode.UNKNOWN_UNIT_SUFFIX,
                message="unlisted unit tail",
            ),
        )
        outcome = validate_segment_result(source, _result(source.paragraph_id, warnings=warnings))
        assert outcome.valid is True
        assert outcome.errors == ()
        assert outcome.warnings == warnings

    def test_mismatch_and_empty_text_produce_two_hard_errors(self) -> None:
        source = _paragraph("sec-methods", "paragraph", 0)
        outcome = validate_segment_result(source, _result("f" * 64, ""))
        assert outcome.valid is False
        codes = {issue.code for issue in outcome.errors}
        assert codes == {
            SegmentValidationErrorCode.PARAGRAPH_ID_MISMATCH,
            SegmentValidationErrorCode.EMPTY_TRANSLATED_TEXT,
        }

    def test_error_channel_is_structurally_distinct_from_warnings(self) -> None:
        source = _paragraph("sec-methods", "paragraph", 0)
        outcome = validate_segment_result(source, _result("f" * 64, ""))
        # Errors and warnings never share a type: hard errors are
        # ValidationIssueDTO, warnings are TranslationWarningDTO.
        assert all(type(issue).__name__ == "ValidationIssueDTO" for issue in outcome.errors)
        assert all(
            type(warning).__name__ == "TranslationWarningDTO" for warning in outcome.warnings
        )
