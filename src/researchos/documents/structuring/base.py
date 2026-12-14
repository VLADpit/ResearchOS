"""Implementation-independent contract for structural segmenters.

Like the PDF extraction contract, structurers are deliberately synchronous
and infrastructure-free: implementations must not create database sessions,
touch storage, change document status or perform HTTP requests. A future
processing pipeline can run ``structure`` in a thread pool without any
interface change.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from .dto import SourcePageDTO, StructuredDocumentDTO


class DocumentStructurer(Protocol):
    """Contract every structural segmenter must satisfy.

    Implementations consume an ordered sequence of source pages and return a
    fully populated :class:`StructuredDocumentDTO`. They must not modify the
    input pages or the page text, and must raise only subclasses of
    :class:`~researchos.documents.structuring.exceptions.StructuringError`
    for malformed input.
    """

    def structure(self, pages: Sequence[SourcePageDTO]) -> StructuredDocumentDTO:
        """Segment *pages* into a structured document representation.

        Args:
            pages: Ordered source pages with 1-based, strictly increasing
                page numbers and verbatim text. An empty sequence is valid
                and yields a document carrying the ``empty_document``
                warning.

        Returns:
            The structured document DTO with sections, paragraphs,
            provenance spans and warnings.

        Raises:
            InvalidStructuringInputError: page numbers are not positive,
                strictly increasing integers, or page text is not a string.
        """
        ...
