"""Unit tests for the translation DTO contract, canonical hashing and strict
JSON serialization (design contract §3, §4.2, §8.2, §13.1).

No database, no network, no provider: everything runs on the real DTOs. The
central invariants are deterministic positional identity, canonical hashing,
lossless round-trip and strict rejection of malformed payloads.
"""

import pytest

from researchos.documents.structuring.dto import SectionLabel, SourceSpan
from researchos.documents.translation import (
    InvalidEnumValueError,
    InvalidPayloadError,
    ParagraphContextDTO,
    PreservationFlagsDTO,
    TranslationParagraphDTO,
    TranslationRequestDTO,
    TranslationResultDTO,
    TranslationSectionDTO,
    TranslationSegmentDTO,
    TranslationWarningCode,
    TranslationWarningDTO,
    compute_input_sha256,
    compute_paragraph_id,
    glossary_entry_from_json,
    glossary_entry_to_json,
    translation_request_from_json,
    translation_request_to_json,
    translation_result_from_json,
    translation_result_to_json,
    translation_segment_from_json,
    translation_segment_to_json,
    translation_warning_to_json,
)
from researchos.documents.translation.glossary import GlossaryEntryDTO

SOURCE_ID = 42
SPAN = SourceSpan(page_number=1, start_offset=0, end_offset=5, raw_text="Intro")


def _paragraph_id(section_id: str, kind: str, index: int) -> str:
    return compute_paragraph_id(SOURCE_ID, section_id, kind, index)


def _flags() -> PreservationFlagsDTO:
    return PreservationFlagsDTO(
        numbers_preserved=True,
        citations_preserved=True,
        formulas_preserved=True,
        unicode_preserved=False,
    )


def _paragraph(
    section_id: str = "sec-001",
    kind: str = "paragraph",
    index: int = 0,
    text: str = "We collected data.",
    context: ParagraphContextDTO | None = None,
) -> TranslationParagraphDTO:
    return TranslationParagraphDTO(
        paragraph_id=_paragraph_id(section_id, kind, index),
        kind=kind,
        index=index,
        text=text,
        spans=(SPAN,),
        context=context,
    )


def _request(
    sections: tuple[TranslationSectionDTO, ...] | None = None,
    glossary: tuple[GlossaryEntryDTO, ...] = (),
) -> TranslationRequestDTO:
    if sections is None:
        sections = (
            TranslationSectionDTO(
                section_id="sec-001",
                heading="Methods",
                heading_span=SPAN,
                label=SectionLabel.METHODS.value,
                paragraphs=(_paragraph(text="We collected twelve papers."),),
            ),
        )
    return TranslationRequestDTO(
        source_extraction_id=SOURCE_ID,
        source_language="en",
        target_language="ru",
        sections=sections,
        glossary=glossary,
        input_sha256=compute_input_sha256(SOURCE_ID, sections, glossary),
    )


def _full_request() -> TranslationRequestDTO:
    """A request exercising every optional field shape, Unicode and a
    glossary snapshot."""
    context = ParagraphContextDTO(
        section_heading="Методы",
        section_label=SectionLabel.METHODS.value,
        previous_paragraph_text="Предисловие.",
        next_paragraph_text=None,
        prev_translated_text="Мы собрали данные.",
    )
    glossary = (
        GlossaryEntryDTO(
            source_term="embedding",
            target_term="эмбеддинг",
            description=None,
            case_sensitive=True,
        ),
    )
    sections = (
        TranslationSectionDTO(
            section_id="sec-preamble",
            heading=None,
            heading_span=None,
            label=SectionLabel.UNCLASSIFIED.value,
            paragraphs=(
                _paragraph(
                    section_id="sec-preamble",
                    index=0,
                    text="Ünïcödé — émoji 😀 and combining é stay intact.",
                    context=context,
                ),
            ),
        ),
        TranslationSectionDTO(
            section_id="sec-methods",
            heading="Methods",
            heading_span=None,
            label=SectionLabel.METHODS.value,
            paragraphs=(
                _paragraph(section_id="sec-methods", kind="heading", index=-1, text="Methods"),
                _paragraph(section_id="sec-methods", index=0, text="Body text."),
            ),
        ),
    )
    return _request(sections=sections, glossary=glossary)


