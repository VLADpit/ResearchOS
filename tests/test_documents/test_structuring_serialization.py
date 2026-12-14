"""Unit tests for the structuring JSON serialization contract.

No database, no PDFs, no network: everything runs on the real DTOs and the
real :class:`HeuristicSegmenter` output. The central invariant is round-trip
identity plus exact provenance preservation (offsets, raw_text, Unicode).
"""

from dataclasses import replace

import pytest

from researchos.documents.structuring import (
    ClassificationEvidence,
    HeuristicSegmenter,
    InvalidEnumValueError,
    InvalidPayloadError,
    ParagraphDTO,
    SectionClassificationDTO,
    SectionDTO,
    SectionLabel,
    SourcePageDTO,
    SourceSpan,
    StructuredDocumentDTO,
    StructuringWarningCode,
    StructuringWarningDTO,
    UnsupportedSchemaVersionError,
    check_document_provenance,
    compute_input_sha256,
    structured_document_from_json,
    structured_document_to_json,
    structuring_warnings_to_json,
)

IMRAD_TEXT = """Introduction
Scientific research requires clear structure.
We propose a method for organizing it.

Methods
We collected twelve papers from three venues.
The analysis followed standard procedures.

Results
The method works well on the sample."""

UNICODE_TEXT = """Методы
Исследование \u4f8b\u672c\u7814\u7a76 \u2014 \u00e9moji \U0001f600 and combining e\u0301.

Результаты
Tab\tseparated\rended lines stay intact."""


def _pages(*texts: str) -> list[SourcePageDTO]:
    return [SourcePageDTO(page_number=index, text=text) for index, text in enumerate(texts, 1)]


def _roundtrip(dto: StructuredDocumentDTO) -> StructuredDocumentDTO:
    """Serialize and deserialize a DTO through the public contract."""
    return structured_document_from_json(
        structured_document_to_json(dto),
        structuring_warnings_to_json(dto.warnings),
    )


def _handcrafted_document() -> StructuredDocumentDTO:
    """A DTO exercising every optional field shape by hand."""
    span = SourceSpan(page_number=1, start_offset=0, end_offset=4, raw_text="Body")
    return StructuredDocumentDTO(
        structurer_name="handcrafted",
        structurer_version="9.9.9",
        page_count=2,
        sections=(
            SectionDTO(
                section_id="sec-000-00000000",
                heading=None,
                heading_level=None,
                heading_span=None,
                classification=SectionClassificationDTO(
                    label=SectionLabel.UNCLASSIFIED,
                    method="none",
                    evidence=ClassificationEvidence.NO_HEADING_PREAMBLE,
                ),
                paragraphs=(
                    ParagraphDTO(index=0, text="First paragraph.", spans=(span,)),
                    ParagraphDTO(index=1, text="Second paragraph.", spans=()),
                ),
            ),
            SectionDTO(
                section_id="sec-001-11111111",
                heading="Methods",
                heading_level=1,
                heading_span=SourceSpan(
                    page_number=2, start_offset=0, end_offset=7, raw_text="Methods"
                ),
                classification=SectionClassificationDTO(
                    label=SectionLabel.METHODS,
                    method="alias-map-1",
                    evidence=ClassificationEvidence.ALIAS_MATCH,
                ),
                paragraphs=(
                    ParagraphDTO(
                        index=0,
                        text="Spans two pages.",
                        spans=(
                            SourceSpan(
                                page_number=1, start_offset=10, end_offset=15, raw_text="Spans"
                            ),
                            SourceSpan(
                                page_number=2, start_offset=20, end_offset=25, raw_text="pages"
                            ),
                        ),
                    ),
                ),
            ),
        ),
        warnings=(
            StructuringWarningDTO(
                code=StructuringWarningCode.NO_HEADINGS,
                message="no heading recognized",
            ),
            StructuringWarningDTO(
                code=StructuringWarningCode.PAGE_EMPTY,
                message="page 2 is empty",
                page_number=2,
            ),
        ),
    )


