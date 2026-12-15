"""Internal data transfer objects of the EN→RU translation engine.

These DTOs are the contract between the future ``TranslationService``, the
``TranslationProvider`` implementations and the translation worker
(``docs/translation_design.md`` §3). They depend only on the standard library
plus the read-only public contract of ``documents.structuring``
(:class:`~researchos.documents.structuring.dto.SourceSpan` and
:class:`~researchos.documents.structuring.dto.SectionLabel`); no ORM models,
no FastAPI, no LLM SDKs. Every field is JSON-friendly and the DTOs are
immutable (frozen dataclasses) so results can be compared, hashed and
serialized without loss (same convention as ``documents/structuring/dto.py``).

Strict JSON round-trip is part of the contract: unknown keys, missing fields,
wrong types and invalid enum values are rejected, never coerced or discarded
(mirroring ``documents/structuring/serialization.py``). Cross-field domain
invariants — segment identity recomputation, kind/index coherence, fixed
language pair, glossary normalization — live in ``translation.validation``.
"""

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final

from ..structuring.dto import SectionLabel, SourceSpan
from .exceptions import InvalidEnumValueError, InvalidPayloadError
from .glossary import GlossaryEntryDTO, glossary_entry_from_json, glossary_entry_to_json

#: Fixed source language of this milestone (design contract, hard constraint).
SOURCE_LANGUAGE: Final = "en"
#: Fixed target language of this milestone (design contract, hard constraint).
TARGET_LANGUAGE: Final = "ru"

#: Format of every persisted/dedicated SHA-256 digest (``input_sha256``,
#: ``paragraph_id``): 64 lowercase hex characters (§4.2, §8.1).
SHA256_HEX_PATTERN: Final = re.compile(r"^[0-9a-f]{64}$")

#: Valid segment kinds (§3.3, §4.3). Kept as a plain frozenset because the
#: DTO layer must stay free of ORM dependencies (``models.SegmentKind``
#: mirrors the same values).
SEGMENT_KINDS: Final[frozenset[str]] = frozenset({"heading", "paragraph"})


class TranslationWarningCode(StrEnum):
    """Stable machine-readable warning codes emitted per segment or run (§3.7).

    Codes are part of the warning contract: existing values must never be
    renamed or repurposed. The set is additive by design — new warnings may be
    introduced, existing ones never removed silently.
    """

    NUMERIC_INVARIANT_WARNING = "numeric_invariant_warning"
    CITATION_MARKER_WARNING = "citation_marker_warning"
    FORMULA_WARNING = "formula_warning"
    GLOSSARY_TERM_SUBSTITUTION = "glossary_term_substitution"
    MIXED_LANGUAGE_RESIDUAL = "mixed_language_residual"
    TABLE_STRUCTURE_WARNING = "table_structure_warning"
    UNPARSED_NUMERIC_SPAN = "unparsed_numeric_span"
    UNKNOWN_UNIT_SUFFIX = "unknown_unit_suffix"


class SegmentValidationErrorCode(StrEnum):
    """Stable codes of hard per-segment validation failures (§5.2, §10).

    Additive proposal: the design contract defines only run-level error codes
    (§11.2); these per-segment codes are introduced here as the DTO-level
    vocabulary and map to the run-level ``validation_permanent`` after the
    bounded per-segment retry budget is exhausted. Existing values must never
    be renamed.
    """

    #: The provider result echoes a ``paragraph_id`` different from the
    #: requested segment's identity key.
    PARAGRAPH_ID_MISMATCH = "paragraph_id_mismatch"
    #: The translated text is empty (or whitespace-only) although the source
    #: segment carries content.
    EMPTY_TRANSLATED_TEXT = "empty_translated_text"


# ---------------------------------------------------------------------------
# DTO contracts (§3)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TranslationWarningDTO:
    """A structured, non-fatal translation warning (§3.7).

    Attributes:
        code: Stable machine-readable :class:`TranslationWarningCode` value.
        message: Safe human-readable description; persisted and displayed.
        paragraph_id: The segment the warning is scoped to, or ``None`` for
            run-level warnings.
    """

    code: str
    message: str
    paragraph_id: str | None = None


