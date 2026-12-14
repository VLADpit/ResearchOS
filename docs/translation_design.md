# ResearchOS EN→RU Translation Engine — Design Contract

> **Status:** Design only. No code, migration, model or dependency exists for
> this milestone yet. This document is the reviewable contract that the
> implementation must satisfy; it refines `docs/architecture.md` §7,
> `docs/database_design.md` §8, `docs/api_design.md` §11–12,
> `docs/data_flow.md` §10 and `docs/development_roadmap.md` §5 without
> changing their fixed decisions.
>
> **Hard constraints carried over from the milestone brief:**
> - Module boundary: `src/researchos/documents/translation/`; no SDK of any
>   LLM vendor is hardcoded outside this module.
> - Input is one concrete `StructuredExtraction` artifact; existing
>   `ExtractionResult` and `StructuredExtraction` models and rows are never
>   modified.
> - Original text and every previous translation are immutable and versioned;
>   re-runs insert new rows.
> - A run is **never** "completed" if any source segment is unaccounted for.
> - Separate PostgreSQL-backed worker (same claim/lease/retry pattern as
>   `documents.processing.worker`); no message broker, no LangGraph, no
>   Qdrant, no microservices.
> - Language pair EN→RU only in this milestone.

---

## 1. Purpose

Translate one `StructuredExtraction` artifact from English to Russian while
preserving: document structure (sections, paragraphs, order); formulas,
numbers, citation markers and references; provenance offsets (`SourceSpan`
semantics: code-point indices into the original page text, half-open
intervals); glossary terminology consistency.

The translation is a new append-only artifact family
(`translation_runs` + `translated_segments`) owned by the future
`documents/translation/` subpackage.

## 2. Module layout (planned files)

```
src/researchos/documents/translation/
├── __init__.py
├── base.py        # TranslationProvider protocol
├── dto.py         # TranslationRequestDTO, TranslationSegmentDTO, ...
├── exceptions.py
├── glossary.py    # Glossary models + normalization (pure, no I/O)
├── validation.py  # Completeness/integrity/numeric checks (pure functions)
├── models.py      # TranslationRun, TranslatedSegment ORM models
├── repository.py  # TranslationRunRepository, TranslatedSegmentRepository
├── service.py     # TranslationService (phased workflow)
├── worker.py      # TranslationWorker (PostgreSQL-backed polling worker)
├── providers/
│   ├── __init__.py
│   └── openai_compat.py   # First concrete provider (OpenAI-compatible HTTP)
├── schemas.py     # Pydantic API request/response models
└── router.py      # /api/v1 translation routes
```

Dependency direction (acyclic): `translation` depends on `core` and on the
public contracts of `documents` (`models.StructuredExtraction`,
`structuring.serialization.structured_document_from_json`). The
`documents.structuring` package is consumed read-only through its
serialization function — no internal heuristics imports.
## 3. DTO contracts (`dto.py`)

All DTOs are frozen dataclasses with `slots=True`, JSON-friendly, depending
only on the standard library (same convention as
`documents/structuring/dto.py`).

### 3.1 `TranslationRequestDTO`

Input to one translation run, fully derived from the source artifact:

| Field | Type | Meaning |
|---|---|---|
| `source_extraction_id` | `int` | PK of the source `StructuredExtraction` |
| `source_language` | `str` | `"en"` (fixed for this milestone) |
| `target_language` | `str` | `"ru"` (fixed for this milestone) |
| `sections` | `tuple[TranslationSectionDTO, ...]` | Ordered sections of the reconstructed document |
| `glossary` | `tuple[GlossaryEntryDTO, ...]` | Normalized glossary snapshot (may be empty) |
| `input_sha256` | `str` | Canonical hash of the run input (§8.2) |

### 3.2 `TranslationSectionDTO`

