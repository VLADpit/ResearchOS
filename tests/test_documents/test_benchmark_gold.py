"""Gold annotation tests for the segmentation benchmark corpus (task 05.13.3).

Validates every committed ``gold.json`` against the existing schemas and the
committed ``pages.json`` texts: schema validation, corpus validator, manifest
digest pin, exact heading-span text equality, no overlapping or duplicate
spans, coverage of the 13 content labels, ``COVERAGE_PLAN`` alignment and
reproducibility of the draft builder. No network, no database, no segmenter.
"""

import json
import re
from pathlib import Path

import pytest
from benchmarks.segmentation.evaluator import (
    GOLD_SCHEMA_VERSION,
    GoldDocument,
    line_count,
    validate_gold_document,
)
from scripts.generate_gold_drafts import (
    ANNOTATION_RULES_VERSION,
    build_all_gold_documents,
)

from researchos.documents.structuring import SectionLabel, SourcePageDTO
from tests.test_documents.test_benchmark_corpus import (
    ALL_DOC_IDS,
    CONTENT_LABELS,
    COVERAGE_PLAN,
    REAL_DOC_IDS,
    load_pages_payload,
)

CORPUS_DIR = Path(__file__).resolve().parents[2] / "benchmarks" / "segmentation" / "corpus"


def load_gold_payload(doc_id: str) -> dict[str, object]:
    path = CORPUS_DIR / doc_id / "gold.json"
    assert path.exists(), f"missing gold.json for {doc_id}"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def load_gold(doc_id: str) -> GoldDocument:
    return GoldDocument.model_validate(load_gold_payload(doc_id))


def to_pages(doc_id: str) -> list[SourcePageDTO]:
    return [
        SourcePageDTO(page_number=item["page_number"], text=item["text"])
        for item in load_pages_payload(doc_id)
    ]