@dataclass(frozen=True, slots=True)
class ValidationIssueDTO:
    """A structured hard validation error for one segment.

    Hard errors reject the segment (bounded per-segment retry, then run
    failure); they are never downgraded to warnings. Kept as a separate type
    from :class:`TranslationWarningDTO` so the two channels can never be
    confused structurally.

    Attributes:
        code: Stable machine-readable :class:`SegmentValidationErrorCode`
            value.
        message: Safe human-readable description; never embeds untrusted
            provider output verbatim.
        paragraph_id: The segment the error is scoped to, or ``None``.
    """

    code: str
    message: str
    paragraph_id: str | None = None


@dataclass(frozen=True, slots=True)
class PreservationFlagsDTO:
    """Provider claims about the invariants it preserved (§3.5).

    Flags are *claims* only: every invariant is re-verified independently by
    the validation layer (§10). The key set is closed by contract — anything
    beyond these four claims is a contract violation, not a silent extra.

    Attributes:
        numbers_preserved: Numeric tokens preserved per the §5.4 grammar.
        citations_preserved: Bracketed citation markers preserved exactly.
        formulas_preserved: Delimited formula spans preserved verbatim.
        unicode_preserved: Non-ASCII content preserved without normalization.
    """

    numbers_preserved: bool
    citations_preserved: bool
    formulas_preserved: bool
    unicode_preserved: bool


@dataclass(frozen=True, slots=True)
class ParagraphContextDTO:
    """Read-only neighboring context of one segment (§3.4).

    Context disambiguates pronouns and terminology for the provider; it never
    replaces the segment being translated and is never part of the segment's
    identity. ``previous_paragraph_text``/``next_paragraph_text`` follow the
    total order of §4.3 (heading segments included); ``prev_translated_text``
    is the committed rolling translation of the immediately preceding segment
    of this run, read fresh from PostgreSQL before every provider call.

    Attributes:
        section_heading: Heading of the owning section, or ``None`` (preamble).
        section_label: Normalized SectionLabel value.
        previous_paragraph_text: Text of the segment immediately preceding
            this one in the total order; ``None`` only for the very first
            segment of the document.
        next_paragraph_text: Text of the segment immediately following in the
            total order (cross-section boundary included); ``None`` for the
            last segment.
        prev_translated_text: Translated text of the preceding segment of
            this run; ``None`` for the first segment.
    """

    section_heading: str | None
    section_label: str
    previous_paragraph_text: str | None
    next_paragraph_text: str | None
    prev_translated_text: str | None


@dataclass(frozen=True, slots=True)
class TranslationParagraphDTO:
    """One translatable segment of the reconstructed document (§3.3).

    Attributes:
        paragraph_id: Full 64-hex positional identity key (§4.2), computed by
            :func:`compute_paragraph_id`.
        kind: ``"heading"`` or ``"paragraph"`` (:data:`SEGMENT_KINDS`).
        index: 0-based position within its section; ``-1`` for the heading
            kind, ``0..n-1`` for paragraphs (mirrors the DB CHECK
            ``ck_translated_segments_kind_index``).
        text: Verbatim source text; never normalized or re-tokenized (§5.3).
        spans: Provenance spans copied verbatim from the artifact (§4.4).
        context: Neighboring context, or ``None`` when not assembled.
    """

    paragraph_id: str
    kind: str
    index: int
    text: str
    spans: tuple[SourceSpan, ...]
    context: ParagraphContextDTO | None


@dataclass(frozen=True, slots=True)
class TranslationSectionDTO:
    """One section of the reconstructed document (§3.2).

    Attributes:
        section_id: Stable deterministic section id from the artifact.
        heading: Original heading text verbatim, or ``None`` for the preamble.
        heading_span: Provenance of the heading, or ``None``.
        label: Normalized SectionLabel value.
        paragraphs: Ordered paragraphs of the section body; a heading with no
            body yields an empty tuple.
    """

    section_id: str
    heading: str | None
    heading_span: SourceSpan | None
    label: str
    paragraphs: tuple[TranslationParagraphDTO, ...]


