"""Exceptions of the scientific document structuring layer.

Segmenter and serialization errors all derive from :class:`StructuringError`.
Orchestration (service layer) errors derive from
:class:`StructuringServiceError` instead: they describe workflow failures
(missing source artifact, malformed stored input, a failed run) rather than
violations of the segmentation contract. Input validation errors derive from
:class:`ValueError` as well so callers may treat them as ordinary validation
failures. Messages are deliberately generic and never embed the offending
input content (untrusted text).
"""


class StructuringError(Exception):
    """Base class for all structural segmenter errors."""


class InvalidStructuringInputError(StructuringError, ValueError):
    """Raised when the page sequence handed to a structurer is malformed.

    Covers non-positive or non-increasing page numbers, duplicates and
    non-string page text. The original values are never echoed into the
    message because page text is untrusted input.
    """


class ProvenanceInvariantError(StructuringError):
    """Raised when a :class:`~researchos.documents.structuring.dto.SourceSpan`
    does not exactly reproduce its slice of the original page text.

    This signals a bug in a structurer implementation: provenance offsets
    are a hard contract, and a violation must fail loudly rather than pass
    silently as a plausible-looking citation.
    """


class StructuringSerializationError(StructuringError, ValueError):
    """Base class for serialization payload errors.

    Derives from :class:`ValueError` like the other input validation errors:
    a serialized payload is untrusted input and must fail loudly instead of
    being silently discarded or repaired.
    """


class UnsupportedSchemaVersionError(StructuringSerializationError):
    """Raised when a payload declares a schema version this code cannot read."""


class InvalidPayloadError(StructuringSerializationError):
    """Raised for malformed payloads: missing fields, wrong types, unknown
    keys or structurally invalid objects."""


class InvalidEnumValueError(StructuringSerializationError):
    """Raised when a payload field carries a value outside its stable enum
    contract (section labels, classification evidence)."""


class StructuringServiceError(Exception):
    """Base class for structuring orchestration (service layer) errors.

    Unlike the segmenter and serialization errors above, these errors do not
    derive from :class:`StructuringError`: they describe workflow failures
    rather than violations of the segmentation contract. Messages are
    deliberately generic and never embed untrusted page content.
    """


class ExtractionResultNotFoundError(StructuringServiceError):
    """Raised when the requested source extraction result does not exist.

    Also raised when the stored artifact's owning document chain is broken,
    which is unreachable under the RESTRICT foreign key but must still fail
    as a controlled domain error instead of leaking internals.
    """


class InvalidExtractionPagesError(StructuringServiceError):
    """Raised when stored ``ExtractionResult.pages`` rows cannot be converted
    into source pages (missing fields or wrong value types)."""


class StructuringRunError(StructuringServiceError):
    """Raised when a structuring run failed (segmentation or serialization).

    The original exception stays attached as implicit context; its message
    may contain internal details and is never re-raised verbatim.
    """