| Field | Type | Meaning |
|---|---|---|
| `section_id` | `str` | Stable deterministic section id from the artifact |
| `heading` | `str \| None` | Original heading text (verbatim) |
| `heading_span` | `SourceSpan \| None` | Provenance of the heading |
| `label` | `str` | `SectionLabel` value (`abstract`, `methods`, ...) |
| `paragraphs` | `tuple[TranslationParagraphDTO, ...]` | Ordered paragraphs |

### 3.3 `TranslationParagraphDTO`

| Field | Type | Meaning |
|---|---|---|
| `paragraph_id` | `str` | Stable segment key (§4.2) |
| `kind` | `Literal["heading", "paragraph"]` | What is translated |
| `index` | `int` | 0-based position within its section (paragraph index; `-1` for the heading kind) |
| `text` | `str` | Verbatim source text |
| `spans` | `tuple[SourceSpan, ...]` | Provenance spans copied verbatim from the artifact |
| `context` | `ParagraphContextDTO \| None` | Neighboring context (§3.4) |

### 3.4 `ParagraphContextDTO`

| Field | Type | Meaning |
|---|---|---|
| `section_heading` | `str \| None` | Heading of the owning section |
| `section_label` | `str` | Normalized label |
| `previous_paragraph_text` | `str \| None` | Previous paragraph in the same section; for the first paragraph the preceding section's last paragraph |
| `next_paragraph_text` | `str \| None` | Next paragraph in the same section |
| `prev_translated_text` | `str \| None` | Already-translated neighbor of this run (rolling context, §4.1) |

Context is **read-only for the provider**: it disambiguates pronouns and
terminology; it never replaces the segment being translated and is never
persisted as part of the segment's identity.

### 3.5 `TranslationSegmentDTO` (provider output, one per segment)

| Field | Type | Meaning |
|---|---|---|
| `paragraph_id` | `str` | Echoed key of the requested segment |
| `translated_text` | `str` | Russian translation |
| `preservation` | `PreservationFlagsDTO` | Invariants the provider claims to preserve (numbers, formulas, citations, unicode) — flags are *claims*, re-verified independently (§10) |

### 3.6 `TranslationResultDTO` (provider output for the whole request)

| Field | Type | Meaning |
|---|---|---|
| `provider_name` | `str` | Provider identifier (e.g. `"openai-compat"`) |
| `provider_version` | `str` | Provider implementation version |
| `model_name` | `str` | Model actually used |
| `segments` | `tuple[TranslationSegmentDTO, ...]` | One entry per requested segment, same order |
| `warnings` | `tuple[TranslationWarningDTO, ...]` | Structured non-fatal warnings |

### 3.7 `TranslationWarningDTO`

| Field | Type | Meaning |
|---|---|---|
| `code` | `str` | Stable machine-readable code (contract — existing values must never be renamed) |
| `message` | `str` | Safe human-readable message |
| `paragraph_id` | `str \| None` | Segment-scoped when applicable |

Initial warning codes: `numeric_invariant_warning`,
`citation_marker_warning`, `formula_warning`,
`glossary_term_substitution` (informational), `mixed_language_residual`.
## 4. Granularity: what exactly gets translated

### 4.1 Unit of translation

The translation unit is the **paragraph**, with headings translated as
separate segments of `kind="heading"`. Whole documents are never sent to the
provider in one call, and paragraphs are never merged: each source paragraph
maps to exactly one segment row and exactly one provider output entry.

Per-segment calls carry: the segment's verbatim `text`; section context
(`heading` + normalized `label`); up to two neighboring paragraph texts
(`previous_paragraph_text`, `next_paragraph_text`); the glossary; and the
rolling translation of the immediately preceding segment
(`prev_translated_text`) — a bounded sliding window, never the full translated
document. This gives cross-paragraph consistency without unbounded context
growth.

Rationale for paragraph granularity: it matches the provenance model (each
paragraph already carries its own `SourceSpan` set), keeps each provider call
small and retryable, and makes completeness verification a simple
segment-by-segment check.

### 4.2 Stable segment identity (`paragraph_id`)