# ---------------------------------------------------------------------------
# Segment identity (§4.2)
# ---------------------------------------------------------------------------


class TestParagraphIdentity:
    def test_identity_is_full_64_hex_lowercase(self) -> None:
        value = compute_paragraph_id(SOURCE_ID, "sec-001", "paragraph", 0)
        assert len(value) == 64
        assert value == value.lower()
        int(value, 16)  # raises when the digest is not hex

    def test_identity_is_deterministic(self) -> None:
        first = compute_paragraph_id(SOURCE_ID, "sec-001", "paragraph", 3)
        second = compute_paragraph_id(SOURCE_ID, "sec-001", "paragraph", 3)
        assert first == second

    def test_heading_and_paragraph_never_collide(self) -> None:
        heading = compute_paragraph_id(SOURCE_ID, "sec-001", "heading", -1)
        paragraph = compute_paragraph_id(SOURCE_ID, "sec-001", "paragraph", -1)
        assert heading != paragraph

    def test_identity_differs_by_section(self) -> None:
        first = compute_paragraph_id(SOURCE_ID, "sec-001", "paragraph", 0)
        second = compute_paragraph_id(SOURCE_ID, "sec-002", "paragraph", 0)
        assert first != second

    def test_identity_differs_by_source_extraction(self) -> None:
        first = compute_paragraph_id(SOURCE_ID, "sec-001", "paragraph", 0)
        second = compute_paragraph_id(SOURCE_ID + 1, "sec-001", "paragraph", 0)
        assert first != second

    def test_identity_is_position_based(self) -> None:
        # Text is not part of the key: equal coordinates always yield the
        # same id regardless of any paragraph text.
        assert compute_paragraph_id(SOURCE_ID, "s", "paragraph", 0) == compute_paragraph_id(
            SOURCE_ID, "s", "paragraph", 0
        )


# ---------------------------------------------------------------------------
# Canonical input hashing (§8.2)
# ---------------------------------------------------------------------------


class TestInputSha256:
    def test_digest_is_64_hex_lowercase(self) -> None:
        digest = compute_input_sha256(SOURCE_ID, _request().sections, ())
        assert len(digest) == 64
        assert digest == digest.lower()
        int(digest, 16)

    def test_empty_glossary_hashes_without_error(self) -> None:
        digest = compute_input_sha256(SOURCE_ID, (), ())
        assert len(digest) == 64

    def test_text_change_changes_digest(self) -> None:
        sections_b = (
            TranslationSectionDTO(
                section_id="sec-001",
                heading="Methods",
                heading_span=SPAN,
                label=SectionLabel.METHODS.value,
                paragraphs=(_paragraph(text="We collected thirteen papers."),),
            ),
        )
        assert compute_input_sha256(SOURCE_ID, _request().sections, ()) != (
            compute_input_sha256(SOURCE_ID, sections_b, ())
        )

    def test_span_raw_text_is_excluded_from_digest(self) -> None:
        # §8.2: spans hash only offsets; raw_text is provably redundant and
        # excluded, so it cannot change the digest.
        base = TranslationSectionDTO(
            section_id="sec-001",
            heading="Methods",
            heading_span=SourceSpan(
                page_number=1, start_offset=0, end_offset=7, raw_text="Methods"
            ),
            label=SectionLabel.METHODS.value,
            paragraphs=(),
        )
        tampered = TranslationSectionDTO(
            section_id="sec-001",
            heading="Methods",
            heading_span=SourceSpan(
                page_number=1, start_offset=0, end_offset=7, raw_text="WRONG!!!"
            ),
            label=SectionLabel.METHODS.value,
            paragraphs=(),
        )
        assert compute_input_sha256(SOURCE_ID, (base,), ()) == compute_input_sha256(
            SOURCE_ID, (tampered,), ()
        )

    def test_glossary_order_is_significant(self) -> None:
        entry_a = GlossaryEntryDTO("alpha", "альфа", None, True)
        entry_b = GlossaryEntryDTO("beta", "бета", None, True)
        assert compute_input_sha256(SOURCE_ID, (), (entry_a, entry_b)) != (
            compute_input_sha256(SOURCE_ID, (), (entry_b, entry_a))
        )

    def test_unicode_text_hashes_cleanly(self) -> None:
        sections = (
            TranslationSectionDTO(
                section_id="s1",
                heading=None,
                heading_span=None,
                label=SectionLabel.UNCLASSIFIED.value,
                paragraphs=(_paragraph(section_id="s1", text="Метод §7 — тире."),),
            ),
        )
        assert len(compute_input_sha256(SOURCE_ID, sections, ())) == 64

    def test_digest_matches_full_request_input_sha256(self) -> None:
        request = _full_request()
        assert request.input_sha256 == compute_input_sha256(
            request.source_extraction_id, request.sections, request.glossary
        )


