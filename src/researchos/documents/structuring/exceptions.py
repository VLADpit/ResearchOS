"""Exceptions of the scientific document structuring layer.

All structuring errors derive from :class:`StructuringError`. Input
validation errors derive from :class:`ValueError` as well so callers may
treat them as ordinary validation failures. Messages are deliberately
generic and never embed the offending input content (untrusted text).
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