@dataclass(frozen=True, slots=True)
class TranslationRequestDTO:
    """Input of one translation run, fully derived from the source artifact
    (§3.1).

    Attributes:
        source_extraction_id: PK of the source ``StructuredExtraction``.
        source_language: ``"en"`` — fixed for this milestone.
        target_language: ``"ru"`` — fixed for this milestone.
        sections: Ordered sections of the reconstructed document.
        glossary: Normalized glossary snapshot (§6.1); may be empty.
        input_sha256: Canonical hash of the run input (§8.2), computed by
            :func:`compute_input_sha256`.
    """

    source_extraction_id: int
    source_language: str
    target_language: str
    sections: tuple[TranslationSectionDTO, ...]
    glossary: tuple[GlossaryEntryDTO, ...]
    input_sha256: str


@dataclass(frozen=True, slots=True)
class TranslationSegmentDTO:
    """Provider output for exactly one segment (§3.5).

    This is the only DTO a provider call returns; it never bundles a
    document-level aggregate.

    Attributes:
        paragraph_id: Echoed identity key of the requested segment; a value
            different from the requested one is a hard validation error.
        translated_text: Russian translation of the segment text.
        preservation: Provider claims about preserved invariants; flags are
            re-verified independently (§10).
        warnings: Non-fatal warnings raised by this single call, scoped to
            this segment.
    """

    paragraph_id: str
    translated_text: str
    preservation: PreservationFlagsDTO
    warnings: tuple[TranslationWarningDTO, ...]


@dataclass(frozen=True, slots=True)
class SegmentValidationResultDTO:
    """Outcome of validating one provider result against its source segment.

    Hard errors (``errors``) reject the segment; warnings (``warnings``) never
    reject anything (§5.2). The two channels are structurally distinct types
    so a warning can never be mistaken for a failure and vice versa.

    Attributes:
        paragraph_id: Identity key of the validated (requested) segment.
        valid: ``True`` iff ``errors`` is empty.
        errors: Hard validation errors; empty on success.
        warnings: Non-fatal warnings carried over from the provider result.
    """

    paragraph_id: str
    valid: bool
    errors: tuple[ValidationIssueDTO, ...]
    warnings: tuple[TranslationWarningDTO, ...]


@dataclass(frozen=True, slots=True)
class TranslationResultDTO:
    """Service-level aggregate of one run (§3.6) — never provider output.

    Produced by ``TranslationService`` from the persisted state of all
    segments in total order; a single provider call can never produce this
    type.

    Attributes:
        run_id: The translation run this aggregate describes.
        provider_name: Stable provider identifier taken from the run row.
        provider_version: Exact provider version taken from the run row.
        model_name: Effective model taken from the run row.
        segments: One entry per segment in total order (§4.3); complete only
            for a ``completed`` run.
        warnings: Segment warnings plus run-level warnings (e.g. glossary
            consistency §6.2).
    """

    run_id: int
    provider_name: str
    provider_version: str
    model_name: str
    segments: tuple[TranslationSegmentDTO, ...]
    warnings: tuple[TranslationWarningDTO, ...]


# ---------------------------------------------------------------------------
# Identity and canonical hashing (§4.2, §8.2)
# ---------------------------------------------------------------------------


def _canonical_sha256(payload: Any) -> str:
    """Hash *payload* with the canonical encoding shared by ``input_sha256``
    and ``paragraph_id`` (§4.2, §8.2): JSON with ``ensure_ascii=False``,
    sorted keys, compact separators, UTF-8, then the SHA-256 hexdigest."""
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def compute_paragraph_id(
    source_extraction_id: int,
    section_id: str,
    kind: str,
    paragraph_index: int,
) -> str:
    """Compute the full 64-hex positional identity key of one segment (§4.2).

    The key hashes exactly the immutable artifact coordinates
    ``{source_extraction_id, section_id, kind, paragraph_index}`` — never the
    paragraph text — so identity stays stable by construction and distinct
    segments never collide through equal text. Kind and index spaces are
    disjoint: a heading is ``(kind='heading', index=-1)``, paragraphs occupy
    ``0..n-1``.
    """
    return _canonical_sha256(
        {
            "source_extraction_id": source_extraction_id,
            "section_id": section_id,
            "kind": kind,
            "paragraph_index": paragraph_index,
        }
    )


