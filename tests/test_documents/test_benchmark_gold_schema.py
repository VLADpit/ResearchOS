"""Unit tests for the segmentation benchmark schemas and corpus validator.

No database, no corpus files, no network: everything runs on in-memory
payloads and synthetic page texts. The tests cover valid and invalid data,
boundary offsets, empty pages, wrong digests, unknown fields, missing
pages, ambiguous lines, nullable report metrics and the licensing/synthetic
manifest rules.
"""

import pytest
from benchmarks.segmentation.evaluator import (
    GOLD_SCHEMA_VERSION,
    AmbiguousLine,
    BenchmarkReport,
    ClassificationMetrics,
    DetectionMetrics,
    DocumentReport,
    GoldDocument,
    GoldHeading,
    ManifestEntry,
    heading_intersects_ambiguous_lines,
    line_count,
    line_interval,
    validate_gold_document,
    validate_manifest,
)
from pydantic import ValidationError

from researchos.documents.structuring import SectionLabel, SourcePageDTO
from researchos.documents.structuring.serialization import compute_input_sha256

PAGE_TEXT = "Introduction\nThis is the intro body.\n\nMethods\nWe collected data.\n"
INTRO_SPAN = (0, 12)
METHODS_SPAN = (38, 45)


def _pages(*texts: str) -> list[SourcePageDTO]:
    return [SourcePageDTO(page_number=index, text=text) for index, text in enumerate(texts, 1)]


def _gold_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "schema_version": GOLD_SCHEMA_VERSION,
        "doc_id": "real-001",
        "split": "real",
        "pages_sha256": compute_input_sha256(_pages(PAGE_TEXT, "")),
        "headings": [
            {
                "page_number": 1,
                "start_offset": INTRO_SPAN[0],
                "end_offset": INTRO_SPAN[1],
                "line_index": 0,
                "label": "introduction",
                "level": 1,
                "annotator": "vladp",
                "adjudicated": False,
            },
            {
                "page_number": 1,
                "start_offset": METHODS_SPAN[0],
                "end_offset": METHODS_SPAN[1],
                "line_index": 3,
                "label": "methods",
                "level": 1,
                "annotator": "vladp",
                "adjudicated": True,
            },
        ],
        "ambiguous_lines": [],
        "annotation_rules_version": 1,
    }
    payload.update(overrides)
    return payload


def _valid_gold() -> GoldDocument:
    return GoldDocument.model_validate(_gold_payload())


# ---------------------------------------------------------------------------
# Gold schema: valid data
# ---------------------------------------------------------------------------


def test_valid_gold_document_parses() -> None:
    gold = _valid_gold()
    assert gold.doc_id == "real-001"
    assert gold.split == "real"
    assert len(gold.headings) == 2
    assert gold.headings[0].label is SectionLabel.INTRODUCTION
    assert gold.headings[1].adjudicated is True


@pytest.mark.parametrize("label", [label.value for label in SectionLabel])
def test_gold_heading_accepts_every_section_label(label: str) -> None:
    heading = GoldHeading(
        page_number=1,
        start_offset=0,
        end_offset=5,
        line_index=0,
        label=label,
        level=1,
        annotator="vladp",
    )
    assert heading.label == SectionLabel(label)


def test_gold_document_roundtrips_through_json() -> None:
    gold = _valid_gold()
    restored = GoldDocument.model_validate_json(gold.model_dump_json())
    assert restored == gold


def test_gold_document_allows_empty_headings_and_ambiguous_lines() -> None:
    gold = GoldDocument.model_validate(_gold_payload(headings=[], ambiguous_lines=[]))
    assert gold.headings == []
    assert gold.ambiguous_lines == []


# ---------------------------------------------------------------------------
# Gold schema: invalid data
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("version", [0, -1])
def test_gold_rejects_non_positive_schema_version(version: int) -> None:
    with pytest.raises(ValidationError):
        GoldDocument.model_validate(_gold_payload(schema_version=version))


def test_gold_rejects_unsupported_schema_version() -> None:
    with pytest.raises(ValidationError, match="schema version"):
        GoldDocument.model_validate(_gold_payload(schema_version=2))


def test_gold_rejects_unknown_field() -> None:
    with pytest.raises(ValidationError):
        GoldDocument.model_validate(_gold_payload(extra_field="x"))


