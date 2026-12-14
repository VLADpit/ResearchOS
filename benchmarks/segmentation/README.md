# Segmentation Benchmark

Deterministic evaluation of the heuristic document segmenter
(`heuristic-segmenter`) against a manually annotated gold corpus. The full
specification lives in `docs/segmentation_benchmark_review.md`; this README
documents what is implemented so far.

## Current scope (tasks 05.13.1–05.13.2)

Implemented:

- `evaluator/gold_schema.py` — Pydantic v2 schemas for `gold.json`,
  `manifest.json` and benchmark run artifacts, plus the corpus validator
  (`validate_gold_document`, `validate_manifest`) and the line-interval
  helpers of specification section 5.4.
- `corpus/` — the 12-document benchmark corpus (task 05.13.2): 8 real
  documents (6 IMRAD + 2 non-IMRAD) and 4 synthetic stress documents
  (B1–B4), each with `pages.json`, plus `manifest.json` with licensing
  metadata. Note: for the real documents only automated license checks are
  recorded so far; the manual per-document review required by
  specification section 9 is still pending (see "Current verification
  status" below).
- Deterministic synthetic generator: `scripts/generate_synthetic_corpus.py`
  (stdlib only, no LLM; reruns produce byte-identical files).
- Schema and validator tests in `tests/test_documents/test_benchmark_gold_schema.py`;
  corpus structure, hash, license, coverage and scenario tests in
  `tests/test_documents/test_benchmark_corpus.py`.

Not implemented yet (future tasks 05.13.4–05.13.6): matching and metrics
(`metrics.py`), report assembly (`report.py`), the CLI runner
(`scripts/run_segmentation_benchmark.py`) and CI smoke tests.

Gold annotations (`gold.json`, task 05.13.3) exist for all 12 documents as a
**draft wave**: they are produced by the deterministic builder
`scripts/generate_gold_drafts.py` from a hand-curated heading plan (the
builder never runs the segmenter; every span is computed by exact line
matching against the committed `pages.json` and validated with
`validate_gold_document`). All headings are recorded with
`annotator: "cline-agent-draft"` and `adjudicated: false` — the human review
and adjudication pass (specification section 4, rule 6) is still required
before the gold is final. Genuinely disputed lines are excluded from
matching via `ambiguous_lines`; bibliography entries, running headers and
footers are never headings (rule 4). Tests:
`tests/test_documents/test_benchmark_gold.py`.

The evaluator lives in `benchmarks/` on purpose: it is evaluation
infrastructure, not domain code, and never imported by `src/researchos`.

## Corpus (task 05.13.2)

Layout (specification section 7):

```
corpus/
  manifest.json        # 12 entries: attribution, licensing, pages_sha256
  real-001/ ... real-008/   # 6 IMRAD + 2 non-IMRAD (Case presentation, Problem Setting)
  synth-001/ ... synth-004/ # stress scenarios B1-B4
```

Set A covers all 13 content `SectionLabel` values (plus an `unclassified`
stress via non-IMRAD headings); the per-document heading plan lives in
`COVERAGE_PLAN` in `tests/test_documents/test_benchmark_corpus.py` and is
asserted against the actual page text.

Real documents: first 2–5 logical pages of open-access articles extracted
with deterministic normalization from PMC full-text XML (JATS) — these are
not verbatim reproductions of the publisher's files (see "Logical
pagination and text normalization limits" below). Extraction rules
(deterministic):

- text starts at the `Abstract` (structured abstract subsections, e.g.
  Frontiers-style Background/Methods, render their titles as lines);
- section titles, paragraphs and reference entries become one line each;
  whitespace inside a line is collapsed to single spaces;
- tables, figures, footnotes and supplementary material are excluded;
- pages are logical chunks of at most 6000 characters split at line
  boundaries, capped at 5 pages (specification section 3).

The committed `pages.json` files are the canonical corpus artifacts; their
digests are pinned by `pages_sha256` in the manifest. Re-extraction from the
sources is not part of CI (no network in CI, per specification section 8).

### Logical pagination and text normalization limits

Real-document `pages.json` texts are **normalized extractions**, not
verbatim reproductions of the publisher's files. These limits are accepted
by design and must be understood when reading the corpus and the future
gold annotations:

- **Logical pagination.** Pages are deterministic *logical* chunks of at
  most 6000 characters split at line boundaries, capped at 5 pages
  (specification section 3). They do not correspond to the physical page
  breaks of the source article or PDF, and `page_number` indexes these
  logical chunks only. Gold offsets, provenance spans and benchmark
  metrics are defined against these logical pages — never against the
  publisher's printed page numbers, which are not recoverable from the
  committed artifacts.
- **Text normalization.** Extraction collapses whitespace inside each line
  to single spaces, renders one section title / paragraph / reference entry
  per line, and excludes tables, figures, footnotes and supplementary
  material. Original line wrapping, intra-line spacing and JATS XML markup
  are therefore not preserved byte-for-byte.
- The canonical artifact is the committed `pages.json` (pinned by
  `pages_sha256`); the provenance and text-coverage invariants of the
  benchmark (specification sections 5.5–5.6) apply to this text, not to the
  publisher's original document. Any future re-extraction must be treated
  as a corpus change (new digests, re-verification), not as a refresh.

Synthetic documents are generated by `scripts/generate_synthetic_corpus.py`:

- `synth-001` (B1): nested numbered headings (`1.`, `2.3`, `4.1.2`);
- `synth-002` (B2): running headers, footers and numbered bibliographic
  entries;
- `synth-003` (B3): mixed English/Russian headings with Unicode content
  (emoji, CJK, diacritics);
- `synth-004` (B4): a document without headings, including an empty page
  and a whitespace-only page.

Regenerate and verify with:

```powershell
uv run python scripts/generate_synthetic_corpus.py
uv run pytest tests/test_documents/test_benchmark_corpus.py
```

## JSON formats

### `pages.json` — input pages (per document folder)

An array of pages with 1-based logical page numbers and the page text
exactly as extracted (for real documents: normalized extraction, see
"Logical pagination and text normalization limits" above). Empty pages
are kept, never dropped:

```json
[
  {"page_number": 1, "text": "Introduction\nSome body text.\n"},
  {"page_number": 2, "text": ""}
]
```

### `gold.json` — gold annotation

Offsets are zero-based Unicode code points into the page text, half-open
intervals `[start_offset, end_offset)` — the same contract as
`SourceSpan` in the structuring layer:

```json
{
  "schema_version": 1,
  "doc_id": "real-001",
  "split": "real",
  "pages_sha256": "<sha256 of the canonical JSON rendering of pages.json>",
  "headings": [
    {
      "page_number": 1,
      "start_offset": 0,
      "end_offset": 12,
      "line_index": 0,
      "label": "introduction",
      "level": 1,
      "annotator": "vladp",
      "adjudicated": false
    }
  ],
  "ambiguous_lines": [
    {"page_number": 1, "line_index": 3, "note": "numbered list item vs heading"}
  ],
  "annotation_rules_version": 1
}
```

Schema constraints (`GoldDocument`, `GoldHeading`, `AmbiguousLine`):

- `extra="forbid"`: unknown fields are rejected everywhere.
- `schema_version` must equal `GOLD_SCHEMA_VERSION` (1); `split` is
  `real` or `synthetic`.
- `pages_sha256` is exactly 64 lowercase hex characters and must equal the
  canonical digest of the document's pages (the canonical form of
  `researchos.documents.structuring.serialization.compute_input_sha256`),
  so the annotation can never drift from its input.