def compute_snapshot_sha256(payload: Any) -> str:
    """Canonical SHA-256 digest of any JSON-compatible *payload* (§8.2 encoding).

    Used for the run-level snapshot digests that are not part of
    :func:`compute_input_sha256`: ``glossary_sha256`` (the normalized glossary
    list rendered with :func:`glossary_entry_to_json`) and
    ``provider_params_sha256`` (the complete output-affecting parameter
    snapshot, §8.2.1). Both use exactly the canonical encoding rules of
    ``input_sha256`` (``ensure_ascii=False``, sorted keys, compact separators,
    UTF-8, SHA-256 hexdigest).
    """
    return _canonical_sha256(payload)


def compute_input_sha256(
    source_extraction_id: int,
    sections: Sequence[TranslationSectionDTO],
    glossary: Sequence[GlossaryEntryDTO],
) -> str:
    """Compute the canonical ``input_sha256`` digest of one run input (§8.2).

    The hashed payload has exactly three top-level keys (``source_extraction_
    id``, ``sections``, ``glossary``); each section carries exactly five keys
    and each paragraph three. Span objects intentionally omit ``raw_text``
    (provably redundant, excluded to keep the hash independent of page
    storage) and the payload excludes ``paragraph_id``, context and languages
    by contract. *glossary* must already be normalized (§6.1): entries are
    hashed in their sorted order exactly as given.
    """

    def _span_ref(span: SourceSpan) -> dict[str, int]:
        return {
            "page_number": span.page_number,
            "start_offset": span.start_offset,
            "end_offset": span.end_offset,
        }

    payload = {
        "source_extraction_id": source_extraction_id,
        "sections": [
            {
                "section_id": section.section_id,
                "label": section.label,
                "heading": section.heading,
                "heading_span": (
                    None if section.heading_span is None else _span_ref(section.heading_span)
                ),
                "paragraphs": [
                    {
                        "index": paragraph.index,
                        "text": paragraph.text,
                        "spans": [_span_ref(span) for span in paragraph.spans],
                    }
                    for paragraph in section.paragraphs
                ],
            }
            for section in sections
        ],
        "glossary": [glossary_entry_to_json(entry) for entry in glossary],
    }
    return _canonical_sha256(payload)


# ---------------------------------------------------------------------------
# Strict JSON serialization (§3, §13.1)
# ---------------------------------------------------------------------------
#
# Every converter is explicit (no ``default=str`` fallbacks): results contain
# only JSON primitives, lists and dictionaries, order is preserved and all
# text is passed through unchanged. Deserialization is strict: missing
# fields, wrong types, unknown keys and invalid enum values are rejected,
# never discarded or repaired (same convention as
# ``documents/structuring/serialization.py``).


_REQUEST_KEYS: Final[frozenset[str]] = frozenset(
    {
        "source_extraction_id",
        "source_language",
        "target_language",
        "sections",
        "glossary",
        "input_sha256",
    }
)
_SECTION_KEYS: Final[frozenset[str]] = frozenset(
    {"section_id", "heading", "heading_span", "label", "paragraphs"}
)
_PARAGRAPH_KEYS: Final[frozenset[str]] = frozenset(
    {"paragraph_id", "kind", "index", "text", "spans", "context"}
)
_CONTEXT_KEYS: Final[frozenset[str]] = frozenset(
    {
        "section_heading",
        "section_label",
        "previous_paragraph_text",
        "next_paragraph_text",
        "prev_translated_text",
    }
)
_SEGMENT_KEYS: Final[frozenset[str]] = frozenset(
    {"paragraph_id", "translated_text", "preservation", "warnings"}
)
_FLAGS_KEYS: Final[frozenset[str]] = frozenset(
    {"numbers_preserved", "citations_preserved", "formulas_preserved", "unicode_preserved"}
)
_WARNING_KEYS: Final[frozenset[str]] = frozenset({"code", "message", "paragraph_id"})
_RESULT_KEYS: Final[frozenset[str]] = frozenset(
    {"run_id", "provider_name", "provider_version", "model_name", "segments", "warnings"}
)
_SPAN_KEYS: Final[frozenset[str]] = frozenset(
    {"page_number", "start_offset", "end_offset", "raw_text"}
)