def load_manifest_shas() -> dict[str, str]:
    raw = json.loads((CORPUS_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert isinstance(raw, list)
    return {str(entry["doc_id"]): str(entry["pages_sha256"]) for entry in raw}


# ---------------------------------------------------------------------------
# Existence and validity
# ---------------------------------------------------------------------------


def test_every_document_has_a_gold_annotation() -> None:
    directories = sorted(path.name for path in CORPUS_DIR.iterdir() if path.is_dir())
    assert directories == ALL_DOC_IDS
    for doc_id in ALL_DOC_IDS:
        assert (CORPUS_DIR / doc_id / "gold.json").exists(), f"missing gold.json for {doc_id}"


@pytest.mark.parametrize("doc_id", ALL_DOC_IDS)
def test_gold_validates_against_schemas_and_pages(doc_id: str) -> None:
    gold = load_gold(doc_id)
    validate_gold_document(gold, to_pages(doc_id))


@pytest.mark.parametrize("doc_id", ALL_DOC_IDS)
def test_gold_pins_manifest_pages_sha256(doc_id: str) -> None:
    assert load_gold(doc_id).pages_sha256 == load_manifest_shas()[doc_id]


@pytest.mark.parametrize("doc_id", ALL_DOC_IDS)
def test_gold_versions_and_split(doc_id: str) -> None:
    payload = load_gold_payload(doc_id)
    assert payload["schema_version"] == GOLD_SCHEMA_VERSION
    assert payload["annotation_rules_version"] == ANNOTATION_RULES_VERSION == 1
    manifest_entry = next(
        entry
        for entry in json.loads((CORPUS_DIR / "manifest.json").read_text(encoding="utf-8"))
        if isinstance(entry, dict) and entry["doc_id"] == doc_id
    )
    assert payload["split"] == manifest_entry["split"]


# ---------------------------------------------------------------------------
# Heading spans point at exact heading text
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("doc_id", ALL_DOC_IDS)
def test_heading_spans_equal_exact_heading_lines(doc_id: str) -> None:
    gold = load_gold(doc_id)
    pages = {page.page_number: page.text for page in to_pages(doc_id)}
    for heading in gold.headings:
        text = pages[heading.page_number]
        span = text[heading.start_offset : heading.end_offset]
        lines = text.split("\n")
        assert heading.line_index < line_count(text)
        # The span is exactly the stripped anchor line: half-open offsets
        # address the heading text with no surrounding whitespace or newlines.
        assert span == lines[heading.line_index].strip()
        assert span and not span[0].isspace() and not span[-1].isspace()


@pytest.mark.parametrize("doc_id", ALL_DOC_IDS)
def test_no_duplicate_or_overlapping_heading_spans(doc_id: str) -> None:
    gold = load_gold(doc_id)
    per_page: dict[int, list[tuple[int, int]]] = {}
    for heading in gold.headings:
        per_page.setdefault(heading.page_number, []).append(
            (heading.start_offset, heading.end_offset)
        )
    for spans in per_page.values():
        spans.sort()
        for (_, previous_end), (start, _) in zip(spans, spans[1:], strict=False):
            assert previous_end <= start, f"duplicate or overlapping spans {previous_end} > {start}"


# ---------------------------------------------------------------------------
# Coverage of the 13 content labels and the COVERAGE_PLAN of set A
# ---------------------------------------------------------------------------


def test_real_gold_covers_all_thirteen_content_labels() -> None:
    labels: set[str] = set()
    for doc_id in REAL_DOC_IDS:
        labels.update(heading.label.value for heading in load_gold(doc_id).headings)
    assert CONTENT_LABELS <= labels
    valid = {label.value for label in SectionLabel}
    assert labels <= valid


@pytest.mark.parametrize(("doc_id", "heading", "label"), COVERAGE_PLAN)
def test_coverage_plan_entries_are_annotated(doc_id: str, heading: str, label: str) -> None:
    gold = load_gold(doc_id)
    pages = {page.page_number: page.text for page in to_pages(doc_id)}
    # Same tolerant pattern as the corpus test: an optional numbering prefix
    # ("3. Problem Setting") may precede the planned heading name.
    pattern = re.compile(rf"^(?:\d+(?:\.\d+)*\.?\s+)?{re.escape(heading)}\s*$", re.IGNORECASE)
    planned = [
        plan_heading
        for plan_heading in gold.headings
        if pattern.match(
            pages[plan_heading.page_number][plan_heading.start_offset : plan_heading.end_offset]
        )
        and plan_heading.label.value == label
    ]
    assert planned, f"{doc_id}: COVERAGE_PLAN entry ({heading!r}, {label!r}) is not annotated"


# ---------------------------------------------------------------------------
# Ambiguous lines
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("doc_id", ALL_DOC_IDS)
def test_ambiguous_lines_reference_valid_pages_and_lines(doc_id: str) -> None:
    gold = load_gold(doc_id)
    pages = {page.page_number: page.text for page in to_pages(doc_id)}
    for ambiguous in gold.ambiguous_lines:
        assert ambiguous.page_number in pages
        assert ambiguous.line_index < line_count(pages[ambiguous.page_number])
        assert ambiguous.note.strip()


def test_no_gold_heading_intersects_an_ambiguous_line_of_its_page() -> None:
    # A disputed line must not also be annotated as a gold heading: the two
    # sets are disjoint by construction (specification 5.4).
    from benchmarks.segmentation.evaluator import heading_intersects_ambiguous_lines

    for doc_id in ALL_DOC_IDS:
        gold = load_gold(doc_id)
        pages = {page.page_number: page.text for page in to_pages(doc_id)}
        for heading in gold.headings:
            assert not heading_intersects_ambiguous_lines(
                heading, pages[heading.page_number], gold.ambiguous_lines
            ), f"{doc_id}: heading on ambiguous line {heading.line_index}"


# ---------------------------------------------------------------------------
# Reproducibility
# ---------------------------------------------------------------------------


def test_gold_builder_is_reproducible() -> None:
    regenerated = build_all_gold_documents()
    assert sorted(regenerated) == ALL_DOC_IDS
    for doc_id, payload in regenerated.items():
        assert payload == load_gold_payload(doc_id), f"{doc_id} differs from committed gold.json"