class TestRoundTrip:
    def test_segmenter_output_roundtrip(self) -> None:
        pages = _pages(IMRAD_TEXT)
        dto = HeuristicSegmenter().structure(pages)
        restored = _roundtrip(dto)
        assert restored == dto

    def test_empty_document_roundtrip(self) -> None:
        dto = HeuristicSegmenter().structure([])
        restored = _roundtrip(dto)
        assert restored == dto
        assert restored.sections == ()
        assert [w.code for w in restored.warnings] == [StructuringWarningCode.EMPTY_DOCUMENT.value]

    def test_handcrafted_document_roundtrip(self) -> None:
        dto = _handcrafted_document()
        assert _roundtrip(dto) == dto

    def test_multiple_sections_and_paragraphs(self) -> None:
        dto = HeuristicSegmenter().structure(_pages(IMRAD_TEXT))
        assert len(dto.sections) >= 3
        assert sum(len(s.paragraphs) for s in dto.sections) >= 3
        restored = _roundtrip(dto)
        assert [s.section_id for s in restored.sections] == [s.section_id for s in dto.sections]
        assert [[p.index for p in s.paragraphs] for s in restored.sections] == [
            [p.index for p in s.paragraphs] for s in dto.sections
        ]

    def test_heading_span_preserved(self) -> None:
        dto = HeuristicSegmenter().structure(_pages(IMRAD_TEXT))
        span = dto.sections[0].heading_span
        assert span is not None
        restored = _roundtrip(dto)
        assert restored.sections[0].heading_span == span

    def test_preamble_null_heading_preserved(self) -> None:
        dto = _handcrafted_document()
        preamble = dto.sections[0]
        assert preamble.heading is None and preamble.heading_span is None
        restored = _roundtrip(dto)
        assert restored.sections[0].heading is None
        assert restored.sections[0].heading_span is None
        assert restored.sections[0].heading_level is None

    def test_multipage_paragraph_spans_preserved(self) -> None:
        dto = _handcrafted_document()
        spans = dto.sections[1].paragraphs[0].spans
        assert {s.page_number for s in spans} == {1, 2}
        restored = _roundtrip(dto)
        assert restored.sections[1].paragraphs[0].spans == spans

    def test_unicode_cyrillic_cjk_emoji_combining(self) -> None:
        pages = _pages(UNICODE_TEXT)
        dto = HeuristicSegmenter().structure(pages)
        restored = _roundtrip(dto)
        assert restored == dto
        # Provenance still verifies against the original page text.
        check_document_provenance(pages, restored)

    def test_crlf_and_tabs_preserved(self) -> None:
        pages = _pages("Methods\r\n\tFirst\tline\r\n\tSecond line.\r\n")
        dto = HeuristicSegmenter().structure(pages)
        restored = _roundtrip(dto)
        assert restored == dto
        texts = [p.text for s in restored.sections for p in s.paragraphs]
        assert any("\r" in text and "\t" in text for text in texts)

    def test_empty_text_page_warns_and_roundtrips(self) -> None:
        pages = _pages("   \n ", "Introduction\nBody text.")
        dto = HeuristicSegmenter().structure(pages)
        restored = _roundtrip(dto)
        assert restored == dto
        assert any(w.code == StructuringWarningCode.PAGE_EMPTY.value for w in restored.warnings)

    def test_warnings_roundtrip_including_document_level(self) -> None:
        dto = _handcrafted_document()
        payload = structuring_warnings_to_json(dto.warnings)
        assert payload == [
            {"code": "no_headings", "message": "no heading recognized", "page_number": None},
            {"code": "page_empty", "message": "page 2 is empty", "page_number": 2},
        ]
        assert _roundtrip(dto) == dto


class TestDeterminism:
    def test_serialization_is_deterministic(self) -> None:
        dto = HeuristicSegmenter().structure(_pages(IMRAD_TEXT))
        assert structured_document_to_json(dto) == structured_document_to_json(dto)

    def test_identical_input_produces_identical_payload(self) -> None:
        pages = _pages(IMRAD_TEXT)
        first = structured_document_to_json(HeuristicSegmenter().structure(pages))
        second = structured_document_to_json(HeuristicSegmenter().structure(pages))
        assert first == second


def _roundtrip(dto: StructuredDocumentDTO) -> StructuredDocumentDTO:
    """Serialize and deserialize a DTO through the public contract."""
    return structured_document_from_json(
        structured_document_to_json(dto),
        structuring_warnings_to_json(dto.warnings),
    )


def _valid_payload(dto: StructuredDocumentDTO) -> dict[str, object]:
    return dict(structured_document_to_json(dto))


def _sample_dto() -> StructuredDocumentDTO:
    return HeuristicSegmenter().structure(_pages(IMRAD_TEXT))