def test_gold_heading_rejects_unknown_field() -> None:
    with pytest.raises(ValidationError):
        GoldHeading(
            page_number=1,
            start_offset=0,
            end_offset=5,
            line_index=0,
            label="introduction",
            level=1,
            annotator="vladp",
            confidence=0.9,
        )


def test_gold_rejects_unknown_ambiguous_line_field() -> None:
    with pytest.raises(ValidationError):
        AmbiguousLine(page_number=1, line_index=0, note="note", reason="why")


@pytest.mark.parametrize("sha", ["A" * 64, "a" * 63, "a" * 65, "z" * 64, ""])
def test_gold_rejects_malformed_pages_sha256(sha: str) -> None:
    with pytest.raises(ValidationError):
        GoldDocument.model_validate(_gold_payload(pages_sha256=sha))


def test_gold_rejects_invalid_label() -> None:
    payload = _gold_payload()
    headings = payload["headings"]
    assert isinstance(headings, list)
    first = headings[0]
    assert isinstance(first, dict)
    first["label"] = "summary"
    with pytest.raises(ValidationError):
        GoldDocument.model_validate(payload)


def test_gold_rejects_invalid_split() -> None:
    with pytest.raises(ValidationError):
        GoldDocument.model_validate(_gold_payload(split="mixed"))


def test_gold_rejects_negative_line_index() -> None:
    with pytest.raises(ValidationError):
        GoldHeading(
            page_number=1,
            start_offset=0,
            end_offset=5,
            line_index=-1,
            label="introduction",
            level=1,
            annotator="vladp",
        )


def test_gold_heading_rejects_empty_span() -> None:
    with pytest.raises(ValidationError, match="non-empty"):
        GoldHeading(
            page_number=1,
            start_offset=5,
            end_offset=5,
            line_index=0,
            label="introduction",
            level=1,
            annotator="vladp",
        )


def test_gold_heading_rejects_reversed_span() -> None:
    with pytest.raises(ValidationError, match="non-empty"):
        GoldHeading(
            page_number=1,
            start_offset=10,
            end_offset=5,
            line_index=0,
            label="introduction",
            level=1,
            annotator="vladp",
        )


def test_gold_heading_rejects_zero_level_and_empty_annotator() -> None:
    with pytest.raises(ValidationError):
        GoldHeading(
            page_number=1,
            start_offset=0,
            end_offset=5,
            line_index=0,
            label="introduction",
            level=0,
            annotator="vladp",
        )
    with pytest.raises(ValidationError):
        GoldHeading(
            page_number=1,
            start_offset=0,
            end_offset=5,
            line_index=0,
            label="introduction",
            level=1,
            annotator="",
        )


def test_ambiguous_line_requires_note() -> None:
    with pytest.raises(ValidationError):
        AmbiguousLine(page_number=1, line_index=0, note="")


# ---------------------------------------------------------------------------
# Line-interval helpers (specification 5.4)
# ---------------------------------------------------------------------------


def test_line_count_and_intervals() -> None:
    assert line_count(PAGE_TEXT) == 6
    assert line_count("") == 1
    assert line_interval(PAGE_TEXT, 0) == (0, 13)
    assert line_interval(PAGE_TEXT, 2) == (37, 38)  # empty middle line
    assert line_interval(PAGE_TEXT, 4) == (46, 65)  # final line ends at len(text)
    # The empty line after a trailing newline is a valid interval.
    assert line_interval(PAGE_TEXT, 5) == (65, 65)
    assert line_interval("", 0) == (0, 0)


@pytest.mark.parametrize("line_index", [-1, 6, 100])
def test_line_interval_rejects_out_of_range(line_index: int) -> None:
    with pytest.raises(ValueError, match="out of range"):
        line_interval(PAGE_TEXT, line_index)


def test_heading_intersects_ambiguous_lines() -> None:
    heading = GoldHeading(
        page_number=1,
        start_offset=METHODS_SPAN[0],
        end_offset=METHODS_SPAN[1],
        line_index=3,
        label="methods",
        level=1,
        annotator="vladp",
    )
    intro = GoldHeading(
        page_number=1,
        start_offset=INTRO_SPAN[0],
        end_offset=INTRO_SPAN[1],
        line_index=0,
        label="introduction",
        level=1,
        annotator="vladp",
    )
    on_same_line = [AmbiguousLine(page_number=1, line_index=3, note="numbered vs heading")]
    on_other_line = [AmbiguousLine(page_number=1, line_index=0, note="note")]
    on_other_page = [AmbiguousLine(page_number=2, line_index=0, note="note")]

    assert heading_intersects_ambiguous_lines(heading, PAGE_TEXT, on_same_line) is True
    assert heading_intersects_ambiguous_lines(intro, PAGE_TEXT, on_same_line) is False
    assert heading_intersects_ambiguous_lines(heading, PAGE_TEXT, on_other_line) is False
    assert heading_intersects_ambiguous_lines(heading, PAGE_TEXT, on_other_page) is False
    assert heading_intersects_ambiguous_lines(heading, PAGE_TEXT, []) is False


