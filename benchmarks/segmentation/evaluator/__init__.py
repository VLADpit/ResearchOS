"""Segmentation benchmark evaluator (task 05.13.1).

Benchmark infrastructure, deliberately outside ``src/researchos``: it consumes
the public API of :class:`~researchos.documents.structuring.heuristics.
HeuristicSegmenter` as an ordinary library user. This task delivers only the
Pydantic v2 schemas and the corpus validator; matching, metrics, report
assembly and the CLI are future tasks (05.13.4+).
"""

from .gold_schema import (
    GOLD_SCHEMA_VERSION,
    LICENSE_ALLOWLIST,
    PUBLIC_DOMAIN_LICENSE,
    SYNTHETIC_LICENSE,
    AmbiguousLine,
    BenchmarkReport,
    BenchmarkSplit,
    ClassificationMetrics,
    DetectionMetrics,
    DocumentReport,
    GoldDocument,
    GoldHeading,
    ManifestEntry,
    SplitReport,
    heading_intersects_ambiguous_lines,
    line_count,
    line_interval,
    validate_gold_document,
    validate_manifest,
)

__all__ = [
    "GOLD_SCHEMA_VERSION",
    "LICENSE_ALLOWLIST",
    "PUBLIC_DOMAIN_LICENSE",
    "SYNTHETIC_LICENSE",
    "AmbiguousLine",
    "BenchmarkReport",
    "BenchmarkSplit",
    "ClassificationMetrics",
    "DetectionMetrics",
    "DocumentReport",
    "GoldDocument",
    "GoldHeading",
    "ManifestEntry",
    "SplitReport",
    "heading_intersects_ambiguous_lines",
    "line_count",
    "line_interval",
    "validate_gold_document",
    "validate_manifest",
]