- `label` reuses the existing `SectionLabel` enum (14 values, including
  `unclassified`) — no benchmark-specific label set.
- `page_number >= 1`, offsets `>= 0`, `start_offset < end_offset`,
  `level >= 1`, `line_index >= 0`.
- `headings` and `ambiguous_lines` may be empty (documents without
  headings are valid stress cases).

Corpus validation (`validate_gold_document(gold, pages)`) additionally
checks, against the actual `pages.json`:

- the page list is non-empty and page numbers are unique;
- every heading and ambiguous line references an existing page;
- heading offsets lie inside the page text;
- `line_index` is within the page's line count (`count("\n") + 1`; the
  empty line after a trailing `\n` counts as a valid line);
- a heading span lies within its anchor line interval (headings are
  single-line by contract).

`line_index` is a human-readable debugging anchor only; it is never a
matching criterion. The evaluator excludes headings whose span intersects
an ambiguous line interval of the same page from all matching (half-open
intersection rule `a_start < b_end and b_start < a_end`);
`heading_intersects_ambiguous_lines` implements exactly this rule.

### `manifest.json` — provenance and licensing

An array of `ManifestEntry` objects with unique `doc_id` values. Real
documents require full attribution; synthetic documents are license-clean
by construction:

```json
[
  {
    "doc_id": "real-001",
    "split": "real",
    "title": "...",
    "authors": ["..."],
    "source_url": "https://arxiv.org/abs/2001.00001",
    "license": "CC-BY-4.0",
    "license_url": "https://creativecommons.org/licenses/by/4.0/",
    "license_verified": true,
    "license_verified_by": "vladp",
    "license_verified_at": "2026-12-14",
    "retrieval_date": "2026-12-14",
    "pages_sha256": "..."
  }
]
```