# ---------------------------------------------------------------------------
# JSON round-trip
# ---------------------------------------------------------------------------


class TestJsonRoundTrip:
    def test_request_round_trip_preserves_everything(self) -> None:
        request = _full_request()
        restored = translation_request_from_json(translation_request_to_json(request))
        assert restored == request

    def test_request_round_trip_preserves_unicode_verbatim(self) -> None:
        payload = translation_request_to_json(_full_request())
        preamble_text = payload["sections"][0]["paragraphs"][0]["text"]
        assert preamble_text == "Ünïcödé — émoji 😀 and combining é stay intact."

    def test_segment_round_trip_preserves_flags_and_warnings(self) -> None:
        segment = TranslationSegmentDTO(
            paragraph_id=_paragraph_id("sec-001", "paragraph", 0),
            translated_text="Мы собрали двенадцать статей [12].",
            preservation=_flags(),
            warnings=(
                TranslationWarningDTO(
                    code=TranslationWarningCode.NUMERIC_INVARIANT_WARNING,
                    message="number formatting drifted",
                    paragraph_id=_paragraph_id("sec-001", "paragraph", 0),
                ),
                TranslationWarningDTO(
                    code=TranslationWarningCode.GLOSSARY_TERM_SUBSTITUTION,
                    message="inflected rendering used",
                ),
            ),
        )
        restored = translation_segment_from_json(translation_segment_to_json(segment))
        assert restored == segment

    def test_result_round_trip_preserves_run_metadata(self) -> None:
        result = TranslationResultDTO(
            run_id=7,
            provider_name="openai-compat",
            provider_version="1.0.0",
            model_name="gpt-4o-mini",
            segments=(
                TranslationSegmentDTO(
                    paragraph_id=_paragraph_id("sec-001", "paragraph", 0),
                    translated_text="Перевод.",
                    preservation=_flags(),
                    warnings=(),
                ),
            ),
            warnings=(
                TranslationWarningDTO(
                    code=TranslationWarningCode.TABLE_STRUCTURE_WARNING,
                    message="cell counts drifted",
                ),
            ),
        )
        restored = translation_result_from_json(translation_result_to_json(result))
        assert restored == result

    def test_glossary_entry_round_trip(self) -> None:
        entry = GlossaryEntryDTO(
            source_term="embedding",
            target_term="эмбеддинг",
            description="keep untranslated in code spans",
            case_sensitive=False,
        )
        assert glossary_entry_from_json(glossary_entry_to_json(entry)) == entry

    def test_glossary_entry_null_description_is_preserved(self) -> None:
        entry = GlossaryEntryDTO("model", "модель", None, True)
        payload = glossary_entry_to_json(entry)
        assert payload["description"] is None
        assert glossary_entry_from_json(payload) == entry


# ---------------------------------------------------------------------------
# Strict rejection of malformed payloads
# ---------------------------------------------------------------------------


