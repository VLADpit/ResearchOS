"""Pydantic v2 schemas and corpus validation for the segmentation benchmark.

This module owns the JSON contracts of the benchmark corpus defined by the
finalized specification (``docs/segmentation_benchmark_review.md``):

- ``gold.json`` (:class:`GoldDocument` with :class:`GoldHeading` and
  :class:`AmbiguousLine` entries): the manual gold annotation of one
  document, addressed by the same page numbers, half-open code-point
  offsets and line indices as the structuring provenance contract;
- ``manifest.json`` (:class:`ManifestEntry`): provenance and licensing
  metadata for every corpus document (license allowlist, manual license
  verification, ``LicenseRef-PublicDomain`` evidence rule, synthetic rules);
- run artifacts (:class:`BenchmarkReport` with per-document
  :class:`DocumentReport` entries and per-split :class:`SplitReport`
  aggregates): the report shape of sections 5-6 of the specification.

All models are strict: unknown fields are rejected, numeric values are
bounded and the semantic rules of the specification are enforced in model
validators. Report quality metrics are nullable with the single semantics
``null`` = "not applicable" (empty sample), never "zero quality"; the null
rules of sections 5.2-5.3 are enforced on the counters themselves.

This module is benchmark infrastructure: production code must never import
it, it performs no file I/O, no network access and never executes corpus
content (corpus texts are untrusted input per AGENTS.md).
"""

from collections.abc import Sequence
from datetime import date
from typing import Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator

from researchos.documents.structuring.dto import SectionLabel, SourcePageDTO
from researchos.documents.structuring.serialization import compute_input_sha256

#: Version of the ``gold.json`` payload format. Changing the gold payload
#: shape requires bumping this version (re-annotation of the whole corpus).
GOLD_SCHEMA_VERSION: Final = 1

#: SPDX identifiers allowed for real corpus documents (specification 9).
#: Every other license is forbidden; such sources get a synthetic analogue
#: in set B instead.
LICENSE_ALLOWLIST: Final[frozenset[str]] = frozenset(
    {"CC0-1.0", "CC-BY-4.0", "MIT", "Unlicense", "LicenseRef-PublicDomain"}
)

#: License value reserved for synthetically generated documents (set B):
#: license-clean by construction, no external source attribution.
SYNTHETIC_LICENSE: Final = "project-internal"

#: License form that requires an explicit public-domain statement URL in
#: ``license_evidence_url`` (``public-domain`` is not a valid SPDX value).
PUBLIC_DOMAIN_LICENSE: Final = "LicenseRef-PublicDomain"

_SHA256_PATTERN: Final = r"^[0-9a-f]{64}$"
_GIT_SHA_PATTERN: Final = r"^[0-9a-f]{7,40}$"

#: The corpus split of a document (specification 3). Real and synthetic
#: documents never mix in report aggregates.
BenchmarkSplit = Literal["real", "synthetic"]


class _StrictModel(BaseModel):
    """Base for all benchmark schemas: unknown fields are never accepted."""

    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# Gold annotation schemas (gold.json)
# ---------------------------------------------------------------------------


class GoldHeading(_StrictModel):
    """One manually annotated gold heading.

    A heading is a single stripped line (specification 4); its span is the
    half-open code-point interval ``[start_offset, end_offset)`` of the page
    text, matching the :class:`~researchos.documents.structuring.dto.SourceSpan`
    contract. ``line_index`` is a human-readable debugging anchor (0-based
    line index when splitting the page text on ``\\n``) and is validated
    against the page's line count but is never a matching criterion.
    """

    page_number: int = Field(ge=1)
    start_offset: int = Field(ge=0)
    end_offset: int = Field(ge=0)
    line_index: int = Field(ge=0)
    label: SectionLabel
    level: int = Field(ge=1, description="Numbering depth; logged, not scored (v1).")
    annotator: str = Field(min_length=1)
    adjudicated: bool = False

    @model_validator(mode="after")
    def _check_span(self) -> Self:
        if self.start_offset >= self.end_offset:
            raise ValueError("heading span must be a non-empty half-open interval")
        return self


class AmbiguousLine(_StrictModel):
    """A disputed line, excluded from all matching metrics (specification 5.4).

    ``line_index`` addresses the line as an interval of the page text; the
    corpus validator bounds it against the page's line count.
    """

    page_number: int = Field(ge=1)
    line_index: int = Field(ge=0)
    note: str = Field(min_length=1)


