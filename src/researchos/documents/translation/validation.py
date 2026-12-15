"""Pure domain validation of translation DTOs (design contract §4, §6, §10).

Everything here is a pure function: no database, no provider, no I/O — fully
unit-testable. Three layers live in this module:

- request-level invariants (:func:`validate_request_dto`): fixed language
  pair, digest formats, segment identity recomputation (§4.2), kind/index
  coherence (mirroring ``ck_translated_segments_kind_index``), per-section
  uniqueness (mirroring ``uq_translated_segments_position``) and glossary
  normalization (§6.1);
- the expected-segment set and total order (:func:`compute_expected_segments`,
  §4.3) used by resume and the completion gate;
- per-segment result validation (:func:`validate_segment_result`): the
  provider result must echo the requested ``paragraph_id`` and carry
  translated text; hard errors and warnings are strictly separated (§5.2).

The numeric/citation/formula invariant checks (§5.4, §10.3–10.5) belong to
the separate numeric-validation module of the milestone and are intentionally
not implemented here.
"""

from dataclasses import dataclass
from typing import Final

from ..structuring.dto import SectionLabel
from .dto import (
    SHA256_HEX_PATTERN,
    SOURCE_LANGUAGE,
    TARGET_LANGUAGE,
    SegmentValidationErrorCode,
    SegmentValidationResultDTO,
    TranslationParagraphDTO,
    TranslationRequestDTO,
    TranslationSectionDTO,
    TranslationSegmentDTO,
    ValidationIssueDTO,
    compute_paragraph_id,
)
from .exceptions import InvalidTranslationRequestError
from .glossary import normalize_glossary

_HEADING_KIND: Final = "heading"
_PARAGRAPH_KIND: Final = "paragraph"
_HEADING_INDEX: Final = -1


@dataclass(frozen=True, slots=True)
class ExpectedSegment:
    """One element of the expected segment set in total order (§4.3).

    Attributes:
        section_position: 0-based index of the section in the artifact.
        kind: ``"heading"`` or ``"paragraph"``.
        paragraph_index: ``-1`` for the heading, ``0..n-1`` for paragraphs.
        paragraph_id: Full 64-hex positional identity key (§4.2).
    """

    section_position: int
    kind: str
    paragraph_index: int
    paragraph_id: str


def validate_request_dto(request: TranslationRequestDTO) -> None:
    """Verify the hard domain invariants of *request* (§3, §4, §6).

    Raises :class:`~researchos.documents.translation.exceptions.
    InvalidTranslationRequestError` when any invariant is violated. Messages
    are generic and never embed untrusted document content. Enforced:

    - the fixed milestone language pair (``en`` -> ``ru``);
    - ``input_sha256`` is a 64-lowercase-hex digest (§8.1 CHECK);
    - section ids are unique and section labels are valid
      :class:`SectionLabel` values;
    - every paragraph carries a valid kind, a coherent index (``-1`` iff
      heading, else ``>= 0``) and a 64-hex ``paragraph_id`` that exactly
      equals :func:`compute_paragraph_id` of its artifact coordinates (§4.2);
    - a section carries at most one heading segment and no duplicate
      paragraph indexes (mirrors ``uq_translated_segments_position``);
    - context section labels are valid ``SectionLabel`` values;
    - the glossary snapshot is already normalized (§6.1).
    """
    if request.source_language != SOURCE_LANGUAGE or request.target_language != TARGET_LANGUAGE:
        raise InvalidTranslationRequestError("translation request must use the fixed en→ru pair")
    if not SHA256_HEX_PATTERN.match(request.input_sha256):
        raise InvalidTranslationRequestError("input_sha256 must be a 64-character lowercase hex")

    seen_section_ids: set[str] = set()
    for section in request.sections:
        if section.section_id in seen_section_ids:
            raise InvalidTranslationRequestError("duplicate section_id in translation request")
        seen_section_ids.add(section.section_id)
        _validate_section_label(section.label)
        _validate_section_body(request.source_extraction_id, section)

    if request.glossary != normalize_glossary(request.glossary):
        raise InvalidTranslationRequestError("glossary snapshot must be normalized")


def _validate_section_label(label: str) -> None:
    try:
        SectionLabel(label)
    except ValueError as exc:
        raise InvalidTranslationRequestError("section carries an invalid label") from exc


