"""Structure, hash, license and scenario tests for the segmentation benchmark corpus.

No network, no database: everything runs on the committed corpus files under
``benchmarks/segmentation/corpus``. The tests validate the manifest against
the existing Pydantic schemas, recompute page digests, verify the 13-label
coverage plan of set A and check the four synthetic stress scenarios.
"""

import json
import re
from pathlib import Path

import pytest
from benchmarks.segmentation.evaluator import (
    LICENSE_ALLOWLIST,
    SYNTHETIC_LICENSE,
    ManifestEntry,
    validate_manifest,
)
from scripts.generate_synthetic_corpus import build_all_documents

from researchos.documents.structuring import SectionLabel, SourcePageDTO
from researchos.documents.structuring.serialization import compute_input_sha256

CORPUS_DIR = Path(__file__).resolve().parents[2] / "benchmarks" / "segmentation" / "corpus"

REAL_DOC_IDS = [f"real-{index:03d}" for index in range(1, 9)]
SYNTH_DOC_IDS = [f"synth-{index:03d}" for index in range(1, 5)]
ALL_DOC_IDS = REAL_DOC_IDS + SYNTH_DOC_IDS

#: Planned gold labels per real document (used by task 05.13.3 annotation).
#: The union must cover all 13 content labels of ``SectionLabel``.
COVERAGE_PLAN: list[tuple[str, str, str]] = [
    ("real-001", "Abstract", "abstract"),
    ("real-001", "Introduction", "introduction"),
    ("real-001", "Background", "background"),
    ("real-001", "Methods", "methods"),
    ("real-001", "Results", "results"),
    ("real-001", "Conclusion", "conclusion"),
    ("real-002", "Materials and methods", "materials"),
    ("real-002", "Results", "results"),
    ("real-002", "Discussion", "discussion"),
    ("real-002", "Conclusions", "conclusion"),
    ("real-002", "Acknowledgments", "acknowledgements"),
    ("real-002", "References", "references"),
    ("real-003", "Introduction", "introduction"),
    ("real-003", "Related work", "related_work"),
    ("real-003", "Methodology", "methods"),
    ("real-003", "Experiments", "experiments"),
    ("real-004", "Methods", "methods"),
    ("real-004", "Results", "results"),
    ("real-004", "Discussion", "discussion"),
    ("real-004", "Limitations", "limitations"),
    ("real-004", "Conclusion", "conclusion"),
    ("real-005", "Materials and methods", "materials"),
    ("real-005", "References", "references"),
    ("real-006", "Experimental section", "experiments"),
    ("real-006", "Discussion", "discussion"),
    ("real-007", "Case presentation", "unclassified"),
    ("real-007", "Acknowledgments", "acknowledgements"),
    ("real-007", "References", "references"),
    ("real-008", "Problem Setting", "unclassified"),
    ("real-008", "Related Work", "related_work"),
    ("real-008", "Methodology", "methods"),
    ("real-008", "Experiments", "experiments"),
]

CONTENT_LABELS = {label.value for label in SectionLabel} - {SectionLabel.UNCLASSIFIED.value}


def load_pages_payload(doc_id: str) -> list[dict[str, object]]:
    path = CORPUS_DIR / doc_id / "pages.json"
    assert path.exists(), f"missing pages.json for {doc_id}"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(payload, list)
    return payload


# ---------------------------------------------------------------------------
# Corpus structure
# ---------------------------------------------------------------------------


def test_corpus_contains_exactly_twelve_documents() -> None:
    directories = sorted(path.name for path in CORPUS_DIR.iterdir() if path.is_dir())
    assert directories == ALL_DOC_IDS


def test_manifest_lists_all_documents_once() -> None:
    entries = load_manifest()
    assert sorted(entries) == ALL_DOC_IDS
    real_ids = [doc_id for doc_id, entry in entries.items() if entry.split == "real"]
    synthetic_ids = [doc_id for doc_id, entry in entries.items() if entry.split == "synthetic"]
    assert sorted(real_ids) == REAL_DOC_IDS
    assert sorted(synthetic_ids) == SYNTH_DOC_IDS


@pytest.mark.parametrize("doc_id", ALL_DOC_IDS)
def test_pages_have_sequential_unique_page_numbers(doc_id: str) -> None:
    payload = load_pages_payload(doc_id)
    assert 2 <= len(payload) <= 5  # specification section 3: 2-5 pages
    assert [item["page_number"] for item in payload] == list(range(1, len(payload) + 1))
    assert all(isinstance(item["text"], str) for item in payload)


@pytest.mark.parametrize("doc_id", ALL_DOC_IDS)
def test_pages_sha256_matches_manifest(doc_id: str) -> None:
    entry = load_manifest()[doc_id]
    assert compute_input_sha256(load_pages(doc_id)) == entry.pages_sha256


