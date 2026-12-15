"""Scientific document structuring: contract, DTOs, heuristics and orchestration.

The layer transforms verbatim extracted page text into a structured
document representation (sections, paragraphs, provenance spans) while
preserving the exact source text and offsets. It is synchronous and
infrastructure-free; :class:`~researchos.documents.structuring.service.
StructuringService` orchestrates a single segmentation run and persists its
artifact, but the structuring layer is not wired into the PDF processing
worker yet.
"""

from .base import DocumentStructurer
from .dto import (
    ClassificationEvidence,
    ParagraphDTO,
    SectionClassificationDTO,
    SectionDTO,
    SectionLabel,
    SourceLine,
    SourcePageDTO,
    SourceSpan,
    StructuredDocumentDTO,
    StructuringWarningCode,
    StructuringWarningDTO,
)
from .exceptions import (
    ExtractionResultNotFoundError,
    InvalidEnumValueError,
    InvalidExtractionPagesError,
    InvalidPayloadError,
    InvalidStructuringInputError,
    ProvenanceInvariantError,
    StructuringError,
    StructuringRunError,
    StructuringSerializationError,
    StructuringServiceError,
    UnsupportedSchemaVersionError,
)
from .heuristics import STRUCTURER_NAME, STRUCTURER_VERSION, HeuristicSegmenter
from .provenance import check_document_provenance, check_span_invariant
from .serialization import (
    SCHEMA_VERSION,
    compute_input_sha256,
    source_span_to_json,
    structured_document_from_json,
    structured_document_to_json,
    structuring_warnings_to_json,
)
from .service import StructuringService

__all__ = [
    "SCHEMA_VERSION",
    "STRUCTURER_NAME",
    "STRUCTURER_VERSION",
    "ClassificationEvidence",
    "DocumentStructurer",
    "ExtractionResultNotFoundError",
    "HeuristicSegmenter",
    "InvalidEnumValueError",
    "InvalidExtractionPagesError",
    "InvalidPayloadError",
    "InvalidStructuringInputError",
    "ParagraphDTO",
    "ProvenanceInvariantError",
    "SectionClassificationDTO",
    "SectionDTO",
    "SectionLabel",
    "SourceLine",
    "SourcePageDTO",
    "SourceSpan",
    "StructuredDocumentDTO",
    "StructuringError",
    "StructuringRunError",
    "StructuringSerializationError",
    "StructuringService",
    "StructuringServiceError",
    "StructuringWarningCode",
    "StructuringWarningDTO",
    "UnsupportedSchemaVersionError",
    "check_document_provenance",
    "check_span_invariant",
    "compute_input_sha256",
    "source_span_to_json",
    "structured_document_from_json",
    "structured_document_to_json",
    "structuring_warnings_to_json",
]