# -- Serialization (DTO -> JSON-compatible plain data) -----------------------


def translation_request_to_json(request: TranslationRequestDTO) -> dict[str, Any]:
    """Render *request* into its full JSON object form (round-trip capable)."""
    return {
        "source_extraction_id": request.source_extraction_id,
        "source_language": request.source_language,
        "target_language": request.target_language,
        "sections": [_section_to_json(section) for section in request.sections],
        "glossary": [glossary_entry_to_json(entry) for entry in request.glossary],
        "input_sha256": request.input_sha256,
    }


def _span_to_json(span: SourceSpan) -> dict[str, Any]:
    return {
        "page_number": span.page_number,
        "start_offset": span.start_offset,
        "end_offset": span.end_offset,
        "raw_text": span.raw_text,
    }


def _context_to_json(context: ParagraphContextDTO) -> dict[str, Any]:
    return {
        "section_heading": context.section_heading,
        "section_label": context.section_label,
        "previous_paragraph_text": context.previous_paragraph_text,
        "next_paragraph_text": context.next_paragraph_text,
        "prev_translated_text": context.prev_translated_text,
    }


def _paragraph_to_json(paragraph: TranslationParagraphDTO) -> dict[str, Any]:
    return {
        "paragraph_id": paragraph.paragraph_id,
        "kind": paragraph.kind,
        "index": paragraph.index,
        "text": paragraph.text,
        "spans": [_span_to_json(span) for span in paragraph.spans],
        "context": None if paragraph.context is None else _context_to_json(paragraph.context),
    }


def _section_to_json(section: TranslationSectionDTO) -> dict[str, Any]:
    return {
        "section_id": section.section_id,
        "heading": section.heading,
        "heading_span": (
            None if section.heading_span is None else _span_to_json(section.heading_span)
        ),
        "label": section.label,
        "paragraphs": [_paragraph_to_json(p) for p in section.paragraphs],
    }


def preservation_flags_to_json(flags: PreservationFlagsDTO) -> dict[str, Any]:
    """Render provider preservation claims into their JSONB object form."""
    return {
        "numbers_preserved": flags.numbers_preserved,
        "citations_preserved": flags.citations_preserved,
        "formulas_preserved": flags.formulas_preserved,
        "unicode_preserved": flags.unicode_preserved,
    }


def translation_warning_to_json(warning: TranslationWarningDTO) -> dict[str, Any]:
    """Render one warning into its JSONB object form (``None`` preserved)."""
    return {
        "code": str(warning.code),
        "message": warning.message,
        "paragraph_id": warning.paragraph_id,
    }


def translation_segment_to_json(segment: TranslationSegmentDTO) -> dict[str, Any]:
    """Render one provider segment result into its JSON object form."""
    return {
        "paragraph_id": segment.paragraph_id,
        "translated_text": segment.translated_text,
        "preservation": preservation_flags_to_json(segment.preservation),
        "warnings": [translation_warning_to_json(w) for w in segment.warnings],
    }


def translation_result_to_json(result: TranslationResultDTO) -> dict[str, Any]:
    """Render the run-level aggregate into its JSON object form."""
    return {
        "run_id": result.run_id,
        "provider_name": result.provider_name,
        "provider_version": result.provider_version,
        "model_name": result.model_name,
        "segments": [translation_segment_to_json(s) for s in result.segments],
        "warnings": [translation_warning_to_json(w) for w in result.warnings],
    }


# -- Deserialization (JSON payload -> DTO) with strict validation ------------