`paragraph_id = sha256(source_extraction_id | section_id | kind | index |
text)[:16]` — hex, lowercase, 16 chars. Deterministic for a given artifact:
re-running translation of the same artifact reproduces the same keys.
Ordering of the finished run is fully reconstructible from
`(section_position, paragraph_index)` stored per segment; the hash itself is
an identity, not an ordering.

### 4.3 Order preservation

`translated_segments` rows carry `section_position` (0-based index of the
section in the artifact) and `paragraph_index` (0-based index within the
section; a heading is its own segment with `kind='heading'` and
`paragraph_index=-1`). A unique constraint on
`(run_id, section_position, kind, paragraph_index)` guarantees the ordering
is total, gapless and conflict-protected.

### 4.4 Provenance contract

Provenance is **carried, not recomputed**: each segment row stores the
original `SourceSpan` list of its paragraph verbatim (page number, offsets,
`raw_text`). Offsets refer to the original page text from the source
`ExtractionResult` exactly as in structuring; translation never rewrites
them. The source-text snapshot column (§8.3) stores the paragraph `text` as
extracted, so the round trip `artifact → segment → displayed pair` is lossless.

## 5. Preservation rules: formulas, numbers, citations, tables, Unicode

### 5.1 Extractor (pure, in `validation.py`)

Before the provider is called, and again on its output, a deterministic
extractor pulls invariant tokens from the text:

- **Numbers**: regex over digits with decimal separators, thousand
  separators, ranges (`10–20`), scientific notation (`1.5 × 10^3`), units
  attached (`5 nm`, `3.2 mL`). Comparison normalizes formatting
  (`1,000` ≡ `1000`; Russian decimal comma accepted) but never the value.
- **Citation markers**: bracketed markers (`[12]`, `[3, 4]`, `[12–15]`) and
  parenthetical author-year patterns (`(Smith et al., 2021)`). The
  **multiset** of bracketed markers must be preserved exactly (count and
  identity); author-year strings are preserved verbatim when the provider
  keeps them.
- **Formula-like tokens**: `$...$`, `\( ... \)`, backtick-wrapped spans,
  single-symbol variable lines and lines that are >80% non-letter characters
  (typical extracted display formulas). These are treated as protected
  substrings: the validator requires their exact presence in the output.
- **Table rows**: lines with ≥3 tab- or multi-space-separated cells; cell
  order and count are checked, cell text is translated except numeric cells.

### 5.2 Enforcement policy

- Numbers and citation markers: **hard invariant**. A segment whose output
  loses or invents a numeric token or citation marker is a validation failure
  → segment retry (bounded), then run failure (never silent completion).
- Formula tokens: **hard invariant** — exact substring presence.
- Table structure: **hard invariant** on row/column count.
- Formatting changes that keep the value (e.g. `1 000` → `1000`) are allowed
  and produce an informational `numeric_invariant_warning` at run level.
- Unicode: all texts are stored and compared as-is (NFC is never applied —
  the codebase does no normalization anywhere); a `mixed_language_residual`
  warning is emitted when the output contains a run of ≥8 consecutive ASCII
  alphabetic words (possible untranslated fragment), as a **warning only** —
  proper nouns and acronyms legitimately stay in Latin script.

### 5.3 What must NOT happen

- No re-tokenization of source text for storage; the source snapshot is
  byte-identical to `paragraph.text`.
- No silent dropping of references or footnotes: they are ordinary text and
  go through the same completeness check as everything else.

## 6. Glossary (`glossary.py`)

### 6.1 Structure

```
GlossaryEntryDTO:
  source_term: str          # English term, verbatim (case-sensitive by default)
  target_term: str          # Required Russian rendering
  description: str | None   # Optional guidance for the provider (e.g. "keep untranslated")
  case_sensitive: bool      # default True
```

A glossary is a **request-level immutable snapshot**: the API caller submits
it with the translation request (default: empty), and the normalizing step
sorts entries by `source_term`, collapses identical duplicates and rejects
conflicting duplicates for the same `source_term` as a 422 validation error,
then freezes it into `TranslationRequestDTO.glossary`. The exact snapshot is
persisted with the run (`glossary` JSONB column + `glossary_sha256`), so any
historical run is reproducible.