# ---------------------------------------------------------------------------
# Corpus validator
# ---------------------------------------------------------------------------


def test_validator_accepts_valid_gold() -> None:
    validate_gold_document(_valid_gold(), _pages(PAGE_TEXT, ""))


def test_validator_rejects_wrong_pages_sha256() -> None:
    gold = GoldDocument.model_validate(_gold_payload(pages_sha256="b" * 64))
    with pytest.raises(ValueError, match="pages_sha256"):
        validate_gold_document(gold, _pages(PAGE_TEXT, ""))


def test_validator_rejects_missing_page_reference() -> None:
    payload = _gold_payload()
    headings = payload["headings"]
    assert isinstance(headings, list)
    first = headings[0]
    assert isinstance(first, dict)
    first["page_number"] = 5
    gold = GoldDocument.model_validate(payload)
    with pytest.raises(ValueError, match="unknown page"):
        validate_gold_document(gold, _pages(PAGE_TEXT, ""))


def test_validator_rejects_missing_ambiguous_page_reference() -> None:
    pages = _pages(PAGE_TEXT, "")
    gold = GoldDocument.model_validate(
        _gold_payload(
            headings=[],
            ambiguous_lines=[{"page_number": 9, "line_index": 0, "note": "note"}],
        )
    )
    with pytest.raises(ValueError, match="unknown page"):
        validate_gold_document(gold, pages)


def test_validator_rejects_out_of_bounds_offsets() -> None:
    payload = _gold_payload()
    headings = payload["headings"]
    assert isinstance(headings, list)
    first = headings[0]
    assert isinstance(first, dict)
    first["end_offset"] = len(PAGE_TEXT) + 1
    gold = GoldDocument.model_validate(payload)
    with pytest.raises(ValueError, match="out of bounds"):
        validate_gold_document(gold, _pages(PAGE_TEXT, ""))


def test_validator_rejects_line_index_beyond_page_lines() -> None:
    payload = _gold_payload()
    headings = payload["headings"]
    assert isinstance(headings, list)
    first = headings[0]
    assert isinstance(first, dict)
    first["line_index"] = 99
    gold = GoldDocument.model_validate(payload)
    with pytest.raises(ValueError, match="line index"):
        validate_gold_document(gold, _pages(PAGE_TEXT, ""))


def test_validator_rejects_ambiguous_line_index_beyond_page_lines() -> None:
    gold = GoldDocument.model_validate(
        _gold_payload(
            headings=[],
            ambiguous_lines=[{"page_number": 1, "line_index": 6, "note": "note"}],
        )
    )
    with pytest.raises(ValueError, match="line index"):
        validate_gold_document(gold, _pages(PAGE_TEXT, ""))


def test_validator_rejects_span_outside_anchor_line() -> None:
    payload = _gold_payload()
    headings = payload["headings"]
    assert isinstance(headings, list)
    first = headings[0]
    assert isinstance(first, dict)
    # The Introduction span [0, 12) does not fit into line 1 [13, 37).
    first["line_index"] = 1
    gold = GoldDocument.model_validate(payload)
    with pytest.raises(ValueError, match="anchor line"):
        validate_gold_document(gold, _pages(PAGE_TEXT, ""))


def test_validator_accepts_empty_pages_without_headings() -> None:
    pages = _pages("", "   \n\t")
    gold = GoldDocument.model_validate(
        _gold_payload(
            doc_id="synth-004",
            split="synthetic",
            pages_sha256=compute_input_sha256(pages),
            headings=[],
            ambiguous_lines=[],
        )
    )
    validate_gold_document(gold, pages)