def translation_request_from_json(payload: Any) -> TranslationRequestDTO:
    """Reconstruct the request DTO described by *payload*.

    Structural validation only: shapes, types, closed key sets and enum
    values (segment kind, section label, fixed languages) are enforced here;
    cross-field domain invariants (identity recomputation, kind/index
    coherence, glossary normalization) are enforced by
    :func:`~researchos.documents.translation.validation.validate_request_dto`.
    Malformed input raises serialization exceptions; text and offsets are
    never modified.
    """
    root = _require_mapping(payload, "payload")
    _only_keys(root, _REQUEST_KEYS, "payload")
    return TranslationRequestDTO(
        source_extraction_id=_require_int(root, "source_extraction_id", "payload"),
        source_language=_require_fixed_language(
            root, "source_language", SOURCE_LANGUAGE, "payload"
        ),
        target_language=_require_fixed_language(
            root, "target_language", TARGET_LANGUAGE, "payload"
        ),
        sections=tuple(
            _section_from_json(item) for item in _require_list(root, "sections", "payload")
        ),
        glossary=tuple(
            glossary_entry_from_json(item) for item in _require_list(root, "glossary", "payload")
        ),
        input_sha256=_require_str(root, "input_sha256", "payload"),
    )


def _section_from_json(value: Any) -> TranslationSectionDTO:
    section = _require_mapping(value, "section")
    _only_keys(section, _SECTION_KEYS, "section")
    heading_span_value = section.get("heading_span")
    return TranslationSectionDTO(
        section_id=_require_str(section, "section_id", "section"),
        heading=_require_optional_str(section, "heading", "section"),
        heading_span=(None if heading_span_value is None else _span_from_json(heading_span_value)),
        label=_require_section_label(section, "label", "section"),
        paragraphs=tuple(
            _paragraph_from_json(item) for item in _require_list(section, "paragraphs", "section")
        ),
    )


def _context_from_json(value: Any) -> ParagraphContextDTO:
    context = _require_mapping(value, "context")
    _only_keys(context, _CONTEXT_KEYS, "context")
    return ParagraphContextDTO(
        section_heading=_require_optional_str(context, "section_heading", "context"),
        section_label=_require_section_label(context, "section_label", "context"),
        previous_paragraph_text=_require_optional_str(
            context, "previous_paragraph_text", "context"
        ),
        next_paragraph_text=_require_optional_str(context, "next_paragraph_text", "context"),
        prev_translated_text=_require_optional_str(context, "prev_translated_text", "context"),
    )


def _paragraph_from_json(value: Any) -> TranslationParagraphDTO:
    paragraph = _require_mapping(value, "paragraph")
    _only_keys(paragraph, _PARAGRAPH_KEYS, "paragraph")
    kind = _require_str(paragraph, "kind", "paragraph")
    if kind not in SEGMENT_KINDS:
        raise InvalidEnumValueError("paragraph carries an invalid segment kind")
    context_value = paragraph.get("context")
    return TranslationParagraphDTO(
        paragraph_id=_require_str(paragraph, "paragraph_id", "paragraph"),
        kind=kind,
        index=_require_int(paragraph, "index", "paragraph"),
        text=_require_str(paragraph, "text", "paragraph"),
        spans=tuple(
            _span_from_json(item) for item in _require_list(paragraph, "spans", "paragraph")
        ),
        context=None if context_value is None else _context_from_json(context_value),
    )


def _span_from_json(value: Any) -> SourceSpan:
    span = _require_mapping(value, "span")
    _only_keys(span, _SPAN_KEYS, "span")
    return SourceSpan(
        page_number=_require_int(span, "page_number", "span"),
        start_offset=_require_int(span, "start_offset", "span"),
        end_offset=_require_int(span, "end_offset", "span"),
        raw_text=_require_str(span, "raw_text", "span"),
    )


def translation_segment_from_json(value: Any) -> TranslationSegmentDTO:
    """Reconstruct one provider segment result from its JSON form."""
    segment = _require_mapping(value, "segment")
    _only_keys(segment, _SEGMENT_KEYS, "segment")
    return TranslationSegmentDTO(
        paragraph_id=_require_str(segment, "paragraph_id", "segment"),
        translated_text=_require_str(segment, "translated_text", "segment"),
        preservation=_flags_from_json(segment.get("preservation")),
        warnings=tuple(
            _warning_from_json(item) for item in _require_list(segment, "warnings", "segment")
        ),
    )