class TestStrictRequestDeserialization:
    def test_missing_required_field_is_rejected(self) -> None:
        payload = translation_request_to_json(_request())
        del payload["input_sha256"]
        with pytest.raises(InvalidPayloadError, match="input_sha256"):
            translation_request_from_json(payload)

    def test_unknown_top_level_field_is_rejected(self) -> None:
        payload = translation_request_to_json(_request())
        payload["extra"] = True
        with pytest.raises(InvalidPayloadError, match="unknown fields"):
            translation_request_from_json(payload)

    def test_unknown_section_field_is_rejected(self) -> None:
        payload = translation_request_to_json(_request())
        payload["sections"][0]["level"] = 1
        with pytest.raises(InvalidPayloadError, match="unknown fields"):
            translation_request_from_json(payload)

    def test_unknown_paragraph_field_is_rejected(self) -> None:
        payload = translation_request_to_json(_request())
        payload["sections"][0]["paragraphs"][0]["translation"] = "перевод"
        with pytest.raises(InvalidPayloadError, match="unknown fields"):
            translation_request_from_json(payload)

    def test_bool_is_not_an_integer(self) -> None:
        payload = translation_request_to_json(_request())
        payload["source_extraction_id"] = True
        with pytest.raises(InvalidPayloadError, match="integer"):
            translation_request_from_json(payload)

    def test_wrong_language_is_rejected(self) -> None:
        payload = translation_request_to_json(_request())
        payload["target_language"] = "de"
        with pytest.raises(InvalidEnumValueError):
            translation_request_from_json(payload)

    def test_invalid_segment_kind_is_rejected(self) -> None:
        payload = translation_request_to_json(_request())
        payload["sections"][0]["paragraphs"][0]["kind"] = "table"
        with pytest.raises(InvalidEnumValueError, match="kind"):
            translation_request_from_json(payload)

    def test_invalid_section_label_is_rejected(self) -> None:
        payload = translation_request_to_json(_request())
        payload["sections"][0]["label"] = "not-a-label"
        with pytest.raises(InvalidEnumValueError, match="label"):
            translation_request_from_json(payload)

    def test_invalid_context_label_is_rejected(self) -> None:
        payload = translation_request_to_json(_full_request())
        payload["sections"][0]["paragraphs"][0]["context"]["section_label"] = "bogus"
        with pytest.raises(InvalidEnumValueError, match="label"):
            translation_request_from_json(payload)

    def test_payload_must_be_an_object(self) -> None:
        with pytest.raises(InvalidPayloadError):
            translation_request_from_json(["not", "an", "object"])


class TestStrictGlossaryDeserialization:
    def test_non_boolean_case_sensitive_is_rejected(self) -> None:
        # case_sensitive is boolean-only; ints never coerce.
        with pytest.raises(InvalidPayloadError, match="boolean"):
            glossary_entry_from_json(
                {
                    "source_term": "a",
                    "target_term": "б",
                    "description": None,
                    "case_sensitive": 1,
                }
            )

    def test_unknown_glossary_field_is_rejected(self) -> None:
        with pytest.raises(InvalidPayloadError, match="unknown fields"):
            glossary_entry_from_json(
                {
                    "source_term": "a",
                    "target_term": "б",
                    "description": None,
                    "case_sensitive": True,
                    "notes": "extra",
                }
            )

    def test_missing_source_term_is_rejected(self) -> None:
        with pytest.raises(InvalidPayloadError, match="source_term"):
            glossary_entry_from_json(
                {"target_term": "б", "description": None, "case_sensitive": True}
            )


class TestStrictSegmentDeserialization:
    def _segment_payload(self) -> dict[str, object]:
        return translation_segment_to_json(
            TranslationSegmentDTO(
                paragraph_id="a" * 64,
                translated_text="Текст.",
                preservation=_flags(),
                warnings=(),
            )
        )

    def test_missing_translated_text_is_rejected(self) -> None:
        payload = self._segment_payload()
        del payload["translated_text"]
        with pytest.raises(InvalidPayloadError, match="translated_text"):
            translation_segment_from_json(payload)

    def test_unknown_segment_field_is_rejected(self) -> None:
        payload = self._segment_payload()
        payload["confidence"] = 0.9
        with pytest.raises(InvalidPayloadError, match="unknown fields"):
            translation_segment_from_json(payload)

    def test_unknown_preservation_flag_is_rejected(self) -> None:
        payload = self._segment_payload()
        payload["preservation"]["tables_preserved"] = True
        with pytest.raises(InvalidPayloadError, match="unknown fields"):
            translation_segment_from_json(payload)

    def test_non_boolean_preservation_flag_is_rejected(self) -> None:
        payload = self._segment_payload()
        payload["preservation"]["numbers_preserved"] = "yes"
        with pytest.raises(InvalidPayloadError, match="boolean"):
            translation_segment_from_json(payload)

    def test_warning_without_paragraph_id_serializes_as_none(self) -> None:
        payload = translation_warning_to_json(
            TranslationWarningDTO(code=TranslationWarningCode.FORMULA_WARNING, message="drift")
        )
        assert payload["paragraph_id"] is None