def test_validator_accepts_document_of_only_empty_pages() -> None:
    # Regression (audit point 1, synthetic B4): a document built entirely of
    # empty pages is valid; only the page list itself must be non-empty.
    pages = _pages("", "", "")
    gold = GoldDocument.model_validate(
        _gold_payload(
            doc_id="synth-004",
            split="synthetic",
            pages_sha256=compute_input_sha256(pages),
            headings=[],
            ambiguous_lines=[
                {"page_number": 1, "line_index": 0, "note": "empty page line"},
                {"page_number": 3, "line_index": 0, "note": "empty page line"},
            ],
        )
    )
    validate_gold_document(gold, pages)


def test_validator_accepts_ambiguous_lines_on_whitespace_pages() -> None:
    pages = _pages("   \n\t")
    gold = GoldDocument.model_validate(
        _gold_payload(
            pages_sha256=compute_input_sha256(pages),
            headings=[],
            ambiguous_lines=[
                {"page_number": 1, "line_index": 0, "note": "whitespace line"},
                {"page_number": 1, "line_index": 1, "note": "final whitespace line"},
            ],
        )
    )
    validate_gold_document(gold, pages)


def test_validator_rejects_ambiguous_line_beyond_whitespace_page_lines() -> None:
    pages = _pages("   \n\t")
    gold = GoldDocument.model_validate(
        _gold_payload(
            pages_sha256=compute_input_sha256(pages),
            headings=[],
            ambiguous_lines=[{"page_number": 1, "line_index": 2, "note": "beyond lines"}],
        )
    )
    with pytest.raises(ValueError, match="line index"):
        validate_gold_document(gold, pages)


def test_validator_rejects_heading_on_empty_page() -> None:
    pages = _pages(PAGE_TEXT, "")
    gold = GoldDocument.model_validate(
        _gold_payload(
            headings=[
                {
                    "page_number": 2,
                    "start_offset": 0,
                    "end_offset": 3,
                    "line_index": 0,
                    "label": "conclusion",
                    "level": 1,
                    "annotator": "vladp",
                }
            ]
        )
    )
    with pytest.raises(ValueError, match="out of bounds"):
        validate_gold_document(gold, pages)


def test_validator_rejects_empty_pages_sequence() -> None:
    pages = _pages(PAGE_TEXT)
    gold = GoldDocument.model_validate(_gold_payload(pages_sha256=compute_input_sha256(pages)))
    with pytest.raises(ValueError, match="at least one page"):
        validate_gold_document(gold, [])


def test_validator_rejects_duplicate_page_numbers() -> None:
    pages = [SourcePageDTO(page_number=1, text="a"), SourcePageDTO(page_number=1, text="b")]
    gold = GoldDocument.model_validate(_gold_payload(pages_sha256=compute_input_sha256(pages)))
    with pytest.raises(ValueError, match="duplicate"):
        validate_gold_document(gold, pages)


# ---------------------------------------------------------------------------
# Manifest schema
# ---------------------------------------------------------------------------


def _real_manifest_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "doc_id": "real-001",
        "split": "real",
        "title": "A Study of Something",
        "authors": ["Vlad P"],
        "source_url": "https://arxiv.org/abs/2001.00001",
        "license": "CC-BY-4.0",
        "license_url": "https://creativecommons.org/licenses/by/4.0/",
        "license_verified": True,
        "license_verified_by": "vladp",
        "license_verified_at": "2026-12-14",
        "retrieval_date": "2026-12-14",
        "pages_sha256": "a" * 64,
    }
    payload.update(overrides)
    return payload


def _synthetic_manifest_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "doc_id": "synth-001",
        "split": "synthetic",
        "title": "Synthetic Stress Document",
        "authors": None,
        "source_url": None,
        "license": "project-internal",
        "license_url": None,
        "license_verified": True,
        "license_verified_by": "vladp",
        "license_verified_at": "2026-12-14",
        "retrieval_date": None,
        "pages_sha256": "b" * 64,
    }
    payload.update(overrides)
    return payload


@pytest.mark.parametrize(
    "license", ["CC0-1.0", "CC-BY-4.0", "MIT", "Unlicense", "LicenseRef-PublicDomain"]
)
def test_manifest_accepts_allowlisted_licenses(license: str) -> None:
    evidence = (
        {"license_evidence_url": "https://creativecommons.org/publicdomain/zero/1.0/"}
        if license == "LicenseRef-PublicDomain"
        else {}
    )
    entry = ManifestEntry.model_validate(_real_manifest_payload(license=license, **evidence))
    assert entry.license == license