class TestDeserializationValidation:
    def test_invalid_schema_version_rejected(self) -> None:
        payload = _valid_payload(_sample_dto())
        for version in (0, 2, 99):
            payload["schema_version"] = version
            with pytest.raises(UnsupportedSchemaVersionError):
                structured_document_from_json(payload, [])

    def test_missing_schema_version_rejected(self) -> None:
        payload = _valid_payload(_sample_dto())
        del payload["schema_version"]
        with pytest.raises(InvalidPayloadError):
            structured_document_from_json(payload, [])

    @pytest.mark.parametrize(
        "missing", ["structurer_name", "structurer_version", "page_count", "sections"]
    )
    def test_missing_root_fields_rejected(self, missing: str) -> None:
        payload = _valid_payload(_sample_dto())
        del payload[missing]
        with pytest.raises(InvalidPayloadError):
            structured_document_from_json(payload, [])

    def test_wrong_field_types_rejected(self) -> None:
        payload = _valid_payload(_sample_dto())
        payload["page_count"] = "3"
        with pytest.raises(InvalidPayloadError):
            structured_document_from_json(payload, [])
        payload = _valid_payload(_sample_dto())
        payload["structurer_name"] = 42
        with pytest.raises(InvalidPayloadError):
            structured_document_from_json(payload, [])
        payload = _valid_payload(_sample_dto())
        payload["schema_version"] = True  # bool is never a valid integer
        with pytest.raises(InvalidPayloadError):
            structured_document_from_json(payload, [])

    def test_unknown_root_key_rejected(self) -> None:
        payload = _valid_payload(_sample_dto())
        payload["unexpected"] = "value"
        with pytest.raises(InvalidPayloadError):
            structured_document_from_json(payload, [])

    def test_missing_section_fields_rejected(self) -> None:
        payload = _valid_payload(_sample_dto())
        sections = payload["sections"]
        assert isinstance(sections, list) and sections
        del sections[0]["section_id"]
        with pytest.raises(InvalidPayloadError):
            structured_document_from_json(payload, [])

    def test_invalid_enum_values_rejected(self) -> None:
        payload = _valid_payload(_sample_dto())
        sections = payload["sections"]
        assert isinstance(sections, list) and sections
        classification = sections[0]["classification"]
        assert isinstance(classification, dict)
        classification["label"] = "bogus-label"
        with pytest.raises(InvalidEnumValueError):
            structured_document_from_json(payload, [])
        classification["label"] = "abstract"
        classification["evidence"] = "bogus-evidence"
        with pytest.raises(InvalidEnumValueError):
            structured_document_from_json(payload, [])

    def test_invalid_span_rejected(self) -> None:
        payload = _valid_payload(_sample_dto())
        sections = payload["sections"]
        assert isinstance(sections, list) and sections
        paragraphs = sections[0]["paragraphs"]
        assert isinstance(paragraphs, list) and paragraphs
        spans = paragraphs[0]["spans"]
        assert isinstance(spans, list) and spans
        del spans[0]["raw_text"]
        with pytest.raises(InvalidPayloadError):
            structured_document_from_json(payload, [])
        spans[0]["start_offset"] = "0"
        with pytest.raises(InvalidPayloadError):
            structured_document_from_json(payload, [])

    def test_invalid_warning_rejected(self) -> None:
        # A handcrafted DTO guarantees at least one warning to mutate.
        dto = _handcrafted_document()
        warnings = structuring_warnings_to_json(dto.warnings)
        assert warnings
        warnings[0]["message"] = 7
        with pytest.raises(InvalidPayloadError):
            structured_document_from_json(_valid_payload(dto), warnings)

    def test_non_mapping_payload_rejected(self) -> None:
        with pytest.raises(InvalidPayloadError):
            structured_document_from_json([], [])  # type: ignore[arg-type]