### 6.2 Precedence and consistency

1. **User glossary terms have top priority**: the provider prompt instructs
   exact substitution; the post-check verifies each glossary term occurrence
   was rendered as specified. A legitimately inflected Russian rendering is
   flagged as a `glossary_term_substitution` warning, not a failure — full
   morphological matching in RU is out of scope for v1.
2. Terms not in the glossary are free for the provider.
3. Run-level consistency: if the same `source_term` received two different
   target renderings within one run, a run-level
   `glossary_term_substitution` warning is recorded. Consistency violations
   are warnings, **not** hard failures (avoiding spurious run failures on
   legitimate morphological variants).

## 7. Provider abstraction (`base.py` + `providers/`)

### 7.1 Protocol

```
class TranslationProvider(Protocol):
    name: ClassVar[str]           # stable provider identifier
    version: ClassVar[str]

    async def translate_segment(
        self, request: TranslationSegmentRequest
    ) -> TranslationSegmentDTO: ...
```

Design points:

- **Async, one segment per call.** Translation is I/O-bound for remote
  providers; batching into one document-level call would break retry and
  lease semantics. `translate_segment` is `async` (unlike `DocumentStructurer`,
  which is sync CPU-bound work).
- `TranslationSegmentRequest` bundles the segment text, section context,
  neighbors and glossary — the provider never sees the database, the ORM or
  other segments.
- Providers **never** access the database and raise only
  `TranslationProviderError` subclasses:
  - `ProviderConfigurationError` — missing key/endpoint (non-retryable);
  - `ProviderTransientError` — HTTP 429/5xx, timeouts (retryable);
  - `ProviderResponseError` — malformed/unparseable response (bounded retry);
  - `ProviderRateLimitedError` — respects `Retry-After`, bounded delay.
- The first implementation (`providers/openai_compat.py`) talks to any
  OpenAI-compatible `/chat/completions` endpoint over `httpx` **without a
  vendor SDK**: model, base URL and key are settings, so a different
  provider/model is a configuration change, not a code change. If the team
  later prefers an SDK, it stays confined to `translation/providers/`.

### 7.2 Model choice (to be approved — decision #1 in §15)

No specific model is fixed by this document. Selection criteria and
candidates:

| Criterion | Remote API (GPT-4o-mini class) | Local 8B-class model (e.g. Ollama) |
|---|---|---|
| RU scientific quality | High | Moderate; varies strongly by model |
| Hardware fit (16 GB RAM, no GPU) | No local requirements | CPU-only inference, slow |
| Speed per segment | ~1–3 s | ~10–60 s on CPU |
| Cost | Per-token API cost | Electricity only |
| Privacy | Text leaves the machine | Fully local |

**Recommendation (pending approval):** start with a remote
OpenAI-compatible API provider; a local path can be added later through the
same protocol without domain changes.

## 8. Persistence: `translation_runs` + `translated_segments`

Ownership: the `documents.translation` subpackage owns both tables (same rule
as `documents.structuring` owning `structured_extractions`). New migration
`0006_create_translation_tables.py`, revision `0006_translation` (≤32 chars,
following the `0005_structured` convention).

### 8.1 `translation_runs`

One row = one translation run over one concrete `StructuredExtraction`.
Columns mirror the `documents` lifecycle where a worker owns the run:

| Column | Type | Notes |
|---|---|---|
| `id` | Integer PK | |
| `source_extraction_id` | Integer FK → `structured_extractions.id`, RESTRICT, indexed | Always one concrete artifact, never a document id |
| `provider_name` / `provider_version` | String(64) | Recorded at run creation from the injected provider |
| `model_name` | String(128) | Configured model |
| `source_language` / `target_language` | String(8) | `en` / `ru` |
| `input_sha256` | String(64), CHECK `^[0-9a-f]{64}$` | Canonical hash (§8.2) |
| `glossary_sha256` | String(64), nullable | Hash of the normalized glossary snapshot |
| `glossary` | JSONB default `[]` | Frozen snapshot for reproducibility |
| `status` | String(32), CHECK IN `pending/processing/completed/failed` | Same lifecycle as `documents.status` |
| `attempts` | Integer, CHECK ≥ 0, default 0 | Incremented once per successful worker claim |
| `segment_count` | Integer, CHECK ≥ 0 | Total source segments (headings + paragraphs), set at enqueue |
| `translated_count` | Integer, CHECK ≥ 0, default 0 | Progress counter exposed via API |
| `error_code` / `error_message` | String(64) / Text, nullable | Stable codes only (§11.2) |
| `processing_token` | String(64), nullable | Worker ownership token, NULL = unowned |
| `lease_expires_at` | timestamptz, nullable | Lease deadline |
| `created_at` / `updated_at` | timestamptz | |

The run row is **mutable** (status/attempts/progress/token) exactly like
`documents`; only the *segments* (the artifacts) are immutable.

### 8.2 Idempotency and re-run semantics

`input_sha256` canonical form (part of the contract, mirroring
`compute_input_sha256`): JSON of `{source_extraction_id, sections (section
ids + verbatim texts + spans), glossary}`, `ensure_ascii=False`, sorted
keys, compact separators, UTF-8, SHA-256 hex.

- **Enqueue-time dedupe:** `POST translate` for an artifact that already has
  a non-terminal (`pending`/`processing`) run with the same
  `(provider_name, provider_version, model_name, input_sha256,
  glossary_sha256)` returns the existing run instead of creating a
  duplicate. Enforced at the application level; a **partial unique index**
  `uq_translation_runs_active_dedupe ON translation_runs
  (source_extraction_id, provider_name, provider_version, input_sha256)
  WHERE status IN ('pending','processing')` makes it race-safe.
- **Historical re-runs are new rows:** after a run is terminal, re-running
  the same request inserts a new run (LLM outputs are nondeterministic and
  old translations are immutable). This matches the "previous translations
  are immutable and versioned" decision.

### 8.3 `translated_segments`

Immutable rows; written during a run and never updated afterwards.

| Column | Type | Notes |
|---|---|---|
| `id` | Integer PK | |
| `run_id` | Integer FK → `translation_runs.id`, RESTRICT, indexed | |
| `paragraph_id` | String(16) | Stable identity (§4.2) |
| `section_position` | Integer, CHECK ≥ 0 | Section order in the artifact |
| `kind` | String(16), CHECK IN `heading/paragraph` | |
| `paragraph_index` | Integer, CHECK ≥ -1 | `-1` for headings |
| `source_text` | Text | Verbatim snapshot of the source paragraph/heading |
| `source_spans` | JSONB | Verbatim `SourceSpan` list of the paragraph |
| `section_id` | String(64) | From the artifact |
| `translated_text` | Text | |
| `preservation_flags` | JSONB | Provider claims (§3.5) |
| `warnings` | JSONB default `[]` | Segment-level warnings |
| `created_at` | timestamptz | Append-only; no `updated_at` |

Constraints: `uq_translated_segments_position` on
`(run_id, section_position, kind, paragraph_index)`;
`uq_translated_segments_paragraph_id` on `(run_id, paragraph_id)`.

### 8.4 Partial failure and retry

- Segments are persisted **incrementally** (one short transaction per
  completed+validated segment: INSERT segment + UPDATE run
  `translated_count`, both guarded by the token) so a crashed attempt loses
  at most the in-flight segment.
- A **retry attempt resumes**: on re-claim, the worker skips segments whose
  `paragraph_id` already exists for the run (they are immutable and
  validated) and translates only the missing ones. Partial progress stays
  durable and provider cost is proportional to missing work.
- The run reaches `completed` **only** when every source segment has a
## 9. Service workflow (`service.py`)