def test_manifest_rejects_license_outside_allowlist() -> None:
    with pytest.raises(ValidationError, match="allowlist"):
        ManifestEntry.model_validate(_real_manifest_payload(license="GPL-3.0"))


def test_manifest_requires_public_domain_evidence_url() -> None:
    payload = _real_manifest_payload(license="LicenseRef-PublicDomain")
    with pytest.raises(ValidationError, match="license_evidence_url"):
        ManifestEntry.model_validate(payload)


def test_manifest_accepts_public_domain_with_evidence_url() -> None:
    entry = ManifestEntry.model_validate(
        _real_manifest_payload(
            license="LicenseRef-PublicDomain",
            license_evidence_url="https://example.org/public-domain-notice",
        )
    )
    assert entry.license_evidence_url is not None


@pytest.mark.parametrize("field", ["license_url", "source_url", "authors", "retrieval_date"])
def test_manifest_real_requires_attribution_fields(field: str) -> None:
    with pytest.raises(ValidationError):
        ManifestEntry.model_validate(_real_manifest_payload(**{field: None}))


def test_manifest_real_rejects_empty_authors() -> None:
    with pytest.raises(ValidationError, match="authors"):
        ManifestEntry.model_validate(_real_manifest_payload(authors=[]))


@pytest.mark.parametrize("value", [False, None, "true", "1"])
def test_manifest_requires_literal_true_license_verified(value: object) -> None:
    with pytest.raises(ValidationError):
        ManifestEntry.model_validate(_real_manifest_payload(license_verified=value))


def test_manifest_rejects_missing_license_verified() -> None:
    payload = _real_manifest_payload()
    del payload["license_verified"]
    with pytest.raises(ValidationError):
        ManifestEntry.model_validate(payload)


@pytest.mark.parametrize("field", ["license_verified_by", "license_verified_at"])
def test_manifest_requires_manual_verification_records(field: str) -> None:
    with pytest.raises(ValidationError, match=field):
        ManifestEntry.model_validate(_real_manifest_payload(**{field: None}))


def test_manifest_rejects_malformed_urls() -> None:
    with pytest.raises(ValidationError):
        ManifestEntry.model_validate(_real_manifest_payload(source_url="not-a-url"))
    with pytest.raises(ValidationError):
        ManifestEntry.model_validate(
            _real_manifest_payload(license_url="ftp://creativecommons.org/licenses/by/4.0/")
        )


def test_manifest_rejects_unknown_field() -> None:
    with pytest.raises(ValidationError):
        ManifestEntry.model_validate(_real_manifest_payload(provenance="trust me"))


def test_manifest_rejects_malformed_pages_sha256() -> None:
    with pytest.raises(ValidationError):
        ManifestEntry.model_validate(_real_manifest_payload(pages_sha256="short"))


# ---------------------------------------------------------------------------
# Synthetic manifest rules
# ---------------------------------------------------------------------------


def test_manifest_accepts_valid_synthetic_entry() -> None:
    entry = ManifestEntry.model_validate(_synthetic_manifest_payload())
    assert entry.split == "synthetic"
    assert entry.authors is None
    assert entry.source_url is None


def test_manifest_synthetic_requires_internal_license() -> None:
    for license in ["CC-BY-4.0", "CC0-1.0", "LicenseRef-PublicDomain"]:
        with pytest.raises(ValidationError, match="project-internal"):
            ManifestEntry.model_validate(_synthetic_manifest_payload(license=license))


def test_manifest_synthetic_forbids_source_url() -> None:
    with pytest.raises(ValidationError, match="source_url"):
        ManifestEntry.model_validate(
            _synthetic_manifest_payload(source_url="https://example.org/x")
        )


def test_manifest_synthetic_forbids_authors() -> None:
    with pytest.raises(ValidationError, match="authors"):
        ManifestEntry.model_validate(_synthetic_manifest_payload(authors=["Someone"]))


def test_manifest_synthetic_allows_missing_verification_records() -> None:
    # Regression (audit point 2): specification 9 imposes no manual
    # verification records on synthetic documents (license-clean by
    # construction); only real documents require them.
    entry = ManifestEntry.model_validate(
        _synthetic_manifest_payload(license_verified_by=None, license_verified_at=None)
    )
    assert entry.license_verified_by is None
    assert entry.license_verified_at is None


def test_manifest_synthetic_still_requires_literal_true_license_verified() -> None:
    with pytest.raises(ValidationError):
        ManifestEntry.model_validate(_synthetic_manifest_payload(license_verified=False))