class TestCanonicalHash:
    def test_deterministic_sha256(self) -> None:
        pages = _pages(IMRAD_TEXT, "second page")
        assert compute_input_sha256(pages) == compute_input_sha256(pages)
        assert len(compute_input_sha256(pages)) == 64

    def test_different_text_changes_hash(self) -> None:
        first = compute_input_sha256(_pages("identical text"))
        second = compute_input_sha256(_pages("identical text."))
        assert first != second

    def test_different_page_number_changes_hash(self) -> None:
        first = compute_input_sha256([SourcePageDTO(page_number=1, text="same")])
        second = compute_input_sha256([SourcePageDTO(page_number=2, text="same")])
        assert first != second

    def test_different_page_order_changes_hash(self) -> None:
        forward = _pages("alpha", "beta")
        reversed_pages = _pages("beta", "alpha")
        assert compute_input_sha256(forward) != compute_input_sha256(reversed_pages)

    def test_unicode_and_crlf_change_hash(self) -> None:
        lf = compute_input_sha256(_pages("line\nline"))
        crlf = compute_input_sha256(_pages("line\r\nline"))
        assert lf != crlf


class TestProvenancePreservation:
    def test_spans_still_verify_against_original_pages(self) -> None:
        pages = _pages(IMRAD_TEXT, UNICODE_TEXT)
        dto = HeuristicSegmenter().structure(pages)
        restored = _roundtrip(dto)
        check_document_provenance(pages, restored)
        # Every span survived with exact offsets and raw_text.
        assert _all_spans(restored) == _all_spans(dto)

    def test_offsets_are_code_points_not_bytes(self) -> None:
        # A CJK heading: byte length differs from code-point length, so the
        # provenance contract only holds if offsets stay code-point based.
        pages = _pages("Abstract\n\u4f8b\u672c\u7814\u7a76 \U0001f600 body text of the study.")
        dto = HeuristicSegmenter().structure(pages)
        span = dto.sections[0].heading_span
        assert span is not None
        restored = _roundtrip(dto)
        restored_span = restored.sections[0].heading_span
        assert restored_span == span
        assert pages[0].text[restored_span.start_offset : restored_span.end_offset] == (
            restored_span.raw_text
        )


def _all_spans(document: StructuredDocumentDTO) -> list[SourceSpan]:
    spans: list[SourceSpan] = []
    for section in document.sections:
        if section.heading_span is not None:
            spans.append(section.heading_span)
        for paragraph in section.paragraphs:
            spans.extend(paragraph.spans)
    return spans


class TestEnumSerializationContract:
    """Pin the exact JSON strings produced for every enum member.

    The DTO fields are plain ``str`` and serialization renders them via
    ``str(...)``; these tests guarantee that for the project's ``StrEnum``
    enums ``str(member)`` is exactly ``member.value``, so the serialized
    payload always matches the values accepted by deserialization.
    """

    def test_strenum_str_is_value_for_all_enums(self) -> None:
        for enum_cls in (SectionLabel, ClassificationEvidence, StructuringWarningCode):
            for member in enum_cls:
                assert str(member) == member.value

    @pytest.mark.parametrize("label", list(SectionLabel), ids=lambda m: m.name)
    def test_section_label_serializes_to_exact_value(self, label: SectionLabel) -> None:
        dto = _handcrafted_document()
        payload = structured_document_to_json(
            replace(
                dto,
                sections=(
                    replace(
                        dto.sections[0],
                        classification=replace(dto.sections[0].classification, label=label),
                    ),
                ),
            )
        )
        section = payload["sections"][0]
        assert isinstance(section, dict)
        assert section["classification"]["label"] == label.value

    @pytest.mark.parametrize("evidence", list(ClassificationEvidence), ids=lambda m: m.name)
    def test_classification_evidence_serializes_to_exact_value(
        self, evidence: ClassificationEvidence
    ) -> None:
        dto = _handcrafted_document()
        classification = replace(
            dto.sections[0].classification,
            evidence=evidence,
            label=SectionLabel.UNCLASSIFIED.value,
        )
        payload = structured_document_to_json(
            replace(dto, sections=(replace(dto.sections[0], classification=classification),))
        )
        section = payload["sections"][0]
        assert isinstance(section, dict)
        assert section["classification"]["evidence"] == evidence.value

    @pytest.mark.parametrize("code", list(StructuringWarningCode), ids=lambda m: m.name)
    def test_warning_code_serializes_to_exact_value(self, code: StructuringWarningCode) -> None:
        warning = StructuringWarningDTO(code=code, message="m", page_number=None)
        payload = structuring_warnings_to_json((warning,))
        assert payload == [{"code": code.value, "message": "m", "page_number": None}]
        # And the payload survives deserialization validation unchanged.
        restored = structured_document_from_json(
            structured_document_to_json(_sample_dto()), payload
        )
        assert restored.warnings == (warning,)
