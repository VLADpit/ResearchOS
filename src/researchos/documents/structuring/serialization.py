"""Deterministic JSON serialization of :class:`StructuredDocumentDTO`.

This module establishes the contract between the structuring layer and the
PostgreSQL persistence layer (``structured_extractions`` table):

- :func:`structured_document_to_json` renders a DTO into the exact JSONB
  payload stored in ``structured_extractions.structured_data``. Warnings are
  serialized separately via :func:`structuring_warnings_to_json` because the
  model keeps them in their own JSONB column; the main payload therefore
  never contains them (single source of truth, no duplication).
- :func:`structured_document_from_json` reconstructs an equal DTO with strict
  validation: missing fields, wrong types, unknown keys and invalid enum
  values are rejected, never discarded or repaired.
- :func:`compute_input_sha256` hashes the source pages canonically; the
  digest anchors the dedupe key of the persistence layer, so its canonical
  form is part of the contract and must never change silently.

The provenance contract survives round-trip serialization exactly: offsets
remain zero-based Unicode code-point indices into the original page text,
half-open intervals ``[start_offset, end_offset)`` and ``raw_text`` are never
normalized, trimmed or recomputed. Round-trip identity holds::

    restored = structured_document_from_json(
        structured_document_to_json(dto),
        structuring_warnings_to_json(dto.warnings),
    )
    assert restored == dto
"""

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any, Final

from .dto import (
    ClassificationEvidence,
    ParagraphDTO,
    SectionClassificationDTO,
    SectionDTO,
    SectionLabel,
    SourcePageDTO,
    SourceSpan,
    StructuredDocumentDTO,
    StructuringWarningDTO,
)
from .exceptions import (
    InvalidEnumValueError,
    InvalidPayloadError,
    UnsupportedSchemaVersionError,
)

#: Version of the JSON payload format written by this module. Independent of
#: the structurer version: changing the payload shape requires bumping this
#: number, while algorithm changes only bump ``structurer_version``.
SCHEMA_VERSION: Final = 1


# ---------------------------------------------------------------------------
# Serialization (DTO -> JSON-compatible plain data)
# ---------------------------------------------------------------------------


def structured_document_to_json(dto: StructuredDocumentDTO) -> dict[str, Any]:
    """Render *dto* into the ``structured_data`` JSONB payload.

    Every field is converted explicitly (no ``default=str`` fallbacks): the
    result contains only JSON primitives, lists and dictionaries, section and
    paragraph order is preserved, and all text is passed through unchanged.
    """
    return {
        "schema_version": SCHEMA_VERSION,
        "structurer_name": dto.structurer_name,
        "structurer_version": dto.structurer_version,
        "page_count": dto.page_count,
        "sections": [_section_to_json(section) for section in dto.sections],
    }


def structuring_warnings_to_json(
    warnings: Sequence[StructuringWarningDTO],
) -> list[dict[str, Any]]:
    """Render structuring warnings into their dedicated JSONB column payload.

    Kept separate from :func:`structured_document_to_json` because the
    persistence model stores warnings in their own column; each warning keeps
    its original order and the optional ``page_number`` (``None`` preserved).
    """
    return [
        {
            "code": str(warning.code),
            "message": warning.message,
            "page_number": warning.page_number,
        }
        for warning in warnings
    ]


def _span_to_json(span: SourceSpan) -> dict[str, Any]:
    return {
        "page_number": span.page_number,
        "start_offset": span.start_offset,
        "end_offset": span.end_offset,
        "raw_text": span.raw_text,
    }


def _classification_to_json(classification: SectionClassificationDTO) -> dict[str, Any]:
    return {
        # Enum values are stored as their explicit string values.
        "label": str(classification.label),
        "method": classification.method,
        "evidence": str(classification.evidence),
    }


def _paragraph_to_json(paragraph: ParagraphDTO) -> dict[str, Any]:
    return {
        "index": paragraph.index,
        "text": paragraph.text,
        "spans": [_span_to_json(span) for span in paragraph.spans],
    }


def _section_to_json(section: SectionDTO) -> dict[str, Any]:
    return {
        "section_id": section.section_id,
        "heading": section.heading,
        "heading_level": section.heading_level,
        "heading_span": (
            None if section.heading_span is None else _span_to_json(section.heading_span)
        ),
        "classification": _classification_to_json(section.classification),
        "paragraphs": [_paragraph_to_json(paragraph) for paragraph in section.paragraphs],
    }


# ---------------------------------------------------------------------------
# Deserialization (JSON payload -> DTO) with strict validation
# ---------------------------------------------------------------------------


def source_span_to_json(span: SourceSpan) -> dict[str, Any]:
    """Render one provenance span into its public four-key JSON form.

    Public single-span renderer for consumers outside this package (the
    translation layer persists paragraph spans verbatim per
    ``docs/translation_design.md`` §4.4); the JSON shape is exactly the
    contract already used inside the paragraph payloads of
    :func:`structured_document_to_json`.
    """
    return _span_to_json(span)


def structured_document_from_json(
    payload: Mapping[str, Any],
    warnings: Sequence[Mapping[str, Any]],
) -> StructuredDocumentDTO:
    """Reconstruct the DTO described by *payload* plus its warnings payload.

    Validation is strict: every required field must be present with the
    expected type, unknown keys are rejected and enum-constrained fields must
    carry stable values. Malformed input raises serialization exception
    subclasses; offsets and text are never modified.
    """
    root = _require_mapping(payload, "payload")
    _only_keys(root, _ROOT_KEYS, "payload")
    _check_schema_version(root)
    sections_value = _require_list(root, "sections", "payload")
    return StructuredDocumentDTO(
        structurer_name=_require_str(root, "structurer_name", "payload"),
        structurer_version=_require_str(root, "structurer_version", "payload"),
        page_count=_require_int(root, "page_count", "payload"),
        sections=tuple(_section_from_json(item) for item in sections_value),
        warnings=tuple(_warning_from_json(item) for item in warnings),
    )