def test_validate_manifest_enforces_unique_doc_ids() -> None:
    entries = [
        ManifestEntry.model_validate(_real_manifest_payload()),
        ManifestEntry.model_validate(_synthetic_manifest_payload()),
    ]
    validate_manifest(entries)
    with pytest.raises(ValueError, match="duplicate"):
        validate_manifest([entries[0], ManifestEntry.model_validate(_real_manifest_payload())])


def test_validate_manifest_accepts_empty_list() -> None:
    validate_manifest([])


# ---------------------------------------------------------------------------
# Report schemas
# ---------------------------------------------------------------------------


def _detection(tp: int, fp: int, fn: int) -> DetectionMetrics:
    return DetectionMetrics.model_validate(
        {
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": None if tp + fp == 0 else tp / (tp + fp),
            "recall": None if tp + fn == 0 else tp / (tp + fn),
            "f1": None if tp + fp + fn == 0 else 2 * tp / (2 * tp + fp + fn),
        }
    )


def _document_report_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "doc_id": "real-001",
        "split": "real",
        "detection": _detection(tp=1, fp=0, fn=0).model_dump(),
        "classification": {
            "matched_count": 1,
            "classes": ["introduction"],
            "per_class_f1": {"introduction": 1.0},
            "macro_f1": 1.0,
            "classification_accuracy": 1.0,
            "unclassified_accuracy": None,
        },
        "coverage": 1.0,
        "overlap_chars": 0,
        "provenance_valid": True,
    }
    payload.update(overrides)
    return payload


def test_report_accepts_valid_document_report() -> None:
    report = DocumentReport.model_validate(_document_report_payload())
    assert report.detection.f1 == 1.0
    assert report.classification.classes == [SectionLabel.INTRODUCTION]


def test_report_roundtrips_through_json() -> None:
    report = DocumentReport.model_validate(_document_report_payload())
    restored = DocumentReport.model_validate_json(report.model_dump_json())
    assert restored == report


def test_report_empty_document_keeps_all_metrics_null() -> None:
    detection = _detection(tp=0, fp=0, fn=0)
    assert detection.precision is None
    assert detection.recall is None
    assert detection.f1 is None
    classification = ClassificationMetrics(matched_count=0)
    assert classification.macro_f1 is None
    assert classification.classification_accuracy is None
    report = DocumentReport.model_validate(
        _document_report_payload(
            detection=detection.model_dump(), classification=classification.model_dump()
        )
    )
    assert report.coverage == 1.0


def test_report_only_fn_keeps_f1_at_zero() -> None:
    detection = _detection(tp=0, fp=0, fn=3)
    assert detection.precision is None
    assert detection.recall == 0.0
    assert detection.f1 == 0.0


def test_report_only_fp_keeps_f1_at_zero() -> None:
    detection = _detection(tp=0, fp=2, fn=0)
    assert detection.precision == 0.0
    assert detection.recall is None
    assert detection.f1 == 0.0


def test_report_rejects_null_precision_with_predictions() -> None:
    with pytest.raises(ValidationError, match="precision"):
        DetectionMetrics(tp=1, fp=1, fn=0, precision=None, recall=0.5, f1=2 / 3)


def test_report_rejects_defined_recall_without_gold() -> None:
    with pytest.raises(ValidationError, match="recall"):
        DetectionMetrics(tp=0, fp=2, fn=0, precision=0.0, recall=0.5, f1=0.0)


def test_report_rejects_null_f1_with_counters() -> None:
    with pytest.raises(ValidationError, match="f1"):
        DetectionMetrics(tp=0, fp=0, fn=1, precision=None, recall=0.0, f1=None)


def test_report_rejects_out_of_range_metric() -> None:
    with pytest.raises(ValidationError):
        DetectionMetrics(tp=1, fp=0, fn=0, precision=1.5, recall=1.0, f1=1.0)


def test_report_rejects_negative_counters() -> None:
    with pytest.raises(ValidationError):
        DetectionMetrics(tp=-1, fp=0, fn=0)


def test_report_matched_zero_forces_null_classification() -> None:
    with pytest.raises(ValidationError, match="null classification"):
        ClassificationMetrics(
            matched_count=0,
            classes=["introduction"],
            per_class_f1={"introduction": 0.0},
            macro_f1=0.0,
            classification_accuracy=0.0,
        )