`TranslationService` mirrors `StructuringService`'s phased design:

- **Phase A (short read tx):** load the `StructuredExtraction` by id, verify
  its owning document exists (scope check identical to
  `StructuringService._load_source_pages`), deserialize via
  `structured_document_from_json` (strict validation — a malformed artifact
  is a controlled `InvalidStructuredPayloadError`), build
  `TranslationRequestDTO`, compute `input_sha256`, enqueue or reuse the run
  row (`pending`), and return.
- **Phase B (no tx, per segment):** the worker calls
  `TranslationService.translate_pending_segments(run_id, token)`, which
  iterates missing segments: build `TranslationSegmentRequest` → provider →
  validate output (§10) → bounded per-segment retries for transient
  validation/provider errors → persist segment + progress in one short
  token-guarded transaction.
- **Phase C (short tx):** completeness check over all source segments; on
  success mark the run `completed` (token-guarded, clears token and lease);
  on failure record `failed` with a stable error code.

Transaction rules are inherited from existing conventions: the service never
commits partial state; repositories never commit; no transaction is open
while a provider HTTP call is in flight.

## 10. Validation (`validation.py`) — completeness & integrity gates

Pure functions, fully unit-testable without a database or provider:

1. **Completeness:** the set of persisted `paragraph_id`s for the run equals
   the set derived from the artifact (same count, no extras, no unknown
   ids); `translated_count == segment_count` at completion.
2. **Source fidelity:** each stored `source_text` equals the artifact
   paragraph text byte-for-byte; `source_spans` equal the artifact spans.
3. **Numeric invariant:** normalized number multiset of `source_text` is a
   sub-multiset of `translated_text` (no invented or lost numbers;
   formatting-insensitive comparison).
4. **Citation invariant:** bracketed citation-marker multiset preserved
   exactly.
5. **Formula invariant:** every protected formula token appears verbatim.
6. **Table structure:** row/column counts preserved per table line.
7. **Glossary check:** run-level consistency scan (§6.2), warnings only.

Checks 1–6 failing → the segment is rejected and retried; after the bounded
retry budget the run fails with the corresponding stable error code. A run
is never `completed` while any check fails — the hard guarantee from the
milestone brief.

## 11. Worker (`worker.py`) and error codes

### 11.1 `TranslationWorker`

A direct structural clone of `DocumentProcessingWorker` over the new tables:

- polls `translation_runs` for `pending` rows, oldest first;
- atomic `claim_pending` (conditional UPDATE: `status='pending'` +
  `processing_token IS NULL` → `processing`, token, lease, `attempts+1`);
- lease renewal loop guarded by `id + status + token`; renewal failure
  cancels the attempt;
- crash recovery of expired leases (below budget → back to `pending`,
  at/above budget → `failed` with terminal code);
- bounded retries: `RETRYABLE_TRANSLATION_ERROR_CODES` =
  `{provider_transient, provider_response_malformed, translation_incomplete,
  translation_interrupted}`; non-retryable: `provider_configuration`,
  `invalid_source_artifact`, `validation_permanent`;
- graceful shutdown with token-guarded claim release, exactly like the
  processing worker;
- configuration: `TRANSLATION_WORKER_ENABLED=false` by default (same
  default-off posture as `WORKER_ENABLED`), plus poll/concurrency/lease/
  attempts settings mirroring the existing worker keys.

### 11.2 Error code contract (persisted in `error_code`, exposed via API)

| Code | Retryable | Meaning |
|---|---|---|
| `provider_configuration` | no | Missing/invalid provider settings |
| `provider_transient` | yes | HTTP 429/5xx, timeout |
| `provider_response_malformed` | yes (bounded) | Unparseable provider output |
| `validation_permanent` | no | Invariants still violated after per-segment retries |
| `translation_incomplete` | yes | Segment gap after all segments processed |
| `invalid_source_artifact` | no | Stored artifact cannot be deserialized |
| `translation_interrupted` | terminal-on-recovery | Lease expired / shutdown |
  segment row (completeness check §10). Any gap after all segments were