# ---------------------------------------------------------------------------
# Licensing constraints
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("doc_id", REAL_DOC_IDS)
def test_real_documents_use_verified_cc_by_4(doc_id: str) -> None:
    entry = load_manifest()[doc_id]
    assert entry.license == "CC-BY-4.0"
    assert entry.license in LICENSE_ALLOWLIST
    assert str(entry.license_url).rstrip("/") == "https://creativecommons.org/licenses/by/4.0"
    assert entry.source_url is not None
    assert "pmc.ncbi.nlm.nih.gov/articles/PMC" in str(entry.source_url)
    assert entry.authors
    assert all(author.strip() for author in entry.authors)
    assert entry.retrieval_date is not None
    assert entry.license_verified_by is not None
    assert entry.license_verified_at is not None


@pytest.mark.parametrize("doc_id", SYNTH_DOC_IDS)
def test_synthetic_documents_follow_synthetic_rules(doc_id: str) -> None:
    entry = load_manifest()[doc_id]
    assert entry.license == SYNTHETIC_LICENSE
    assert entry.authors is None
    assert entry.source_url is None


# ---------------------------------------------------------------------------
# Set A label coverage plan (specification section 3)
# ---------------------------------------------------------------------------


def test_coverage_plan_covers_all_thirteen_content_labels() -> None:
    planned = {label for _, _, label in COVERAGE_PLAN}
    # The plan may additionally stress 'unclassified' via non-IMRAD documents.
    assert planned - CONTENT_LABELS <= {SectionLabel.UNCLASSIFIED.value}
    assert CONTENT_LABELS - planned == set()


@pytest.mark.parametrize(("doc_id", "heading", "label"), COVERAGE_PLAN)
def test_planned_heading_lines_exist_in_real_pages(doc_id: str, heading: str, label: str) -> None:
    pattern = re.compile(rf"^(?:\d+(?:\.\d+)*\.?\s+)?{re.escape(heading)}\s*$", re.IGNORECASE)
    lines = [line for page in load_pages(doc_id) for line in page.text.split("\n")]
    assert any(pattern.match(line) for line in lines), f"{doc_id}: missing heading {heading!r}"


def load_pages(doc_id: str) -> list[SourcePageDTO]:
    return [
        SourcePageDTO(page_number=item["page_number"], text=item["text"])
        for item in load_pages_payload(doc_id)
    ]


def load_manifest() -> dict[str, ManifestEntry]:
    raw = json.loads((CORPUS_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert isinstance(raw, list)
    entries = [ManifestEntry.model_validate(item) for item in raw]
    validate_manifest(entries)
    return {entry.doc_id: entry for entry in entries}


# ---------------------------------------------------------------------------
# Synthetic stress scenarios (specification section 3, set B)
# ---------------------------------------------------------------------------


def _page_texts(doc_id: str) -> list[str]:
    return [page.text for page in load_pages(doc_id)]


def test_b1_nested_numbering_headings() -> None:
    lines = [line for text in _page_texts("synth-001") for line in text.split("\n")]
    assert any(re.match(r"^\d+\.\s", line) for line in lines)
    assert any(re.match(r"^\d+\.\d+\.\s", line) for line in lines)
    assert any(re.match(r"^\d+\.\d+\.\d+\.\s", line) for line in lines)


def test_b2_headers_footers_and_numbered_references() -> None:
    pages = _page_texts("synth-002")
    for index, text in enumerate(pages, 1):
        lines = text.split("\n")
        assert lines[0] == f"Synthetic Benchmark Document - Page {index}"
        assert lines[-1] == f"Prepared for internal benchmarking only - Page {index}"
    lines = [line for text in pages for line in text.split("\n")]
    assert sum(1 for line in lines if re.match(r"^\[\d+\]\s", line)) >= 4


def test_b3_mixed_english_russian_headings_with_unicode() -> None:
    pages = _page_texts("synth-003")
    joined = "\n".join(pages)
    assert "Аннотация" in joined
    assert "Введение" in joined
    assert "Методы" in joined
    assert "Результаты — Results" in joined
    assert "Заключение" in joined
    assert "\U0001f600" in joined  # emoji
    assert "例子" in joined  # CJK
    assert "\u00e9" in joined  # combining-safe Latin


def test_b4_no_headings_with_empty_and_whitespace_pages() -> None:
    pages = _page_texts("synth-004")
    assert any(page == "" for page in pages)
    assert any(page.strip() == "" and page != "" for page in pages)
    lines = [line for text in pages for line in text.split("\n")]
    assert not any(re.match(r"^\d+(?:\.\d+)*\.?\s", line) for line in lines)
    known_heading_words = {label.value for label in SectionLabel} | {"abstract"}
    assert not any(line.strip().lower() in known_heading_words for line in lines)


def test_synthetic_generator_is_deterministic() -> None:
    regenerated = build_all_documents()
    assert sorted(regenerated) == SYNTH_DOC_IDS
    for doc_id, payload in regenerated.items():
        assert payload == load_pages_payload(doc_id), f"{doc_id} differs from committed pages.json"