def _validate_section_body(source_extraction_id: int, section: TranslationSectionDTO) -> None:
    heading_count = 0
    paragraph_indexes: set[int] = set()
    for paragraph in section.paragraphs:
        _validate_paragraph_identity(source_extraction_id, section.section_id, paragraph)
        if paragraph.kind == _HEADING_KIND:
            heading_count += 1
        elif paragraph.index in paragraph_indexes:
            raise InvalidTranslationRequestError("duplicate paragraph index in one section")
        else:
            paragraph_indexes.add(paragraph.index)
    if heading_count > 1:
        raise InvalidTranslationRequestError("section carries more than one heading segment")


def _validate_paragraph_identity(
    source_extraction_id: int, section_id: str, paragraph: TranslationParagraphDTO
) -> None:
    if paragraph.kind == _HEADING_KIND:
        if paragraph.index != _HEADING_INDEX:
            raise InvalidTranslationRequestError("heading segment must carry index -1")
    elif paragraph.kind == _PARAGRAPH_KIND:
        if paragraph.index < 0:
            raise InvalidTranslationRequestError(
                "paragraph segment must carry a non-negative index"
            )
    else:
        raise InvalidTranslationRequestError("segment carries an invalid kind")
    if not SHA256_HEX_PATTERN.match(paragraph.paragraph_id):
        raise InvalidTranslationRequestError("paragraph_id must be a 64-character lowercase hex")
    expected_id = compute_paragraph_id(
        source_extraction_id, section_id, paragraph.kind, paragraph.index
    )
    if paragraph.paragraph_id != expected_id:
        raise InvalidTranslationRequestError("paragraph_id does not match its artifact coordinates")
    if paragraph.context is not None:
        _validate_section_label(paragraph.context.section_label)


def compute_expected_segments(
    request: TranslationRequestDTO,
) -> tuple[ExpectedSegment, ...]:
    """Compute the expected segment set of *request* in total order (§4.3).

    For every section in artifact order: exactly one ``heading`` segment iff
    ``section.heading is not None`` (the preamble carries no heading and
    contributes no heading segment), then one ``paragraph`` segment per
    paragraph by index. A heading-only section contributes exactly its
    heading; a section with neither heading nor paragraphs contributes
    nothing. The result is sorted by ``(section_position, paragraph_index)``
    which is total and tie-free; each element carries its §4.2 identity key.
    """
    expected: list[ExpectedSegment] = []
    for position, section in enumerate(request.sections):
        if section.heading is not None:
            expected.append(
                ExpectedSegment(
                    section_position=position,
                    kind=_HEADING_KIND,
                    paragraph_index=_HEADING_INDEX,
                    paragraph_id=compute_paragraph_id(
                        request.source_extraction_id, section.section_id, _HEADING_KIND, -1
                    ),
                )
            )
        for paragraph in section.paragraphs:
            if paragraph.kind == _HEADING_KIND:
                continue
            expected.append(
                ExpectedSegment(
                    section_position=position,
                    kind=_PARAGRAPH_KIND,
                    paragraph_index=paragraph.index,
                    paragraph_id=paragraph.paragraph_id,
                )
            )
    return tuple(expected)


def validate_segment_result(
    source: TranslationParagraphDTO,
    result: TranslationSegmentDTO,
) -> SegmentValidationResultDTO:
    """Validate one provider result against its source segment (§3.5, §5.2).

    Hard errors (segment is rejected, bounded retry, then run failure):

    - the result echoes a ``paragraph_id`` different from the requested
      segment's identity key (``paragraph_id_mismatch``);
    - the translated text is empty or whitespace-only although the source
      segment carries content (``empty_translated_text``). A whitespace-only
      source segment legitimately translates to whitespace-only text and is
      never rejected for emptiness (emptiness is never a reason to drop
      coverage silently, §4.3).

    Warnings carried by the provider result are passed through unchanged and
    can never turn the segment invalid: warnings and hard errors are distinct
    channels by type.
    """
    errors: list[ValidationIssueDTO] = []
    if result.paragraph_id != source.paragraph_id:
        errors.append(
            ValidationIssueDTO(
                code=SegmentValidationErrorCode.PARAGRAPH_ID_MISMATCH,
                message="provider result echoes a paragraph_id different from the request",
                paragraph_id=source.paragraph_id,
            )
        )
    if not result.translated_text.strip() and source.text.strip():
        errors.append(
            ValidationIssueDTO(
                code=SegmentValidationErrorCode.EMPTY_TRANSLATED_TEXT,
                message="provider result carries no translated text for a non-empty segment",
                paragraph_id=source.paragraph_id,
            )
        )
    return SegmentValidationResultDTO(
        paragraph_id=source.paragraph_id,
        valid=not errors,
        errors=tuple(errors),
        warnings=tuple(result.warnings),
    )