def translation_result_from_json(value: Any) -> TranslationResultDTO:
    """Reconstruct the run-level aggregate from its JSON form."""
    result = _require_mapping(value, "result")
    _only_keys(result, _RESULT_KEYS, "result")
    return TranslationResultDTO(
        run_id=_require_int(result, "run_id", "result"),
        provider_name=_require_str(result, "provider_name", "result"),
        provider_version=_require_str(result, "provider_version", "result"),
        model_name=_require_str(result, "model_name", "result"),
        segments=tuple(
            translation_segment_from_json(item)
            for item in _require_list(result, "segments", "result")
        ),
        warnings=tuple(
            _warning_from_json(item) for item in _require_list(result, "warnings", "result")
        ),
    )


def _flags_from_json(value: Any) -> PreservationFlagsDTO:
    flags = _require_mapping(value, "preservation flags")
    _only_keys(flags, _FLAGS_KEYS, "preservation flags")
    return PreservationFlagsDTO(
        numbers_preserved=_require_bool(flags, "numbers_preserved", "preservation flags"),
        citations_preserved=_require_bool(flags, "citations_preserved", "preservation flags"),
        formulas_preserved=_require_bool(flags, "formulas_preserved", "preservation flags"),
        unicode_preserved=_require_bool(flags, "unicode_preserved", "preservation flags"),
    )


def _warning_from_json(value: Any) -> TranslationWarningDTO:
    warning = _require_mapping(value, "warning")
    _only_keys(warning, _WARNING_KEYS, "warning")
    return TranslationWarningDTO(
        code=_require_str(warning, "code", "warning"),
        message=_require_str(warning, "message", "warning"),
        paragraph_id=_require_optional_str(warning, "paragraph_id", "warning"),
    )


# ---------------------------------------------------------------------------
# Field-level validation helpers (strict: no implicit coercion)
# ---------------------------------------------------------------------------


def _require_mapping(value: Any, context: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise InvalidPayloadError(f"{context} must be an object")
    return value


def _only_keys(mapping: Mapping[str, Any], allowed: frozenset[str], context: str) -> None:
    if set(mapping) - allowed:
        raise InvalidPayloadError(f"{context} carries unknown fields")


def _require_str(mapping: Mapping[str, Any], key: str, context: str) -> str:
    if key not in mapping:
        raise InvalidPayloadError(f"{context} is missing the '{key}' field")
    value = mapping[key]
    if not isinstance(value, str):
        raise InvalidPayloadError(f"{context} field '{key}' must be a string")
    return value


def _require_optional_str(mapping: Mapping[str, Any], key: str, context: str) -> str | None:
    if key not in mapping or mapping[key] is None:
        return None
    return _require_str(mapping, key, context)


def _require_int(mapping: Mapping[str, Any], key: str, context: str) -> int:
    if key not in mapping:
        raise InvalidPayloadError(f"{context} is missing the '{key}' field")
    value = mapping[key]
    # bool is a subclass of int but never a valid numeric payload value.
    if not isinstance(value, int) or isinstance(value, bool):
        raise InvalidPayloadError(f"{context} field '{key}' must be an integer")
    return value


def _require_bool(mapping: Mapping[str, Any], key: str, context: str) -> bool:
    if key not in mapping:
        raise InvalidPayloadError(f"{context} is missing the '{key}' field")
    value = mapping[key]
    if not isinstance(value, bool):
        raise InvalidPayloadError(f"{context} field '{key}' must be a boolean")
    return value


def _require_list(mapping: Mapping[str, Any], key: str, context: str) -> list[Any]:
    if key not in mapping:
        raise InvalidPayloadError(f"{context} is missing the '{key}' field")
    value = mapping[key]
    if not isinstance(value, list):
        raise InvalidPayloadError(f"{context} field '{key}' must be an array")
    return value


def _require_fixed_language(
    mapping: Mapping[str, Any], key: str, expected: str, context: str
) -> str:
    """Validate a fixed milestone language constant (``en``/``ru``)."""
    value = _require_str(mapping, key, context)
    if value != expected:
        raise InvalidEnumValueError(
            f"{context} field '{key}' must be the fixed milestone language '{expected}'"
        )
    return value


def _require_section_label(mapping: Mapping[str, Any], key: str, context: str) -> str:
    label = _require_str(mapping, key, context)
    try:
        SectionLabel(label)
    except ValueError as exc:
        raise InvalidEnumValueError(f"{context} carries an invalid section label") from exc
    return label
