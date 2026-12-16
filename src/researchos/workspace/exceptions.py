"""Domain exceptions of the user workspace (Task 07.3-T1, T2).

Kept independent of FastAPI: the API layer maps them to HTTP responses
(see ``researchos.api.errors``).
"""


class PaperNotFoundError(Exception):
    """The referenced paper does not exist in the local library."""


class DocumentNotFoundError(Exception):
    """The referenced document does not exist in the local library."""


class StructuredExtractionNotFoundError(Exception):
    """The referenced structuring artifact does not exist, or its source
    extraction does not belong to the referenced document."""


class InvalidReadingPositionError(Exception):
    """The requested position conflicts with the referenced entities: the
    document belongs to another paper, or the section/paragraph coordinates
    do not exist inside the artifact's stored structure."""
