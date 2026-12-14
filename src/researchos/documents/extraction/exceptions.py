"""Exception hierarchy of the PDF extraction engine.

All errors raised by parsers derive from :class:`PdfExtractionError`, letting
orchestration catch the whole family without depending on a concrete parser.
Public exception messages are intentionally generic: they never contain file
paths, stack traces or sensitive content from untrusted PDF input. The original
parser exception is attached as ``__cause__`` (via ``raise ... from ...``) for
internal diagnostics only.
"""


class PdfExtractionError(Exception):
    """Base class for all extraction engine errors."""


class InvalidPdfError(PdfExtractionError):
    """Raised when the content is not a readable PDF document at all.

    Examples: empty content, missing PDF header, unrecoverable structure.
    """


class EncryptedPdfError(PdfExtractionError):
    """Raised when the PDF is encrypted.

    The engine never attempts password guessing or automatic decryption.
    """


class PdfReadError(PdfExtractionError):
    """Raised when a PDF structure cannot be parsed or read.

    Distinct from :class:`InvalidPdfError`: the content looks like a PDF but
    is corrupted or otherwise unreadable.
    """