def test_report_matched_positive_requires_defined_accuracy() -> None:
    with pytest.raises(ValidationError, match="classification_accuracy"):
        ClassificationMetrics(matched_count=2, macro_f1=None, classification_accuracy=None)


def test_report_allows_null_macro_f1_with_unclassified_only_matches() -> None:
    metrics = ClassificationMetrics(
        matched_count=1,
        classes=[],
        per_class_f1={},
        macro_f1=None,
        classification_accuracy=1.0,
        unclassified_accuracy=1.0,
    )
    assert metrics.macro_f1 is None


def test_report_rejects_macro_f1_with_empty_class_set() -> None:
    # Regression (audit point 3, specification 5.3): an empty class set L
    # forces macro_f1 to null even when matched pairs exist.
    with pytest.raises(ValidationError, match="class set is empty"):
        ClassificationMetrics(
            matched_count=1,
            classes=[],
            per_class_f1={},
            macro_f1=0.5,
            classification_accuracy=1.0,
        )


def test_report_allows_null_unclassified_accuracy_with_nonempty_classes() -> None:
    # Regression (audit point 3): no gold-unclassified matched pair means
    # unclassified_accuracy stays null while other metrics are defined.
    metrics = ClassificationMetrics(
        matched_count=2,
        classes=["introduction", "methods"],
        per_class_f1={"introduction": 1.0, "methods": 0.0},
        macro_f1=0.5,
        classification_accuracy=0.5,
        unclassified_accuracy=None,
    )
    assert metrics.unclassified_accuracy is None
    assert metrics.macro_f1 == 0.5


def test_report_rejects_per_class_keys_outside_classes() -> None:
    with pytest.raises(ValidationError, match="subset"):
        ClassificationMetrics(
            matched_count=1,
            classes=["introduction"],
            per_class_f1={"methods": 0.5},
            macro_f1=0.5,
            classification_accuracy=0.0,
        )


def test_report_rejects_out_of_range_coverage_and_overlap() -> None:
    with pytest.raises(ValidationError):
        DocumentReport.model_validate(_document_report_payload(coverage=1.2))
    with pytest.raises(ValidationError):
        DocumentReport.model_validate(_document_report_payload(overlap_chars=-1))


def _split_report(document_count: int) -> dict[str, object]:
    return {
        "document_count": document_count,
        "detection": _detection(tp=0, fp=0, fn=0).model_dump(),
        "classification": ClassificationMetrics(matched_count=0).model_dump(),
    }


def _benchmark_report_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "structurer_name": "heuristic-segmenter",
        "structurer_version": "0.1.0",
        "git_sha": "b4487e7",
        "annotation_rules_version": 1,
        "corpus_sha256": "c" * 64,
        "deterministic": True,
        "documents": [_document_report_payload()],
        "real": _split_report(1),
        "synthetic": _split_report(0),
    }
    payload.update(overrides)
    return payload


def test_benchmark_report_accepts_valid_payload() -> None:
    report = BenchmarkReport.model_validate(_benchmark_report_payload())
    assert report.structurer_name == "heuristic-segmenter"
    assert len(report.documents) == 1
    assert report.real.detection.f1 is None


def test_benchmark_report_roundtrips_through_json() -> None:
    report = BenchmarkReport.model_validate(_benchmark_report_payload())
    restored = BenchmarkReport.model_validate_json(report.model_dump_json())
    assert restored == report


@pytest.mark.parametrize("git_sha", ["main", "zzzzzzz", "b4487e", ""])
def test_benchmark_report_rejects_malformed_git_sha(git_sha: str) -> None:
    with pytest.raises(ValidationError):
        BenchmarkReport.model_validate(_benchmark_report_payload(git_sha=git_sha))


def test_benchmark_report_rejects_malformed_corpus_sha256() -> None:
    with pytest.raises(ValidationError):
        BenchmarkReport.model_validate(_benchmark_report_payload(corpus_sha256="C" * 64))


def test_benchmark_report_rejects_unknown_field() -> None:
    with pytest.raises(ValidationError):
        BenchmarkReport.model_validate(_benchmark_report_payload(ci_run=42))


def test_benchmark_report_accepts_full_git_sha() -> None:
    report = BenchmarkReport.model_validate(
        _benchmark_report_payload(git_sha="b4487e7" * 5 + "b" * 5)
    )
    assert len(report.git_sha) == 40
