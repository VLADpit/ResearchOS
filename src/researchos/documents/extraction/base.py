"""Implementation-independent contract for PDF extraction parsers.

The engine is deliberately synchronous and infrastructure-free: extractors
must not create database sessions, touch storage, change document status or
perform HTTP requests. A future processing worker can run ``extract`` in a
thread pool or a separate process without any interface change.
"""

from __future__ import annotations

from typing import BinaryIO, Protocol

from .dto import ExtractedDocumentDTO


class PdfExtractor(Protocol):
    """Contract every PDF extraction parser must satisfy.

    Implementations consume a binary stream and return a fully populated
    :class:`ExtractedDocumentDTO`. They must not close or consume ownership
    of the stream beyond reading it, and must raise only subclasses of
    :class:`~researchos.documents.extraction.exceptions.PdfExtractionError`
    for unreadable input.
    """

    def extract(self, content: BinaryIO) -> ExtractedDocumentDTO:
        """Extract text and metadata from the PDF in *content*.

        Args:
            content: Readable binary stream with the complete PDF bytes.
                The stream position is not assumed; the extractor reads the
                document but does not close the stream.

        Returns:
            The extraction result DTO with per-page text, metadata and
            structured warnings.

        Raises:
            InvalidPdfError: the content is not a readable PDF document.
            EncryptedPdfError: the PDF is encrypted; no decryption is tried.
            PdfReadError: the PDF structure cannot be parsed.
        """
        ...