## 12. API (planned routes; contract to be approved before implementation)

All routes live under the documents router, versioned `/api/v1`, with the
standard pagination envelope `{items, total, page, per_page}` for lists.

| Method & path | Purpose |
|---|---|
| `POST /api/v1/documents/{document_id}/structured-extractions/{extraction_id}/translate` | Enqueue a translation run for one artifact (optional JSON body: `glossary`, `model`). 202 with the run summary; 200 `reused` when an active identical run exists |
| `GET /api/v1/documents/{document_id}/structured-extractions/{extraction_id}/translations` | Paginated run history for the artifact (newest first; compact summaries) |
| `GET /api/v1/documents/{document_id}/translations/{run_id}` | Run status: status, attempts, progress (`translated_count`/`segment_count`), error_code, provider/model, timestamps |
| `GET /api/v1/documents/{document_id}/translations/{run_id}/segments?page=&per_page=` | Translated segments with source snapshot and spans, ordered by `(section_position, kind, paragraph_index)` |

Rules inherited from the existing API contract:

- Route handlers are thin; validation via Pydantic; scope enforced by the
  service (`run_id` must belong to `document_id`, artifact to document).
- Never exposed: `processing_token`, `lease_expires_at`, raw provider
  responses, stack traces. `error_code` only — like `DocumentResponse`.
- `POST translate` requires the artifact to exist and belong to
  `document_id`; it does not depend on `Document.status`.

## 13. Test plan

### 13.1 Unit tests (no DB, no network)

- **DTO/serialization:** round-trip of request/result DTOs; strict rejection
  of malformed payloads (mirroring the structuring serialization tests).
- **Paragraph identity & ordering:** deterministic `paragraph_id`; gapless
  ordering; heading segments; preamble and empty-section edge cases.
- **Validation module:** numeric formatting equivalence (`1 000` vs `1000`),
  citation-marker multiset, formula substring, table structure, invented
  number detection, untranslated-fragment warning.
- **Glossary:** normalization, duplicate rejection, case sensitivity,
  consistency-scan warnings.
- **Fake provider** (in-memory, implements `TranslationProvider`): success,
  transient failure → retry, malformed response, rate-limit `Retry-After`
  handling. HTTP-level provider tests use `httpx` mocks (no live calls, per
  project rules).

### 13.2 PostgreSQL integration tests (existing DB test fixtures)

- Migration `0006` applies cleanly; `alembic upgrade head` + `current`.
- Enqueue dedupe: concurrent identical `POST`s create one run (partial
  unique index); a historical re-run creates a second run.
- Claim concurrency: two workers claim the same run — exactly one wins
  (same pattern as the `claim_pending` tests for documents).
- Lease expiry recovery: below-budget → `pending`, at-budget → `failed` with
  terminal code; an abandoned worker cannot persist (token guard).
- Segment uniqueness constraints; RESTRICT FKs (deleting a referenced source
  artifact is blocked).

### 13.3 Failure-path tests

- **Partial completion:** fake provider fails at segment *k* → run `failed`
  with `validation_permanent`/`provider_transient`; segments 0..k−1 exist;
  a retry attempt resumes from segment *k* and completes without
  re-translating earlier segments.
- **Provider outage:** all-transient failures → `failed` after the budget;
  no segment rows for missing segments; originals untouched.
- **Completeness gate:** hand-crafted state with a missing segment row →
  completion is rejected (`translation_incomplete`).
- **Immutability:** after completion there is no update path for segment
  rows; re-running the request inserts a new run with identical
  `paragraph_id`s but independent translations.
- **Source fidelity:** `source_text`/`source_spans` byte-equal the artifact
  after a full run.

## 14. Implementation sequence (each step gated on quality checks)

1. Contract approval of this document (DTOs, tables, API, error codes,
   provider choice).
2. `models.py` + migration `0006_create_translation_tables.py`; verify with
   `uv run alembic upgrade head`.
