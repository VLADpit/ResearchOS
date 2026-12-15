"""Glossary snapshot models and normalization (design contract §6).

Pure module: no I/O, no persistence, no provider access. A glossary is a
request-level immutable snapshot: the normalizing step sorts entries by
``source_term``, collapses identical duplicates and rejects conflicting
duplicates for the same ``source_term`` (:func:`normalize_glossary`), then the
result is frozen into ``TranslationRequestDTO.glossary``. The exact snapshot
is persisted with the run, so normalization is deterministic and reproducible.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final

from .exceptions import InvalidGlossaryError, InvalidPayloadError


@dataclass(frozen=True, slots=True)
class GlossaryEntryDTO:
    """One normalized glossary entry (§6.1).

    Attributes:
        source_term: English term, verbatim (case-sensitive by default).
        target_term: Required Russian rendering.
        description: Optional guidance for the provider (e.g. "keep
            untranslated"), or ``None``.
        case_sensitive: Whether matching respects case; ``True`` by default.
    """

    source_term: str
    target_term: str
    description: str | None
    case_sensitive: bool = True


_GLOSSARY_KEYS: Final[frozenset[str]] = frozenset(
    {"source_term", "target_term", "description", "case_sensitive"}
)


def glossary_entry_to_json(entry: GlossaryEntryDTO) -> dict[str, Any]:
    """Render *entry* into its persisted JSONB object form (exactly four
    keys per §6.1/§8.2; ``None`` is preserved as JSON ``null``)."""
    return {
        "source_term": entry.source_term,
        "target_term": entry.target_term,
        "description": entry.description,
        "case_sensitive": entry.case_sensitive,
    }


def glossary_entry_from_json(value: Any) -> GlossaryEntryDTO:
    """Reconstruct a :class:`GlossaryEntryDTO` from *value* with strict
    validation: unknown keys, missing fields, wrong types and non-boolean
    ``case_sensitive`` values are rejected, never coerced."""
    if not isinstance(value, dict):
        raise InvalidPayloadError("glossary entry must be an object")
    if set(value) - _GLOSSARY_KEYS:
        raise InvalidPayloadError("glossary entry carries unknown fields")
    for key in ("source_term", "target_term"):
        if key not in value:
            raise InvalidPayloadError(f"glossary entry is missing the '{key}' field")
        if not isinstance(value[key], str):
            raise InvalidPayloadError(f"glossary entry field '{key}' must be a string")
    description = value.get("description")
    if description is not None and not isinstance(description, str):
        raise InvalidPayloadError("glossary entry field 'description' must be a string or null")
    if "case_sensitive" not in value:
        raise InvalidPayloadError("glossary entry is missing the 'case_sensitive' field")
    if not isinstance(value["case_sensitive"], bool):
        raise InvalidPayloadError("glossary entry field 'case_sensitive' must be a boolean")
    return GlossaryEntryDTO(
        source_term=value["source_term"],
        target_term=value["target_term"],
        description=description,
        case_sensitive=value["case_sensitive"],
    )


def normalize_glossary(entries: Sequence[GlossaryEntryDTO]) -> tuple[GlossaryEntryDTO, ...]:
    """Return the canonical snapshot of *entries* (§6.1).

    Entries are sorted by ``source_term`` (with a deterministic full-field
    tie-break), identical duplicates collapse into one entry and conflicting
    duplicates — two different entries sharing the same ``source_term`` — are
    rejected with :class:`InvalidGlossaryError`. An empty sequence normalizes
    to an empty tuple (its hash is still well-defined and never ``NULL``).
    """
    ordered = sorted(
        entries,
        key=lambda entry: (
            entry.source_term,
            entry.target_term,
            entry.description or "",
            entry.case_sensitive,
        ),
    )
    result: list[GlossaryEntryDTO] = []
    seen: dict[str, GlossaryEntryDTO] = {}
    for entry in ordered:
        previous = seen.get(entry.source_term)
        if previous is None:
            seen[entry.source_term] = entry
            result.append(entry)
        elif previous != entry:
            raise InvalidGlossaryError(
                "glossary carries conflicting duplicate entries for one source term"
            )
    return tuple(result)