class GoldDocument(_StrictModel):
    """The complete ``gold.json`` annotation of one corpus document.

    ``pages_sha256`` is the SHA-256 of the canonical JSON rendering of the
    document's ``pages.json`` (the canonical form of
    :func:`~researchos.documents.structuring.serialization.compute_input_sha256`),
    guaranteeing the annotation never drifts from its input. Cross-checks
    against the actual pages are performed by :func:`validate_gold_document`.
    """

    schema_version: int = Field(ge=1)
    doc_id: str = Field(min_length=1)
    split: BenchmarkSplit
    pages_sha256: str = Field(pattern=_SHA256_PATTERN)
    headings: list[GoldHeading] = Field(default_factory=list)
    ambiguous_lines: list[AmbiguousLine] = Field(default_factory=list)
    annotation_rules_version: int = Field(ge=1)

    @model_validator(mode="after")
    def _check_schema_version(self) -> Self:
        if self.schema_version != GOLD_SCHEMA_VERSION:
            raise ValueError(f"unsupported gold schema version: {self.schema_version}")
        return self


# ---------------------------------------------------------------------------
# Line-interval helpers (specification 5.4)
# ---------------------------------------------------------------------------


def line_count(page_text: str) -> int:
    """Number of lines of *page_text* when split on ``\\n`` (0-based indexing).

    A text with *n* newline characters has *n + 1* lines: the empty line
    after a trailing ``\\n`` is a valid (possibly empty) line.
    """
    return page_text.count("\n") + 1


def line_interval(page_text: str, line_index: int) -> tuple[int, int]:
    """Half-open ``[start, end)`` interval of line *line_index* in *page_text*.

    Non-final lines include their terminating ``\\n``; the final line ends at
    ``len(page_text)``. Raises ``ValueError`` for out-of-range indices.
    """
    if not 0 <= line_index < line_count(page_text):
        raise ValueError(f"line index {line_index} is out of range for the page text")
    starts = [0] + [index + 1 for index, char in enumerate(page_text) if char == "\n"]
    if line_index < len(starts) - 1:
        return starts[line_index], starts[line_index + 1]
    return starts[line_index], len(page_text)


def heading_intersects_ambiguous_lines(
    heading: GoldHeading, page_text: str, ambiguous_lines: Sequence[AmbiguousLine]
) -> bool:
    """Whether the heading span intersects any ambiguous line of its page.

    Implements the standard half-open intersection ``a_start < b_end and
    b_start < a_end`` (specification 5.4): ambiguous lines on other pages
    are ignored. The evaluator excludes intersecting gold headings and
    predictions from matching using this rule.
    """
    for ambiguous in ambiguous_lines:
        if ambiguous.page_number != heading.page_number:
            continue
        line_start, line_end = line_interval(page_text, ambiguous.line_index)
        if heading.start_offset < line_end and line_start < heading.end_offset:
            return True
    return False


# ---------------------------------------------------------------------------
# Corpus validator
# ---------------------------------------------------------------------------


def validate_gold_document(gold: GoldDocument, pages: Sequence[SourcePageDTO]) -> None:
    """Validate one gold annotation against its source pages.

    Checks, raising ``ValueError`` on the first violation:

    - the page list is non-empty and carries unique page numbers;
    - ``pages_sha256`` equals the canonical digest of *pages*;
    - every heading and ambiguous line references an existing page;
    - heading offsets form a valid non-empty half-open interval inside the
      page text;
    - ``line_index`` values are within the page's line count;
    - a heading span lies within its anchor line interval (headings are
      single-line by contract).

    Error messages never embed page text (untrusted input).
    """
    if not pages:
        raise ValueError("gold document must reference at least one page")
    page_texts = {page.page_number: page.text for page in pages}
    if len(page_texts) != len(pages):
        raise ValueError("pages carry duplicate page numbers")

    if gold.pages_sha256 != compute_input_sha256(pages):
        raise ValueError("pages_sha256 does not match the canonical digest of the pages")

    for heading in gold.headings:
        text = _require_page_text(page_texts, heading.page_number, "heading")
        if not 0 <= heading.start_offset < heading.end_offset <= len(text):
            raise ValueError(
                f"heading span [{heading.start_offset}, {heading.end_offset}) is out of "
                f"bounds for page {heading.page_number} of length {len(text)}"
            )
        line_start, line_end = _require_line_interval(
            text, heading.page_number, heading.line_index, "heading"
        )
        if not (line_start <= heading.start_offset and heading.end_offset <= line_end):
            raise ValueError(
                f"heading span [{heading.start_offset}, {heading.end_offset}) is not "
                f"within anchor line {heading.line_index} of page {heading.page_number}"
            )

    for ambiguous in gold.ambiguous_lines:
        text = _require_page_text(page_texts, ambiguous.page_number, "ambiguous line")
        _require_line_interval(text, ambiguous.page_number, ambiguous.line_index, "ambiguous line")