3. `dto.py`, `glossary.py`, `validation.py`, `exceptions.py` + unit tests.
4. `repository.py` (claim/renew/recover/reschedule/release — mirrors
   `DocumentRepository`) + PostgreSQL integration tests.
5. `base.py` + `providers/openai_compat.py` + fake provider + tests.
6. `service.py` (phases A–C, resume logic) + tests.
7. `worker.py` + config settings (`TRANSLATION_WORKER_*`, default off) +
   tests.
8. `schemas.py` + `router.py` + API tests; README and
   `docs/database_design.md` §8 / `docs/api_design.md` §11 updates from
   "planned" to actual state.

## 15. Architectural decisions requiring explicit approval

| # | Decision | Proposal in this document | Why it needs approval |
|---|---|---|---|
| 1 | **First provider / model** | Remote OpenAI-compatible HTTP provider (`httpx`, no SDK); model configurable; local-model option deferred (§7.2 comparison) | Vendor/model choice is a business decision; hardware has no GPU |
| 2 | **Segment-level provider calls** | One provider call per paragraph (+ headings), rolling neighbor context | Affects cost, latency and prompt design; the alternative is whole-section batching |
| 3 | **Mutable run row + immutable segments** | `translation_runs` carries worker lifecycle fields; `translated_segments` are append-only | Extends the append-only precedent with a mutable job table |
| 4 | **Resume-on-retry** | Retried attempts skip already-persisted segments of the same run (§8.4) | Alternative: fail the whole run and start over (simpler, but wastes provider budget) |
| 5 | **Enqueue dedupe via partial unique index** | Only one active (pending/processing) run per `(artifact, provider, model, input hash)`; 200 `reused` vs 202 | Contract-level behavior of `POST translate` |
| 6 | **Validation strictness** | Numbers/citations/formulas/tables are hard failures; glossary consistency and residual-English are warnings-only (§5.2, §6.2) | False-positive risk on extracted PDF text; thresholds may need tuning |
| 7 | **API route shape** | 4 endpoints nested under documents (§12) | `api_design.md` §11 requires approval of the final contract before implementation |
| 8 | **Glossary input** | Submitted inline per request, snapshotted on the run; no glossary management table/CRUD in this milestone | Alternative is a persisted glossary entity (bigger scope) |
| 9 | **Worker config prefix** | `TRANSLATION_WORKER_*` settings, default disabled | Config surface addition |

## 16. Consistency check against existing documents

- `architecture.md` §7: module boundary `documents/translation/`,
  `TranslationProvider` abstraction, append/versioned translations, separate
  worker, no broker — all preserved. §2's planned file list gains
  `models.py`, `schemas.py`, `validation.py`, `glossary.py`, `providers/`.
- `database_design.md` §8: table names `translation_runs` +
  `translated_segments` kept; its "attempt/lease fields mirroring the
  processing worker pattern", completeness/integrity results and provenance
  offsets are concretized here (§8).
- `api_design.md` §11–12: the planned route path is kept verbatim; the
  run-status and segment retrieval endpoints are specified concretely (§12)
  and remain "to be approved".
- `data_flow.md` §10: the planned flow (router → service → provider →
  worker → tables with completeness/integrity checks) matches §9/§11.
- `development_roadmap.md` §5: the 6-step sequence (contract → persistence →
  service → provider → worker → API) is refined into §14 without adding or
  removing steps; the Definition of done (completeness/integrity pass,
  immutability, fake provider in tests) is covered by §13.
- `AGENTS.md`: no out-of-scope technology introduced; LLM usage stays
  confined to `documents/translation/`; the first provider needs no new
  dependency (`httpx` is already used by the OpenAlex provider).

## 17. Explicit non-goals

- No batch/parallel provider calls inside one segment (bounded sequential
  retries only).
- No translation memory, embeddings or semantic search over translations.
- No RU→EN or other language pairs in this milestone.
- No glossary CRUD API or persisted glossary entities.
- No UI, no streaming responses, no websockets.