_ROOT_KEYS: Final[frozenset[str]] = frozenset(
    {"schema_version", "structurer_name", "structurer_version", "page_count", "sections"}
)
_SECTION_KEYS: Final[frozenset[str]] = frozenset(
    {"section_id", "heading", "heading_level", "heading_span", "classification", "paragraphs"}
)
_CLASSIFICATION_KEYS: Final[frozenset[str]] = frozenset({"label", "method", "evidence"})
_PARAGRAPH_KEYS: Final[frozenset[str]] = frozenset({"index", "text", "spans"})
_SPAN_KEYS: Final[frozenset[str]] = frozenset(
    {"page_number", "start_offset", "end_offset", "raw_text"}
)
_WARNING_KEYS: Final[frozenset[str]] = frozenset({"code", "message", "page_number"})


def _check_schema_version(root: Mapping[str, Any]) -> None:
    version = _require_int(root, "schema_version", "payload")
    if version != SCHEMA_VERSION:
        raise UnsupportedSchemaVersionError(
            f"unsupported structured document schema version: {version}"
        )


def _section_from_json(value: Any) -> SectionDTO:
    section = _require_mapping(value, "section")
    _only_keys(section, _SECTION_KEYS, "section")
    heading_span_value = section.get("heading_span")
    return SectionDTO(
        section_id=_require_str(section, "section_id", "section"),
        heading=_require_optional_str(section, "heading", "section"),
        heading_level=_require_optional_int(section, "heading_level", "section"),
        heading_span=(
            None
            if heading_span_value is None
            else _span_from_json(heading_span_value, "heading_span")
        ),
        classification=_classification_from_json(section.get("classification")),
        paragraphs=tuple(
            _paragraph_from_json(item) for item in _require_list(section, "paragraphs", "section")
        ),
    )


def _classification_from_json(value: Any) -> SectionClassificationDTO:
    classification = _require_mapping(value, "classification")
    _only_keys(classification, _CLASSIFICATION_KEYS, "classification")
    label = _require_str(classification, "label", "classification")
    _validate_enum(SectionLabel, label, "classification carries an invalid section label")
    evidence = _require_str(classification, "evidence", "classification")
    _validate_enum(
        ClassificationEvidence, evidence, "classification carries an invalid evidence value"
    )
    return SectionClassificationDTO(
        label=label,
        method=_require_str(classification, "method", "classification"),
        evidence=evidence,
    )


def _paragraph_from_json(value: Any) -> ParagraphDTO:
    paragraph = _require_mapping(value, "paragraph")
    _only_keys(paragraph, _PARAGRAPH_KEYS, "paragraph")
    return ParagraphDTO(
        index=_require_int(paragraph, "index", "paragraph"),
        text=_require_str(paragraph, "text", "paragraph"),
        spans=tuple(
            _span_from_json(item, "paragraph span")
            for item in _require_list(paragraph, "spans", "paragraph")
        ),
    )


def _span_from_json(value: Any, context: str) -> SourceSpan:
    span = _require_mapping(value, context)
    _only_keys(span, _SPAN_KEYS, context)
    return SourceSpan(
        page_number=_require_int(span, "page_number", context),
        start_offset=_require_int(span, "start_offset", context),
        end_offset=_require_int(span, "end_offset", context),
        raw_text=_require_str(span, "raw_text", context),
    )


def _warning_from_json(value: Any) -> StructuringWarningDTO:
    warning = _require_mapping(value, "warning")
    _only_keys(warning, _WARNING_KEYS, "warning")
    return StructuringWarningDTO(
        code=_require_str(warning, "code", "warning"),
        message=_require_str(warning, "message", "warning"),
        page_number=_require_optional_int(warning, "page_number", "warning"),
    )


def _validate_enum(
    enum_cls: type[SectionLabel] | type[ClassificationEvidence], value: str, message: str
) -> None:
    """Validate *value* against a stable string enum contract."""
    try:
        enum_cls(value)
    except ValueError as exc:
        raise InvalidEnumValueError(message) from exc


# ---------------------------------------------------------------------------
# Field-level validation helpers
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


def _require_optional_int(mapping: Mapping[str, Any], key: str, context: str) -> int | None:
    if key not in mapping or mapping[key] is None:
        return None
    return _require_int(mapping, key, context)


def _require_list(mapping: Mapping[str, Any], key: str, context: str) -> list[Any]:
    if key not in mapping:
        raise InvalidPayloadError(f"{context} is missing the '{key}' field")
    value = mapping[key]
    if not isinstance(value, list):
        raise InvalidPayloadError(f"{context} field '{key}' must be an array")
    return value


# ---------------------------------------------------------------------------
# Canonical input hashing
# ---------------------------------------------------------------------------


def compute_input_sha256(pages: Sequence[SourcePageDTO]) -> str:
    """Compute the canonical SHA-256 digest of ordered source pages.

    Canonicalization (part of the persistence dedupe contract; changing it
    requires a ``structurer_version`` bump): JSON-serialize the ordered
    ``page_number``/``text`` pairs with ``ensure_ascii=False``, sorted keys
    and compact separators, encode as UTF-8 and hash the bytes. Page order,
    page numbers and the exact source text (Unicode and line endings alike)
    all influence the digest; nothing is normalized.
    """
    canonical = json.dumps(
        [{"page_number": page.page_number, "text": page.text} for page in pages],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()