def _require_page_text(page_texts: dict[int, str], page_number: int, context: str) -> str:
    if page_number not in page_texts:
        raise ValueError(f"{context} references unknown page {page_number}")
    return page_texts[page_number]


def _require_line_interval(
    page_text: str, page_number: int, line_index: int, context: str
) -> tuple[int, int]:
    if not 0 <= line_index < line_count(page_text):
        raise ValueError(
            f"{context} line index {line_index} is out of range for page {page_number}"
        )
    return line_interval(page_text, line_index)


# ---------------------------------------------------------------------------
# Manifest schema (manifest.json)
# ---------------------------------------------------------------------------


class ManifestEntry(_StrictModel):
    """One corpus document's provenance and licensing record.

    Licensing rules (specification 9):

    - real documents: ``license`` must be in :data:`LICENSE_ALLOWLIST`;
      ``source_url``, a non-empty ``authors`` list, ``license_url`` and
      ``retrieval_date`` are required;
    - ``LicenseRef-PublicDomain`` additionally requires
      ``license_evidence_url`` pointing at the explicit public-domain or
      CC0 statement (its content is verified manually by the annotator; the
      validator only checks presence and URL syntax);
    - synthetic documents: ``license`` must be ``project-internal`` and
      ``source_url``/``authors`` must be ``null``;
    - every entry records license verification: ``license_verified`` is the
      literal ``true``; real documents additionally require the manual
      verification records ``license_verified_by``/``license_verified_at``
      (synthetic documents are license-clean by construction and need no
      extra requirements beyond the rules above).
    """

    doc_id: str = Field(min_length=1)
    split: BenchmarkSplit
    title: str = Field(min_length=1)
    authors: list[str] | None = None
    source_url: HttpUrl | None = None
    license: str = Field(min_length=1)
    license_url: HttpUrl | None = None
    license_verified: Literal[True]
    license_verified_by: str | None = None
    license_verified_at: date | None = None
    license_evidence_url: HttpUrl | None = None
    retrieval_date: date | None = None
    pages_sha256: str = Field(pattern=_SHA256_PATTERN)

    @model_validator(mode="after")
    def _check_licensing(self) -> Self:
        if not self.doc_id.strip() or not self.title.strip():
            raise ValueError("doc_id and title must not be whitespace-only")
        if self.split == "synthetic":
            if self.license != SYNTHETIC_LICENSE:
                raise ValueError(f"synthetic documents must use license '{SYNTHETIC_LICENSE}'")
            if self.source_url is not None:
                raise ValueError("synthetic documents must not carry a source_url")
            if self.authors is not None:
                raise ValueError("synthetic documents must not carry authors")
        else:
            if self.license not in LICENSE_ALLOWLIST:
                raise ValueError(f"license '{self.license}' is outside the allowlist")
            if self.source_url is None:
                raise ValueError("real documents require a source_url")
            if not self.authors:
                raise ValueError("real documents require a non-empty authors list")
            if any(not author.strip() for author in self.authors):
                raise ValueError("real documents require non-empty author names")
            if self.license_url is None:
                raise ValueError("real documents require a license_url")
            if self.retrieval_date is None:
                raise ValueError("real documents require a retrieval_date")
            if self.license_verified_by is None or not self.license_verified_by.strip():
                raise ValueError("license_verified_by is required (manual verification record)")
            if self.license_verified_at is None:
                raise ValueError("license_verified_at is required (manual verification record)")
            if self.license == PUBLIC_DOMAIN_LICENSE and self.license_evidence_url is None:
                raise ValueError(
                    "LicenseRef-PublicDomain requires an explicit license_evidence_url"
                )
        return self


def validate_manifest(entries: Sequence[ManifestEntry]) -> None:
    """Validate a whole ``manifest.json`` list.

    Per-entry rules live in :class:`ManifestEntry` itself; this check adds
    the corpus-level invariant that ``doc_id`` values are unique.
    """
    seen: set[str] = set()
    for entry in entries:
        if entry.doc_id in seen:
            raise ValueError(f"duplicate doc_id in manifest: {entry.doc_id}")
        seen.add(entry.doc_id)


# ---------------------------------------------------------------------------
# Benchmark report schemas (run artifacts, specification 5-6)
# ---------------------------------------------------------------------------