## Licensing policy

- Allowlist (SPDX): `CC0-1.0`, `CC-BY-4.0`, `MIT`, `Unlicense`,
  `LicenseRef-PublicDomain`. Any other license forbids storing the source
  text; such sources only get a synthetic analogue in set B.
- `LicenseRef-PublicDomain` requires `license_evidence_url` pointing at an
  explicit public-domain or CC0 statement. The validator checks presence and
  URL syntax only; whether the URL actually contains the statement is a
  manual annotator step before committing the document.
- Manual license verification: `license_verified` must be the literal
  `true` (typed as `Literal[True]`, so `false` and a missing field are
  rejected) for every entry; real documents additionally require the manual
  verification records `license_verified_by` and `license_verified_at`.
- Real documents additionally require `source_url`, a non-empty `authors`
  list, `license_url` and `retrieval_date`.
- Synthetic documents must use `license: "project-internal"` and must carry
  `source_url: null` and `authors: null`; they are license-clean by
  construction, so no further requirements are imposed on them.
- The validator never fetches URLs and never interprets external content:
  corpus texts and license pages are untrusted input (AGENTS.md).

### Current verification status

Per specification section 9, license verification is a **manual** procedure
steps 1–2 (open the license/rights page at `source_url`, confirm the SPDX
identifier against the allowlist, record the result). This has **not been
done yet** for any real document:

- `real-001` … `real-008`: only an automated license check is recorded.
  Their `license_verified_by` values explicitly disclose this
  (`"cline-agent (automated license check; human review pending)"`) and
  must not be read as a completed manual verification. The fields stay as
  they are — a missing manual confirmation is not replaced or backfilled
  with a fabricated record. Once a human performs steps 1–2 for a
  document, the record must be updated to the actual verifier.
- `synth-001` … `synth-004`: license-clean by construction
  (`project-internal`), no external source to verify.

## Report artifact schema

`BenchmarkReport` types one run artifact: `(structurer_name,
structurer_version, git_sha)` over one corpus (`corpus_sha256`) and one
`annotation_rules_version`, with per-document `DocumentReport` entries and
independent `real` / `synthetic` `SplitReport` aggregates (never mixed).

All quality metrics are nullable with one semantics — `null` means "not
applicable" (empty sample), never "zero quality"; `0.0` stays a real value.
The null rules are enforced on the counters themselves:

- `precision` is `null` exactly when `tp + fp == 0`;
- `recall` is `null` exactly when `tp + fn == 0`;
- `f1` is `null` exactly when `tp + fp + fn == 0` (so "only FN" or "only
  FP" cases keep `f1 = 0.0`);
- `matched_count == 0` forces `classification_accuracy` and `macro_f1` to
  `null` and an empty class set; an empty class set `L` (matched pairs exist
  but all carry `unclassified`) forces `macro_f1` to `null`;
  `matched_count > 0` requires a defined
  `classification_accuracy`;
- `unclassified_accuracy` is `null` when no matched pair has a gold
  `unclassified` label (not inferable by the schema).

Strict invariants are typed but not judged by the schema: `coverage` in
`[0, 1]`, `overlap_chars >= 0`, boolean `provenance_valid` and
`deterministic` at the report level.

## Validation example

```python
from researchos.documents.structuring import SourcePageDTO
from researchos.documents.structuring.serialization import compute_input_sha256
from benchmarks.segmentation.evaluator import (
    GoldDocument,
    validate_gold_document,
)

pages = [SourcePageDTO(page_number=1, text="Introduction\nBody text.\n")]
gold = GoldDocument.model_validate(
    {
        "schema_version": 1,
        "doc_id": "synth-001",
        "split": "synthetic",
        "pages_sha256": compute_input_sha256(pages),
        "headings": [
            {
                "page_number": 1,
                "start_offset": 0,
                "end_offset": 12,
                "line_index": 0,
                "label": "introduction",
                "level": 1,
                "annotator": "vladp",
            }
        ],
        "ambiguous_lines": [],
        "annotation_rules_version": 1,
    }
)
validate_gold_document(gold, pages)  # raises ValueError on any violation
```

Run the schema tests with:

```powershell
uv run pytest tests/test_documents/test_benchmark_gold_schema.py
```