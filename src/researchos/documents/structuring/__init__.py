"""Scientific document structuring: contract, DTOs and heuristics.

The layer transforms verbatim extracted page text into a structured
document representation (sections, paragraphs, provenance spans) while
preserving the exact source text and offsets. It is synchronous and
infrastructure-free and is not wired into any processing workflow yet;
orchestration and persistence come in a later task.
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
    InvalidStructuringInputError,
    ProvenanceInvariantError,
    StructuringError,
)
from .heuristics import STRUCTURER_NAME, STRUCTURER_VERSION, HeuristicSegmenter
from .provenance import check_document_provenance, check_span_invariant

__all__ = [
    "STRUCTURER_NAME",
    "STRUCTURER_VERSION",
    "ClassificationEvidence",
    "DocumentStructurer",
    "HeuristicSegmenter",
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
    "StructuringWarningCode",
    "StructuringWarningDTO",
    "check_document_provenance",
    "check_span_invariant",
]