class DetectionMetrics(_StrictModel):
    """Heading detection counters and their derived quality metrics.

    Null rules (specification 5.2), enforced on the counters: ``precision``
    is ``null`` exactly when ``tp + fp == 0``; ``recall`` exactly when
    ``tp + fn == 0``; ``f1`` exactly when ``tp + fp + fn == 0``. A defined
    metric stays within ``[0, 1]``; ``0.0`` remains a real zero-quality
    value and is never replaced by ``null``.
    """

    tp: int = Field(ge=0)
    fp: int = Field(ge=0)
    fn: int = Field(ge=0)
    precision: float | None = Field(default=None, ge=0.0, le=1.0)
    recall: float | None = Field(default=None, ge=0.0, le=1.0)
    f1: float | None = Field(default=None, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _check_null_semantics(self) -> Self:
        if (self.tp + self.fp == 0) != (self.precision is None):
            raise ValueError("precision must be null exactly when tp + fp == 0")
        if (self.tp + self.fn == 0) != (self.recall is None):
            raise ValueError("recall must be null exactly when tp + fn == 0")
        if (self.tp + self.fp + self.fn == 0) != (self.f1 is None):
            raise ValueError("f1 must be null exactly when tp + fp + fn == 0")
        return self


class ClassificationMetrics(_StrictModel):
    """Section classification metrics computed on matched pairs only.

    Null rules (specification 5.3): ``matched_count == 0`` forces
    ``classification_accuracy`` and ``macro_f1`` to ``null`` and requires an
    empty class set; an empty class set ``L`` (matched pairs exist but all
    carry ``unclassified`` on both sides) forces ``macro_f1`` to ``null`` —
    the mean over an empty set of classes is undefined; ``matched_count > 0``
    requires a defined ``classification_accuracy``.
    ``unclassified_accuracy`` is ``null`` when no matched pair has a gold
    ``unclassified`` label; the schema cannot infer that, so it stays
    unconstrained beyond its range.
    """

    matched_count: int = Field(ge=0)
    classes: list[SectionLabel] = Field(default_factory=list)
    per_class_f1: dict[str, float] = Field(default_factory=dict)
    macro_f1: float | None = Field(default=None, ge=0.0, le=1.0)
    classification_accuracy: float | None = Field(default=None, ge=0.0, le=1.0)
    unclassified_accuracy: float | None = Field(default=None, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _check_null_semantics(self) -> Self:
        if set(self.per_class_f1) - {str(label) for label in self.classes}:
            raise ValueError("per_class_f1 keys must be a subset of classes")
        if not self.classes and self.macro_f1 is not None:
            raise ValueError("macro_f1 must be null when the class set is empty")
        if self.matched_count == 0:
            if self.classification_accuracy is not None or self.macro_f1 is not None:
                raise ValueError("matched_count == 0 requires null classification metrics")
            if self.classes or self.per_class_f1:
                raise ValueError("matched_count == 0 requires an empty class set")
        elif self.classification_accuracy is None:
            raise ValueError("classification_accuracy must be defined when matched_count > 0")
        return self


class DocumentReport(_StrictModel):
    """Per-document benchmark results (specification 5).

    ``coverage`` and ``overlap_chars`` carry the strict text-coverage
    invariant values (``1.0`` and ``0`` when satisfied); ``provenance_valid``
    is the boolean provenance gate. Turning these into a FAIL decision is
    the evaluator's job (future task); the schema only types and bounds them.
    """

    doc_id: str = Field(min_length=1)
    split: BenchmarkSplit
    detection: DetectionMetrics
    classification: ClassificationMetrics
    coverage: float = Field(ge=0.0, le=1.0)
    overlap_chars: int = Field(ge=0)
    provenance_valid: bool

    @model_validator(mode="after")
    def _check_identifiers(self) -> Self:
        if not self.doc_id.strip():
            raise ValueError("doc_id must not be whitespace-only")
        return self


class SplitReport(_StrictModel):
    """Corpus-level micro aggregation of one split (``metrics.real`` /
    ``metrics.synthetic``).

    Aggregates are computed from summed TP/FP/FN counters only; per-document
    nulls are never re-derived (specification 5.2).
    """

    document_count: int = Field(ge=0)
    detection: DetectionMetrics
    classification: ClassificationMetrics


class BenchmarkReport(_StrictModel):
    """One benchmark run artifact (specification 6).

    The comparison unit is ``(structurer_name, structurer_version, git_sha)``
    run over the same corpus and ``annotation_rules_version``. Real and
    synthetic splits are aggregated independently and never mixed.
    """

    structurer_name: str = Field(min_length=1)
    structurer_version: str = Field(min_length=1)
    git_sha: str = Field(pattern=_GIT_SHA_PATTERN)
    annotation_rules_version: int = Field(ge=1)
    corpus_sha256: str = Field(pattern=_SHA256_PATTERN)
    deterministic: bool
    documents: list[DocumentReport] = Field(default_factory=list)
    real: SplitReport
    synthetic: SplitReport
