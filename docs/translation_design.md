# ResearchOS EN→RU Translation Engine — Design Contract

> **Status:** Implemented. The contract below was reviewed and then built in
> `src/researchos/documents/translation/` (persistence, service, worker, REST
> API, OpenAI-compatible provider, local `llama-server` provider, persisted
> active-provider selection with encrypted provider settings, DPAPI-protected
> master-key store). The sections are preserved unchanged as the historical
> contract the implementation must and does satisfy; the current state is
> documented in `README.md` and `docs/development_roadmap.md` §5. This
> document refines `docs/architecture.md` §7,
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

> **Implementation note:** the shipped module lives at the same boundary but
> grew beyond this planned list: the provider file is `providers/openai_compatible.py`,
> and additional modules were added — `active_provider.py`, `crypto.py`
> (Fernet/DPAPI master-key store), `settings_repository.py`, `settings_service.py`,
> `settings_router.py`, `settings_schemas.py`, `providers/local_llama.py`. The
> planned tree is kept below as the historical contract.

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
| `previous_paragraph_text` | `str \| None` | Text of the segment **immediately preceding this segment in the total order** (§4.3), regardless of its kind — heading segments included; `None` only for the very first segment of the document |
| `next_paragraph_text` | `str \| None` | Text of the segment immediately following in the total order, cross-section boundary included; `None` for the last segment |
| `prev_translated_text` | `str \| None` | Translated text of the preceding segment of this run, **read from PostgreSQL immediately before every provider call** (§4.1); `None` for the first segment |

Context is **read-only for the provider**: it disambiguates pronouns and
terminology; it never replaces the segment being translated and is never
persisted as part of the segment's identity.

### 3.5 `TranslationSegmentDTO` (provider output, one per segment)

This is the **only** DTO a provider call returns: `translate_segment()`
(§7.1) produces exactly one of these per request. It never bundles a
document-level aggregate.

| Field | Type | Meaning |
|---|---|---|
| `paragraph_id` | `str` | Echoed key of the requested segment |
| `translated_text` | `str` | Russian translation |
| `preservation` | `PreservationFlagsDTO` | Invariants the provider claims to preserve (numbers, formulas, citations, unicode) — flags are *claims*, re-verified independently (§10) |
| `warnings` | `tuple[TranslationWarningDTO, ...]` | Non-fatal warnings raised by this single call, scoped to this segment |

### 3.6 `TranslationResultDTO` (service-level aggregate — NOT provider output)

Produced by `TranslationService` (Phase B/C), **not** by any
`TranslationProvider`: it aggregates the per-call `TranslationSegmentDTO`s of
all segments in total order plus run-level information derived from the
persisted state. A single provider call can never produce this type; keeping
the aggregate out of the provider interface is what allows resume and partial
attempts (§8.4).

| Field | Type | Meaning |
|---|---|---|
| `run_id` | `int` | The translation run this aggregate describes |
| `provider_name` / `provider_version` / `model_name` | `str` | Taken from the run row (§8.2.1), not re-resolved here |
| `segments` | `tuple[TranslationSegmentDTO, ...]` | One entry per segment in total order (§4.3); complete only for a `completed` run |
| `warnings` | `tuple[TranslationWarningDTO, ...]` | Segment warnings from §3.5 plus run-level warnings (e.g. glossary consistency §6.2) |

### 3.7 `TranslationWarningDTO`

| Field | Type | Meaning |
|---|---|---|
| `code` | `str` | Stable machine-readable code (contract — existing values must never be renamed) |
| `message` | `str` | Safe human-readable message |
| `paragraph_id` | `str \| None` | Segment-scoped when applicable |

Initial warning codes: `numeric_invariant_warning`,
`citation_marker_warning`, `formula_warning`,
`glossary_term_substitution` (informational), `mixed_language_residual`,
`table_structure_warning` (heuristic row/column drift, §5.2),
`unparsed_numeric_span` (fail-safe verbatim requirement, §5.4) and
`unknown_unit_suffix` (informational: number followed by a short letter-only
tail that is not in the closed v1 unit list, §5.4 rule 0).

## 4. Granularity: what exactly gets translated

### 4.1 Unit of translation

The translation unit is the **paragraph**, with headings translated as
separate segments of `kind="heading"`. Whole documents are never sent to the
provider in one call, and paragraphs are never merged: each source paragraph
maps to exactly one segment row and exactly one provider output entry.

Per-segment calls carry: the segment's verbatim `text`; section context
(`heading` + normalized `label`); up to two neighboring **segment** texts
(`previous_paragraph_text`, `next_paragraph_text`) taken from the total order
of §4.3 — the neighbors therefore include heading segments: the paragraph
following a section heading receives that heading as
`previous_paragraph_text`, and a heading receives the previous section's last
paragraph as its neighbor. Also carried: the glossary; and the rolling
translation of the immediately preceding segment **in the total segment order
defined in §4.3** (`prev_translated_text`) — a bounded sliding window, never
the full translated document (the preceding segment may itself be a
translated heading). This gives cross-paragraph consistency without unbounded
context growth.

**Strictly sequential execution within one run.** A claimed attempt translates
its run's segments strictly sequentially, in total order, with no batching or
parallelism (bounded sequential per-segment retries only — see §17
non-goals). The attempt **stops at the first failing segment** once that
segment exhausts its bounded per-segment retry budget; later segments are not
attempted in that attempt. Consequence — the **prefix invariant**: at every
observable moment, the persisted segments of a run form a *contiguous prefix*
of the expected order of §4.3 (segments `0..k−1` present, `k..n−1` absent);
holes inside the prefix are impossible because processing is sequential and
each committed segment advances the prefix by exactly one. Resume (§8.4)
therefore always restarts from **the first missing segment** `k`, and the
persisted prefix is exactly what previous attempts committed.

`prev_translated_text` is always **read fresh from PostgreSQL immediately
before every provider call**, never taken from an attempt's in-memory history:
the service issues one short SELECT per segment (the translated text of the
preceding segment in total order, committed by its own earlier transaction).
Because segments commit sequentially (§8.4), the call for segment *k+1* is
guaranteed to see the committed translation of segment *k*. Consequences: a
resumed attempt after a crash, a lease-expiry recovery or any skipped segment
reconstructs exactly the same rolling context as an uninterrupted run, and no
uncommitted or attempt-local buffer can ever leak into a provider prompt.

Rationale for paragraph granularity: it matches the provenance model (each
paragraph already carries its own `SourceSpan` set), keeps each provider call
small and retryable, and makes completeness verification a simple
segment-by-segment check.

### 4.2 Stable segment identity (`paragraph_id`)

`paragraph_id = sha256(canonical_json({source_extraction_id, section_id,
kind, paragraph_index}))` — the **full 64-character lowercase hex digest**
(no truncation: a 16-hex prefix has no collision argument for an
adversarially chosen large key space and buys nothing here, since ids are
stored, not transmitted). Canonical encoding: same JSON rules as
`input_sha256` (§8.2). Deterministic for a given artifact: re-running
translation of the same artifact reproduces the same keys.

The key is **position-based, not content-based**: it is derived from the
immutable artifact coordinates (`source_extraction_id` + the structurer's
deterministic `section_id` + segment kind + index). It intentionally does
*not* hash the paragraph `text`, so identity stays stable by construction
even though the artifact is immutable anyway, and identity never collides
through equal text of different segments.

Heading/paragraph disambiguation: the key inputs include `kind`, and the
index spaces are disjoint — a heading is the unique segment
`(kind='heading', paragraph_index=-1)` of its section, while paragraphs occupy
`0..n-1`. Two different segments of one section can therefore never produce
the same id, and identical heading texts in different sections differ through
`section_id`. Persisted column type: `String(64)` with a
`^[0-9a-f]{64}$` CHECK, mirroring the `input_sha256` convention.

### 4.3 Order preservation, total order and expected set

`translated_segments` rows carry `section_position` (0-based index of the
section in the artifact) and `paragraph_index` (0-based index within the
section; a heading is its own segment with `kind='heading'` and
`paragraph_index=-1`). Two schema-level constraints (§8.3) enforce the shape
and uniqueness of this coordinate pair:

- **kind/index coherence CHECK** `ck_translated_segments_kind_index`:
  `(kind = 'heading' AND paragraph_index = -1) OR (kind = 'paragraph' AND
  paragraph_index >= 0)` — an inconsistent combination can never be stored,
  so `(section_position, paragraph_index)` alone identifies the segment kind
  unambiguously;
- **unique constraint** `uq_translated_segments_position` on
  `(run_id, section_position, paragraph_index)` — since the CHECK makes
  `kind` a function of `paragraph_index` within a row, dropping `kind` from
  the key loses no information while guaranteeing real position uniqueness
  (the previous four-column key redundantly repeated `kind`).

**Total segment order** (used for `prev_translated_text`, context neighbors
and API listing): sort all segments of the run by
`(section_position ASC, paragraph_index ASC)`. Because `paragraph_index` is
unique within a section (`-1` for the heading, `0..n-1` for paragraphs) and
sections are linearly ordered by position, this order is total and
tie-free; no `kind` tie-breaker is needed. Headings therefore precede their
section's paragraphs, and the last paragraph of a section is followed by the
heading of the next section.

**Prefix invariant** (see §4.1): under strictly sequential execution, the
persisted subset of any run at any time equals the first *k* elements of this
total order restricted to the expected set — resume starts from element *k*,
the first missing one.

**Expected segment set** (formal, computed from the deserialized artifact by
a pure function used identically at enqueue, during resume and at the
completion gate): for every section in artifact order —

- exactly one segment `(kind='heading')` **iff** `section.heading is not
  None` (the preamble section produced by the segmenter carries no heading
  and contributes no heading segment);
- exactly one segment per paragraph `(kind='paragraph', index=i)`;
- a section with a heading but zero paragraphs contributes exactly one
  heading segment; a section with neither heading nor paragraphs would
  contribute nothing (the current segmenter never emits such a section, but
  the function is defined for it, so future segmenters stay compatible).

Empty-source text (whitespace-only paragraphs) is still a segment: emptiness
is never a reason to drop coverage silently.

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
extractor pulls invariant tokens from the *plain text* of the paragraph (the
artifact stores paragraph text + provenance spans only — there is no table or
formula AST anywhere upstream, so every detector below operates on raw text):

- **Numbers** — tokenized by an explicit grammar, not a loose `\d+` regex
  (§5.4 defines the parsing rules).
- **Citation markers**: bracketed markers (`[12]`, `[3, 4]`, `[12–15]`) and
  parenthetical author-year patterns (`(Smith et al., 2021)`). The
  **multiset** of bracketed markers must be preserved exactly (count and
  identity); author-year strings are preserved verbatim when the provider
  keeps them.
- **Delimited formula spans** — `$...$`, `\(...\)`, backtick-wrapped spans:
  these are *lexically delimited in plain text*, so their exact substring
  presence is verifiable and they are treated as protected substrings.
- Heuristic look-alikes (lines that are >80% non-letter characters, tab- or
  multi-space-separated "table rows") are **not** verified against any AST —
  none exists upstream. They produce warnings only (§5.2).

### 5.2 Enforcement policy: hard invariants vs heuristics

**Hard invariants** (verified purely against the input DTO's text; failing
them rejects the segment → bounded retry → run failure, never silent
completion):

- Numeric-token multiset preservation per §5.4.
- Bracketed citation-marker multiset preservation (§5.1).
- Exact substring presence of every *delimited* formula span
  (`$...$`, `\(...\)`, backticks) found in the source text.

**Heuristic warnings only** (no upstream structure exists to check against;
a failure here would be unverifiable):

- Display-formula-like lines (>80% non-letter characters): the line itself is
  ordinary translatable text; a `formula_warning` is emitted if the translated
  output's corresponding line changed its non-letter ratio dramatically.
- Table-like rows: row/column counts are *reported* through
  `table_structure_warning` when the translation changes cell counts; they
  are **not** enforced, because "cells" in extracted PDF text are a guess.
- Formatting-only number changes (`1 000` → `1000`): informational
  `numeric_invariant_warning`.
- Unicode: all texts are stored and compared as-is (NFC is never applied —
  the codebase does no normalization anywhere); a `mixed_language_residual`
  warning is emitted when the output contains a run of ≥8 consecutive ASCII
  alphabetic words (possible untranslated fragment), as a **warning only** —
  proper nouns and acronyms legitimately stay in Latin script.

The strictness split above (hard vs heuristic) refines approval item #6 in
§15 and is itself listed there as a decision awaiting sign-off.

### 5.3 What must NOT happen

- No re-tokenization of source text for storage; the source snapshot is
  byte-identical to `paragraph.text`.
- No silent dropping of references or footnotes: they are ordinary text and
  go through the same completeness check as everything else.

### 5.4 Numeric token grammar and comparison rules

Numeric validation is a **hard invariant**, so the tokenizer must never report
two semantically different values as equal. Rules (pure, unit-tested):

0. **Candidate extraction contract (total, deterministic).** The extractor
   scans the segment text left-to-right in one pass:
   - **Span formation.** Every *maximal* contiguous substring containing at
     least one Unicode decimal digit (`Nd`) is exactly one candidate span.
     Candidates are non-overlapping and cover all digit-bearing substrings:
     after finishing a candidate, scanning resumes at its first unconsumed
     character. Consequently no digit-bearing span can be silently skipped —
     coverage holds by construction, and any residual doubt about a span
     routes to the verbatim fallback, never to omission.
   - **Letters and words.** Latin/Cyrillic letters adjacent to digits (no
     whitespace between) are *inside* the candidate: mixed runs like `GPT-4o`
     or OCR noise `l0mg` form one candidate whose context then fails
     classification → label or verbatim-fallback outcome (rules 6–7).
   - **Punctuation.** Common sentence punctuation terminates a candidate
     unless it is a grammar-internal symbol validated by rules 2/6 (decimal
     point, range delimiter, exponent mark); an ambiguous terminator keeps
     the candidate open and lets classification decide. Dashes and the word
     `to` are treated specially by the range-join pass below — they never
     cause a silent split of a spaced range into two independent numbers.
   - **Whitespace.** Whitespace terminates a candidate, except: (a) grouping
     spaces defined in rule 2 inside grouped numbers; (b) a single space
     directly followed by a token handled by the unit-binding / unit-suffix
     rules below. Runs of two or more spaces always terminate.
   - **Range join (deterministic post-extraction pass).** After base spans
     are formed, the extractor scans for the pattern
     `<numeric candidate><sep><numeric candidate>` where `<sep>` is exactly
     one of: whitespace + U+2013/U+2014 + whitespace, whitespace + ASCII
     hyphen + whitespace, or whitespace + the lowercase word `to` +
     whitespace. Each match joins both candidates into a **single range
     candidate** (classified by rule 6 step 3), so `10 – 20` and `10 to 20`
     are ranges, never two independent numbers. Joining is applied once,
     left-to-right, non-overlapping, and a joined range cannot itself be a
     join operand (`10 – 20 – 30` → range(10,20) plus a separate plain `30`
     flagged with `numeric_invariant_warning`).
    - **Scientific join (deterministic post-extraction pass).** The extractor
      also scans for `<mantissa candidate><sep>×<sep>10<exp marker><exponent>`
      where `<sep>` is optional single whitespace, `<exp marker>` is ASCII `^`
      followed by an optionally signed digit run, or a maximal superscript
      run (U+2070–U+207C incl. U+00B2/U+00B3), and `<exponent>` is that
      digit/superscript run. Each match joins mantissa, base `10` and
      exponent into a **single scientific candidate** (classified as
      `scientific` per rule 1 / step 2), so `6.02 × 10^23`, `6.02×10²³` and
      spaced variants are one token, never two independent numbers. The join
      is lexical and locale-independent: it fires on already-formed candidates
      whatever decimal reading rule 2 assigns their mantissas — therefore
      `6,02 × 10^23` (RU decimal comma) joins first, then classifies. A joined
      scientific candidate takes no part in further range joins; if any
      element after the join fails to parse (missing/invalid exponent), the
      whole joined span goes to verbatim fallback rather than splitting.
   - **Unit-like tail tokens (warning channel).** When a numeric (or just
      joined-range / joined-scientific) candidate is followed by exactly one
      space and a maximal token T consisting solely of Unicode letters (no
      digits, punctuation or internal whitespace) with length ≤ 6:
      - if T matches the closed v1 unit list or its RU alias table (step 4) →
        bind number+unit into one token as today (`5 kg`, `5 кг`, `10 nm`);
     - otherwise T is **not** classified as a unit and remains ordinary
       translatable text, but the validator emits an informational
       `unknown_unit_suffix` warning scoped to this span (`5 lbs`,
       `3 times`). The number itself is still compared numerically; the
       contract makes **no equality claim about unlisted units** — they are
       outside validation scope by declaration, surfaced as a warning, and
       therefore can never be silently dropped while the run claims full
       preservation. Words longer than 6 characters, tokens containing digits
       or punctuation, and multi-word tails take no special treatment at all
       (plain prose). Extending the v1 list converts previously-warned spans
       into properly bound tokens (contract change, same rule as step 4).
   - **Neighboring tokens.** Spans already claimed by the §5.1 extractors
     (bracketed citations, delimited formulas) are excluded from numeric
     scanning with the exclusion recorded; exclusions only shrink coverage of
     already-counted text and never create spans outside candidates.

1. **Token grammar.** A numeric token is one of: `plain` (`123`, `-4.5`,
   `+7`), `grouped` (thousand-separated: `1,000`, `12 345`, `12 345` with
   ASCII space / narrow NBSP U+202F / NBSP U+00A0), `scientific`
   (`1.5e-3`, `6.02 × 10^23`, `10⁻³` superscript form; spaced constructions
   are extracted as one candidate via the rule-0 scientific join), or `range`
   (exact delimiter set in rule 6, step 3; spaced ranges arrive joined via
   the rule-0 range-join pass). Units attach to the whole token
   via the fixed unit list of rule 6 (step 4), with whitespace binding
   performed by the rule-0 unit rules, and are compared case-sensitively
   as part of the token.
2. **Decimal separator disambiguation.** In EN source text `.` is decimal; a
   comma inside digits is a thousands separator only when it appears in
   groups of exactly three from the right (`1,000,000` ✓, `1,5` ✗ — that is a
   decimal written RU-style and is parsed as `1.5`). In RU output a `,`
   between digits is decimal (`1,5` ≡ `1.5`) and spaces/NBSP/thin spaces are
   grouping. Ambiguous forms (`1,2345`, `1.234,56`) are normalized by their
   locale-appropriate rule set; if *both* readings are grammatically legal
   for a bare token, the pair is classified **ambiguous** and downgraded to
   an exact-string comparison plus a `numeric_invariant_warning` — it never
   silently equates `1,234` (one thousand…) with `1.234` (decimal) on the
   strength of a guess.
3. **Normalization preserves value, never re-formats freely.** Normalized
   form = signed decimal mantissa + decimal exponent (scientific folded into
   the exponent) + unit string. `1 000` ≡ `1000` ≡ `1·10³`; `0.50` ≡ `0.5`;
   the sign is always preserved: `-4.5` never normalizes onto `4.5`. A range
   normalizes to the *ordered pair* `(low, high)` — endpoint order is part of
   the value, so `20–10` never equals `10–20`.
4. **Repeats count.** Comparison is multiset-based: each occurrence of each
   normalized token must appear in the output with the same multiplicity.
   `p < 0.05 ... p < 0.05` requires two occurrences; an invented third fails.
5. **Fail-safe direction.** When the tokenizer cannot classify a span with
   certainty (mixed scripts, OCR noise like `l0 mg`), it does not invent a
   value: the span is reported as an `unparsed_numeric_span` warning and the
   raw substring is required verbatim instead. False equality is prohibited;
   false inequality (warning + verbatim requirement) is acceptable.
6. **Boundary algorithm (deterministic, applied per candidate span).**
    For each maximal run of characters containing at least one digit:
    - **Step 1 — sign attachment.** A leading `+` or minus (ASCII `-` or
      U+2212) belongs to the token only when directly adjacent to the digits
      with no whitespace; an isolated hyphen flanked by whitespace (`10 – 20`)
      is a range delimiter, never a sign. Signs are preserved through
      normalization: `-4.5` never normalizes onto `4.5`.
    - **Step 2 — interior symbols.** Only digits, rule-2 separators, decimal
      points validated against rule 2, and exponent markers (`e`, `× 10^`,
      superscripts) may appear inside the numeric core.
    - **Step 3 — range delimiters.** Recognized delimiters, exactly: en dash
      U+2013, em dash U+2014, ASCII hyphen surrounded by whitespace, or the
      word `to`. Spaced forms arrive already joined by the rule-0 range-join
      pass; an ASCII hyphen *without* flanking whitespace (`2-3`, `10-20`) is
      not a delimiter: the span stays unclassifiable and must fall back
      (step 5). Negative endpoints (`-10–-20`, `-10 – -20`) parse only when
      each endpoint independently passes steps 1–2 (the sign attaches to its
      own endpoint across the join); otherwise the whole span falls back. A
      unit bound after a range applies to the entire range as one shared unit
      (`10–20 kg` normalizes to `(10, 20)` + `kg`; it never becomes two
      numbers plus a stray unit). The parsed range keeps its ordered pair
      (§5.4 rule 3), so `20–10` never equals `10–20`.
    - **Step 4 — units.** After the numeric core, consume the longest match
      from the **closed v1 unit list** enumerated in this step (case-sensitive;
      `/` compounds of two listed units and exponents `²`/`³` on listed units
      are formed compositionally). The v1 list is deliberately minimal —
      anything outside it is never guessed:
      length: `nm`, `µm`, `mm`, `cm`, `m`, `km`; mass: `kg`, `g`, `mg`, `µg`;
      volume: `L`, `mL`, `µL`; amount: `mol`, `M`; time: `s`, `ms`, `min`,
      `h`; temperature: `°C`, `K`; frequency: `Hz`, `kHz`, `MHz`;
      energy/particle physics: `eV`, `keV`, `MeV`, `GeV`; percent: `%`.

      **Closed RU alias table.** Because target texts are Russian, the v1
      list carries exactly these canonical→RU aliases (exact Unicode strings,
      matched by code-point equality — never transliterated, never guessed;
      Latin and Cyrillic look-alikes such as ASCII `c` vs Cyrillic `с` are
      different tokens):
      `nm`→`нм`; `µm`→`мкм`; `mm`→`мм`; `cm`→`см`; `m`→`м`; `km`→`км`;
      `kg`→`кг`; `g`→`г`; `mg`→`мг`; `µg`→`мкг`; `L`→`л`; `mL`→`мл`;
      `µL`→`мкл`; `mol`→`моль`; `M`→`М`; `s`→`с`; `ms`→`мс`; `min`→`мин`;
      `h`→`ч`; `°C`→`°C`; `K`→`К`; `Hz`→`Гц`; `kHz`→`кГц`; `MHz`→`МГц`;
      `eV`→`эВ`; `keV`→`кэВ`; `MeV`→`МэВ`; `GeV`→`ГэВ`; `%`→`%`.
      A token matching a RU alias normalizes to its canonical unit before
      comparison, so `5 кг` ≡ `5 kg` holds by *table lookup only*. Aliases
      not in the table (`КГ`, `Kg`) match nothing and follow the unknown-tail
      rules — no implicit localization happens anywhere.
      Extending the alias table is a contract change with the same rules as
      the main list.

      Any trailing characters after the numeric core that are not a list
      match (and still touch digits) — an unknown or ambiguous unit, OCR noise
      like `l0mg`, label-like forms such as `v2.1` outside formula delimiters
      — turn the whole span into a **label**: compared verbatim, excluded from
      the numeric multiset, flagged `numeric_invariant_warning`. Extending the
      list in a later revision is a contract change: it may add units, but
      must not alter how already-listed units compare. Suffixes separated by
      whitespace are governed by the rule-0 unit-like tail rules instead
      (binding or `unknown_unit_suffix` warning); this step only covers
      suffixes directly touching the numeric core.
    - **Step 5 — guaranteed fallback.** Every undecidable case — two legal
      readings, unrecognized symbol inside the span, boundary collision with
      spans already claimed by the §5.1 citation/formula extractors — exits
      this algorithm as **verbatim comparison plus warning**. There is no
      code path where ambiguity resolution can skip the verbatim branch: the
      classifier is total, and every digit-bearing span ends in exactly one
      of {normalized token, ordered range, label, verbatim-fallback}.
7. **Fallback ladder (deterministic order).** For every candidate span the
   validator tries, in order: (a) classify → normalize → compare normalized
   values; (b) on ambiguity or parse failure → verbatim substring comparison
   plus `unparsed_numeric_span` / `numeric_invariant_warning`; (c) never
   drop, merge or rewrite a candidate silently. Informational warnings such
   as `unknown_unit_suffix` may accompany an outcome without changing it.
   Every digit-bearing span of
   the source text ends up under exactly one outcome, making the check total
   and reproducible.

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
  which is sync CPU-bound work). The return type is exactly one
  `TranslationSegmentDTO` (§3.5); the document-level `TranslationResultDTO`
  (§3.6) is a service aggregate and is never part of this interface.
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
- **Exact-version resolution (no silent fallback).** A run persists
  `provider_name`, `provider_version` and the prompt-template version inside
  `provider_params` (§8.2.1). Before constructing a provider instance for a
  claimed run, the worker resolves the concrete implementation by **exact
  match** of `(name, version)` in the in-module registry, and selects the
  prompt template by its exact version string. There is no "use the latest /
  closest available version" behavior: if the persisted version is not
  present in the current build, claim fails with `ProviderConfigurationError`
  → run `failed` with non-retryable `provider_configuration` (§11.2). This
  guarantees that a redeploy can never silently reinterpret an existing run's
  frozen generation identity; re-running with new versions means creating a
  new run (§8.2.2).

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
| `provider_name` / `provider_version` | String(64) | Recorded at run creation from the injected provider; resolved back to the **exact same implementation version** at claim time — no silent fallback (§7.1) |
| `model_name` | String(128) | Effective model resolved once at enqueue (§8.2.1) |
| `source_language` / `target_language` | String(8) | `en` / `ru` |
| `input_sha256` | String(64), CHECK `^[0-9a-f]{64}$` | Canonical hash (§8.2) |
| `glossary_sha256` | String(64), **NOT NULL**, CHECK format | Hash of the normalized snapshot; an empty glossary hashes to the hash of `[]`, never NULL — the dedupe index (§8.2) requires a non-null value |
| `glossary` | JSONB default `[]` | Frozen snapshot for reproducibility |
| `provider_params` | JSONB, NOT NULL default `{}` | Full output-affecting snapshot incl. prompt-template version (§8.2.1) |
| `provider_params_sha256` | String(64), **NOT NULL**, CHECK `^[0-9a-f]{64}$` | Canonical hash of the `provider_params` snapshot; part of the dedupe key (§8.2) |
| `status` | String(32), CHECK IN `pending/processing/completed/failed` | State machine in §11.3 (mirrors the documents worker, including failed→pending rescheduling) |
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
`compute_input_sha256`). Hashed payload — JSON object with exactly these
keys, serialized with `ensure_ascii=False`, sorted keys, compact separators,
UTF-8, then SHA-256 hexdigest:

```jsonc
{
  // Top level — exactly three keys:
  "source_extraction_id": <int>,
  "sections": [ /* sections in artifact order; index = section_position */ ],
  "glossary":   [ /* normalized entries in sort order (see below) */ ]

  // Each element of "sections" — exactly five keys:
  //   "section_id":   string                 // structurer's deterministic id
  //   "label":        string                 // normalized SectionLabel value
  //   "heading":      string | null          // verbatim heading text or null (preamble)
  //   "heading_span": {page_number:int, start_offset:int, end_offset:int} | null
  //                   // raw_text omitted: provably redundant (= page.text[start:end])
  //                   // — excluded to keep the hash independent of page storage
  //   "paragraphs": [ {"index": int,         // 0-based
  //                    "text":  string,      // verbatim paragraph text
  //                    "spans": [{page_number:int, start_offset:int,
  //                               end_offset:int}] } ]

  // Each element of "glossary" — exactly four keys (the FULL GlossaryEntryDTO
  // per §6.1; all four affect generation or the post-check, so all four are
  // hashed):
  //   "source_term":    string
  //   "target_term":    string
  //   "description":    string | null
  //   "case_sensitive": bool
  // Entries appear in the normalized order of §6.1 (sorted by source_term,
  // duplicates collapsed, conflicting duplicates already rejected with 422).
}
```

(The skeleton above is normative; the bracketed comments enumerate the exact
key sets and their types — no other keys exist at any level.)

Provider identity and generation parameters are deliberately **not** part of
`input_sha256` (they live in their own columns and in the dedupe key below);
`source/target_language` are also excluded because they are fixed constants
of this milestone (`en`/`ru`) and cannot vary between runs.

- **Enqueue-time dedupe:** `POST translate` for an artifact that already has
  a non-terminal (`pending`/`processing`) run with the same
  `(provider_name, provider_version, model_name, input_sha256,
  glossary_sha256, provider_params_sha256)` returns the existing run instead
  of creating a duplicate. Enforced at the application level; the **partial
  unique index**
  `uq_translation_runs_active_dedupe ON translation_runs
  (source_extraction_id, provider_name, provider_version, model_name,
  input_sha256, glossary_sha256, provider_params_sha256)
  WHERE status IN ('pending','processing')` makes it race-safe. Index columns
  equal the application-level key exactly: every column participating in the
  comparison is indexed. Because `provider_params_sha256` covers *all*
  output-affecting parameters (§8.2.1), two enqueues with different
  temperature/prompt-template never collide, and two identical ones can.
- **Concurrent enqueue — safe resolution.** Two simultaneous identical
  `POST`s both attempt the INSERT; PostgreSQL serializes them on the partial
  index. The loser receives a unique-violation error inside an aborted
  transaction and must recover safely:
  1. Roll back the failed transaction completely (the violation aborts it;
     no partial state survives).
  2. Start a **fresh short read transaction** and SELECT the active run by
     the full dedupe key (`status IN ('pending','processing')`).
  3. If found → return it as 200 `reused`. This is the normal case.
  4. If **not** found — the winner completed or terminally failed *between*
     the collision and this re-read (the partial index no longer covers it,
     so the loser's earlier INSERT could now also succeed). Treat this as a
     historical re-run: retry the INSERT once in its own transaction; if it
     still violates, loop back to step 2 (bounded retries, e.g. 3, then 500).
     The retried INSERT creates a new run — consistent with the rule that a
     terminal run is only continued by inserting a new one.
  No SELECT-then-INSERT check-then-act pattern gates the happy path, so the
  common race is resolved by the database constraint rather than lock
  ordering. Different configs enqueued concurrently do not collide (different
  index keys) and legitimately create separate runs.

### 8.2.1 Provider snapshot frozen at enqueue

A run must be immune to later configuration changes. At enqueue time the row
captures **two distinct kinds** of provider state, and only the first is
persisted:

**Persisted generation config (output-affecting, snapshotted):**

- `provider_name`, `provider_version`, `model_name` (the effective model:
  request body `model` if given, else the configured default — resolved once,
  at enqueue);
- `provider_params` JSONB — the *complete* set of output-affecting parameters
  actually sent per segment: sampling/generation parameters (`temperature`,
  `top_p`, max tokens, response-format flag) and the prompt-template version
  string, plus any future knob that influences output. The object is closed
  by contract: anything a provider sends beyond these fields is a contract
  violation, not a silent extra;
- `provider_params_sha256` — SHA-256 over the canonical JSON serialization of
  that snapshot (same encoding rules as `input_sha256`), stored NOT NULL and
  included in the dedupe key (§8.2). Two runs with byte-different parameter
  snapshots are never deduped; identical snapshots always hash identically.

**Runtime-only state (never persisted, never hashed):** base URL, API key and
any other secret/endpoint material. These stay in settings and are resolved
from the *current* configuration at claim time. Rationale: (a) secrets must
never enter rows, logs or hashes; (b) an endpoint rotation must not orphan
existing runs — they keep their frozen generation identity while talking to
the currently configured endpoint.

The worker constructs the provider instance for a claimed run from the
persisted values only — it never re-reads the model/params settings for a run
that already exists. Provider implementation and prompt template are resolved
by **exact `(name, version)` / template-version match** (§7.1); if that exact
version is absent from the current build, claim fails with
`provider_configuration` (non-retryable) instead of falling back to whatever
version happens to be installed. Missing credentials/endpoints fail the same
way — never a silent fallback to new settings. Consequence: changing the
configured model, defaults or library versions affects only runs enqueued
afterwards; the dedupe key keeps runs with different models or parameters
naturally distinct.

### 8.2.2 Historical re-runs are new rows

After a run is terminal (`completed` or terminally `failed`), re-running the
same request inserts a new run (LLM outputs are nondeterministic and old
translations are immutable). This matches the "previous translations are
immutable and versioned" decision.

### 8.3 `translated_segments`

Immutable rows; written during a run and never updated afterwards.

| Column | Type | Notes |
|---|---|---|
| `id` | Integer PK | |
| `run_id` | Integer FK → `translation_runs.id`, RESTRICT, indexed | |
| `paragraph_id` | String(64), CHECK `^[0-9a-f]{64}$` | Stable identity (§4.2) |
| `section_position` | Integer, CHECK ≥ 0 | Section order in the artifact |
| `kind` | String(16), CHECK IN `heading/paragraph` | Coherent with `paragraph_index` via `ck_translated_segments_kind_index` |
| `paragraph_index` | Integer, CHECK ≥ -1 | `-1` iff `kind='heading'`, else `≥ 0` (same CHECK) |
| `source_text` | Text | Verbatim snapshot of the source paragraph/heading |
| `source_spans` | JSONB | Verbatim `SourceSpan` list of the paragraph |
| `section_id` | String(64) | From the artifact |
| `translated_text` | Text | |
| `preservation_flags` | JSONB | Provider claims (§3.5) |
| `warnings` | JSONB default `[]` | Segment-level warnings |
| `created_at` | timestamptz | Append-only; no `updated_at` |

Constraints (§4.3):

- `ck_translated_segments_kind_index`: `(kind = 'heading' AND
  paragraph_index = -1) OR (kind = 'paragraph' AND paragraph_index >= 0)` —
  makes `kind` a deterministic function of `paragraph_index`;
- `uq_translated_segments_position` on `(run_id, section_position,
  paragraph_index)` — real position uniqueness; `kind` is redundant here
  because of the CHECK above;
- `uq_translated_segments_paragraph_id` on `(run_id, paragraph_id)` — one row
  per identity key.

### 8.4 Partial failure, resume and retry semantics

- **Strictly sequential, stop at first error.** Within an attempt, segments
  are processed strictly sequentially in total order (§4.1); when a segment
  exhausts its bounded per-segment retries the attempt stops immediately —
  subsequent segments are not attempted. Therefore the persisted segments of
  a run always form a **contiguous prefix** of the expected order: rows
  `0..k−1` exist, rows `k..n−1` do not, and no hole can appear inside the
  prefix (the prefix invariant).
- Segments are persisted **incrementally and atomically**: each completed +
  validated segment is written in **one short transaction** containing both
  the segment INSERT and the relative run update
  `translated_count = translated_count + 1`. The UPDATE carries the token
  guard (`id + status='processing' + token`) and is executed *first*; if it
  matches zero rows the transaction rolls back and nothing is inserted — the
  INSERT therefore can never commit without ownership, and a segment row can
  never exist without its counter increment (or vice versa). Because commits
  are sequential, the provider call for the next segment reads the
  `prev_translated_text` of this just-committed segment straight from
  PostgreSQL (§4.1) — attempt-local history is never used. A stale worker
  after recovery commits nothing. A crashed attempt loses at most its
  in-flight segment; everything committed stays durable and immutable.
- A **retry attempt resumes from the first missing segment**: on every claim
  (including recovery after lease expiry), the worker computes the expected
  order (§4.3), finds the smallest-position expected segment without a
  persisted row (`k`) — guaranteed to be exactly the end of the persisted
  prefix — and translates segments `k..n−1` in order. Already-persisted
  segments are never re-translated, never updated and never deleted within
  the same run — resume preserves them by construction. Provider cost is
  proportional to missing work.
- Resume correctness of rolling context after skipped segments is defined in
  §4.1: context always comes from persisted state ordered by
  `(section_position, paragraph_index)`, so any attempt reproduces the same
  inputs for the same segment.
- The run reaches `completed` **only** when the persisted segment set equals
  the expected set exactly (§10.1): no missing segment, no extra segment, no
  duplicate (`uq_translated_segments_paragraph_id` makes duplicates
  impossible at the schema level; Phase C still verifies). Any gap after all
  missing segments were processed → `translation_incomplete`.
- Terminal states: `failed` runs whose error code is non-retryable, or whose
  attempts budget is exhausted, are **not** picked up by polling. An explicit
  restart of such a run happens only through a *new* run inserted by
  `POST translate` (§8.2 re-run semantics); the old failed run and its
  partially translated segments remain untouched as history. There is no
  in-place "revive" of a terminal run in v1 (candidate simplification noted
  in §15 item #10).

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

Pure functions, fully unit-testable without a database or provider. Checks
10.1–10.5 are **hard gates**; 10.6–10.7 are heuristic/warning-only (§5.2).

### 10.1 Completeness

Let `E` be the expected segment set derived from the deserialized artifact by
the pure function of §4.3 (each element identified by
`(kind, section_position, paragraph_index)` and its `paragraph_id`). The
check requires, in this order:

- `persisted ⊇ E`: every expected segment has a row (missing → gap, error
  `translation_incomplete`);
- `persisted ⊆ E`: no row exists whose coordinates are absent from `E`
  (extra/unknown id → error `validation_permanent`; possible only if a run
  was written against an artifact that later changed — impossible for
  immutable artifacts, kept as defense);
- duplicates are structurally impossible (`uq_translated_segments_paragraph_id`,
  `uq_translated_segments_position`) and re-verified here;
- by the prefix invariant (§4.1) the missing elements are exactly a suffix
  of the expected order — any gap at the gate means processing stopped early;
- `translated_count == len(E) == segment_count` at completion (the counter
  is informational; the gate trusts the rows, not the counter).

### 10.2 Source fidelity

Each stored `source_text` equals the artifact paragraph text byte-for-byte;
`source_spans` equal the artifact spans.

### 10.3 Numeric invariant (§5.4)

Normalized numeric-token multiset of `source_text` equals (not merely
sub-multiset of — equality rejects both lost *and* invented numbers) that of
`translated_text`, under the §5.4 grammar; ambiguous tokens degrade to
verbatim comparison with warnings.

### 10.4 Citation invariant

Bracketed citation-marker multiset preserved exactly.

### 10.5 Formula invariant

Every *delimited* formula span (`$...$`, `\(...\)`, backticks) appears
verbatim. Display-formula-like lines are heuristics — warnings only (§5.2).

### 10.6 Table heuristic (warning-only)

Cell-count drift on table-like rows produces `table_structure_warning`; it
never fails a segment (§5.2).

### 10.7 Glossary check (warning-only)

Run-level consistency scan (§6.2), warnings only.

---

Hard checks 10.1–10.5 failing → the segment is rejected and retried within
the attempt; after the bounded per-segment retry budget the run transitions
per the §11.3 state machine (retryable code → requeued while budget remains;
otherwise `failed` with the stable error code). A run is never `completed`
while any hard check fails — the hard guarantee from the milestone brief.

## 11. Worker (`worker.py`) and error codes

### 11.1 `TranslationWorker`

A direct structural clone of `DocumentProcessingWorker` over the new tables:

- polls `translation_runs` for `pending` rows, oldest first (never claims
  `failed` rows directly — see the state machine in §11.3);
- atomic `claim_pending` (conditional UPDATE: `status='pending'` +
  `processing_token IS NULL` → `processing`, token, lease, `attempts+1`);
- on claim, the attempt resumes from the first missing segment: expected
  order minus the persisted contiguous prefix (§8.4); earlier segments are
  skipped and never re-translated;
- lease renewal loop guarded by `id + status='processing' + token`; renewal
  failure cancels the attempt;
- crash recovery of expired leases: conditional UPDATE guarded by
  `status='processing' AND lease_expires_at < now()` — below budget → back to
  `pending` with `processing_token=NULL` (the next claim resumes around the
  lost in-flight segment), at/above budget → `failed` with terminal code
  `translation_interrupted`;
- after a failed attempt the worker records the stable error code (`failed`)
  and reschedules (`failed` → `pending`) **only** when the code is in
  `RETRYABLE_TRANSLATION_ERROR_CODES` = `{provider_transient,
  provider_response_malformed, translation_incomplete}` and
  `attempts < max_attempts` — identical policy to the processing worker's
  `_maybe_reschedule`; non-retryable codes (`provider_configuration`,
  `provider_client_permanent`, `invalid_source_artifact`,
  `validation_permanent`) and exhausted budgets stay `failed`;
- graceful shutdown with token-guarded claim release, aligned with the
  attempts budget: **below** `max_attempts` → release flips the run back to
  `pending` (token/lease cleared, interruption recorded via `error_code`), so
  a drained run resumes instead of burning progress; **at/above** the budget →
  the run stays terminally `failed` with `translation_interrupted`, exactly
  like the documents worker's `release_claim`;
- configuration: `TRANSLATION_WORKER_ENABLED=false` by default (same
  default-off posture as `WORKER_ENABLED`), plus poll/concurrency/lease/
  attempts settings mirroring the existing worker keys.

### 11.2 Error code contract (persisted in `error_code`, exposed via API)

| Code | Retryable (auto-reschedule while budget remains) | Meaning |
|---|---|---|
| `provider_configuration` | no | Missing/invalid provider settings or credentials at claim time |
| `provider_transient` | yes | HTTP 429/5xx, timeout, transport failure |
| `provider_client_permanent` | no | Permanent HTTP 4xx other than 429: the provider rejects the request itself (bad parameters, auth, unknown model); retrying the same request cannot succeed |
| `provider_response_malformed` | yes (bounded) | Unparseable provider output |
| `validation_permanent` | no | Hard invariants still violated after per-segment retries |
| `translation_incomplete` | yes | Expected-set gap after all reachable segments were processed |
| `invalid_source_artifact` | no | Stored artifact cannot be deserialized |
| `translation_interrupted` | as requeue semantics below | Lease expired / shutdown cancellation; becomes terminal only when the attempts budget is exhausted |

`translation_interrupted` is not in `RETRYABLE_TRANSLATION_ERROR_CODES`: the
recovery/release paths decide requeue-vs-terminal directly from the attempts
budget (mirroring the documents worker's handling of
`PROCESSING_INTERRUPTED`), so listing it among retryable codes would be
misleading.

### 11.3 Run state machine (authoritative for retry/resume/restart)

States: `pending`, `processing`, `completed` (terminal), `failed`.

```
claim (token+lease, attempts+1)        Phase C success
pending ────────────────────────▶ processing ────────────────▶ completed
   ▲                                   │      (completeness pass)
   │ reschedule: retryable code &      │
   │ attempts < budget;                │ permanent error OR
   │ lease-expiry recovery;            │ per-segment budget exhausted
   │ shutdown release — all token-     ▼
   │ guarded                       failed ◀─┘
   └──────────────────────────────────┘
failed: never polled by the worker. Explicit restart = POST translate
inserts a NEW run (§8.2); the old failed run and its persisted segments
remain untouched as history. No in-place "revive" endpoint exists in v1.
```

Transitions and guards (every transition is a single conditional UPDATE):

| From → To | Trigger | Guard |
|---|---|---|
| pending → processing | worker claim | `status='pending' AND processing_token IS NULL`; sets token, lease, `attempts+1` |
| processing → completed | Phase C completeness pass (§10.1) | `id + status='processing' + token`; clears token and lease |
| processing → failed | permanent error / validation budget exhausted | same token guard; records stable `error_code` |
| processing → pending | lease-expiry recovery; graceful-shutdown release | recovery: `status='processing' AND lease_expires_at < now()`; release: token match; **both branch on the attempts budget** — below → requeue (`pending`, token/lease cleared, `error_code='translation_interrupted'` recorded), at/above → `failed` with `translation_interrupted` |
| failed → pending | automatic reschedule right after a retryable failure | recorded code ∈ RETRYABLE **and** `attempts < max_attempts`; clears token |
| failed → (no automatic path) | polling never selects `failed` | explicit restart creates a new run only |

**`error_code` lifecycle across transitions.** Every transition into `failed`
records the stable code + message. A `failed` → `pending` reschedule or
requeue **keeps** those fields: they document *why* the run was requeued and
remain visible through the API while the run retries (the status field, not
`error_code`, tells whether the run is live). `error_code`/`error_message` are
overwritten by the next failure or cleared when the run reaches `completed`.
Claim never touches them. This makes "pending with a recorded error_code" a
meaningful state ("previously failed with X, retrying") rather than corruption.

Properties this makes explicit:

- **Resume preserves immutable segments.** Every path back to `pending`
  (reschedule, recovery, release) leaves the run's persisted segment rows
  untouched; the next claim translates only the missing ones (§8.4). Within
  one run no segment is ever translated twice.
- **`failed` is terminal for polling**, consistent with "the worker claims
  only `pending`". The only automatic way out of `failed` is the
  reschedule performed by the worker itself immediately after the failed
  attempt, bounded by the retryable classification and the attempts budget;
  once truly terminal, continuation happens only through a new run.
- **`attempts` counts claims only**; rescheduling does not increment it, so
  the budget bounds actual work exactly as in the documents worker.
- **Determinism across resumes**: rolling context is rebuilt from persisted
  order (§4.1), so resumed runs feed the provider identical inputs for the
  same segments regardless of which attempt wrote them or where it stopped.

### 11.4 Concurrency invariants (`processing_token` as the single guard)

Every mutation of run state is a conditional UPDATE carrying
`id + expected status + processing_token` (or the documented predicate for
unowned transitions); zero matched rows always means "someone else owns or
moved this row" and the loser backs off without writing:

1. **Claim vs claim:** two workers issue the same conditional UPDATE;
   PostgreSQL row locking serializes them; exactly one matches.
2. **Renewal vs recovery:** renewal extends the lease well before expiry
   (interval = lease/3), so recovery (`lease_expires_at < now()`) and
   renewal never act on the same live window; if renewal fails (DB error →
   ownership abandoned), all later token-guarded writes by the stale worker
   match zero rows and persist nothing.
3. **Segment persistence vs recovery/completion:** each segment transaction
   executes the token-guarded relative UPDATE
   (`translated_count = translated_count + 1` WHERE `id + status='processing'
   + token`) **first** and the segment INSERT second, committing both in one
   transaction: zero matched rows aborts the batch before any insert, so an
   INSERT can never commit without ownership and row/counter can never
   diverge (§8.4). After recovery cleared the token, the stale worker commits
   nothing. Relative increments additionally make the counter immune to lost
   updates even under overlapping writers. Sequential execution plus this
   atomicity is what keeps the persisted set a contiguous prefix (§4.1):
   no concurrent writer inside one run exists, so holes cannot form.
4. **Completion vs late segment writes:** completion is token-guarded and
   executed only by the owner after its sequential segment loop finished;
   any concurrent writer without the token cannot insert.
5. **Re-enqueue vs active/recovered run:** the partial unique index (§8.2)
   permits one active run per key; an enqueue racing recovery sees the
   recovered row still `pending`/`processing` and reuses it instead of
   inserting a duplicate.
6. **Shutdown release vs crash recovery:** both are atomic conditional
   updates with disjoint predicates (token match vs lease expiry); whichever
    executes first wins, the other is a safe no-op. Both branch identically
    on the attempts budget (§11.3), so shutdown can neither resurrect an
    exhausted run nor silently drop a retryable one.

## 12. API (planned routes; contract to be approved before implementation)

All routes live under the documents router, versioned `/api/v1`, with the
standard pagination envelope `{items, total, page, per_page}` for lists.

| Method & path | Purpose |
|---|---|
| `POST /api/v1/documents/{document_id}/structured-extractions/{extraction_id}/translate` | Enqueue a translation run for one artifact (optional JSON body: `glossary`, `model`). 202 with the run summary; 200 `reused` when an active identical run exists |
| `GET /api/v1/documents/{document_id}/structured-extractions/{extraction_id}/translations` | Paginated run history for the artifact (newest first; compact summaries) |
| `GET /api/v1/documents/{document_id}/translations/{run_id}` | Run status: status, attempts, progress (`translated_count`/`segment_count`), error_code, provider/model, timestamps |
| `GET /api/v1/documents/{document_id}/translations/{run_id}/segments?page=&per_page=` | Translated segments with source snapshot and spans, ordered by the total order `(section_position, paragraph_index)` (§4.3) |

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
- **Paragraph identity & ordering:** deterministic full-SHA `paragraph_id`;
  heading vs paragraph disambiguation; gapless total order; preamble (no
  heading) and heading-only/empty-section edge cases of the expected-set
  function (§4.3).
- **Validation module:** numeric grammar per §5.4 — total candidate-extraction
  coverage (no digit-bearing span silently skipped; letters/punctuation/
  whitespace boundary rules), closed v1 unit list + RU alias table, touching
  unknown suffixes as verbatim fallback, space-separated unknown units as
  informational warnings, formatting equivalence
  (`1 000` vs `1000`), decimal-comma vs thousands-comma disambiguation,
  scientific notation folding, ordered ranges (`10–20` ≠ `20–10`), repeated
  numbers as multiset, ambiguous-token verbatim fallback, citation-marker
  multiset, delimited-formula substring, invented-number detection,
  untranslated-fragment warning, table-heuristic warning (never a failure).
  Range/unit/scientific boundary cases specifically: spaced ranges joined as single
  range candidates (`10 – 20`, `10 - 20`, `10 to 20`; rejoin-refusal for
  `10 – 20 – 30`); scientific joins as one candidate with positive and negative
  exponents (`6.02 × 10^23`, `6.02 × 10^-23`, `6.02 × 10⁻²³`) and RU decimal
  mantissa (`6,02 × 10^23`); invalid-exponent spans fall back whole; negative range
  endpoints (`-10 – -20` parsed, malformed sign variants fall back); shared unit on
  a range (`10–20 kg`); known EN/RU units after one space bind into one token
  (`5 kg`, `5 кг` equal only via the closed alias-table lookup; unlisted
  look-alikes like `КГ` never match); unknown space-separated tail (`5 lbs`)
  keeps the number in numeric comparison plus informational
  `unknown_unit_suffix` — distinct from an unparseable *touching* span, which
  requires verbatim + `unparsed_numeric_span`; a plain number followed by an
  ordinary word beyond the ≤6-letter letter-only shape (e.g. `3 methods`,
  longer or punctuated tails) triggers no unit logic at all.
- **Glossary:** normalization, duplicate rejection, case sensitivity,
  consistency-scan warnings.

### 13.2 PostgreSQL integration tests (existing DB test fixtures)

- Migration `0006` applies cleanly; `alembic upgrade head` + `current`.
- Enqueue dedupe: concurrent identical `POST`s create one run (partial
  unique index incl. `model_name` and `glossary_sha256`; loser's
  unique-violation becomes 200 `reused`); concurrent requests differing only
  by model or glossary create two runs; a historical re-run creates a second
  run after the first is terminal.
- **Dedupe vs `provider_params_sha256`:** two concurrent enqueues with the
  same artifact/model/input but different output-affecting params (e.g. a
  different temperature value or prompt-template version) create two distinct
  active runs — the hashes differ, so the partial index does not collide.
- **Enqueue race against terminal transition:** hand-crafted sequence where
  the existing active run reaches `completed` (or terminally `failed`)
  *between* the loser's unique violation and its re-SELECT (§8.2 step 4): the
  re-SELECT finds no active row, the retried INSERT succeeds, and both runs
  exist independently — the old terminal run untouched, the new one pending.
- Claim concurrency: two workers claim the same run — exactly one wins
  (same pattern as the `claim_pending` tests for documents).
- Lease expiry recovery: below-budget → `pending` with token cleared, at-budget
  → `failed` with terminal code; an abandoned worker cannot persist
  (token guard), including mid-segment transactions.
- Reschedule path: retryable failure with budget remaining flips
  `failed` → `pending`; exhausted budget stays `failed` and is never claimed.
- Segment uniqueness constraints; RESTRICT FKs (deleting a referenced source
  artifact is blocked).

### 13.3 Failure-path tests

- **Partial completion & resume:** fake provider fails at segment *k* with a
  transient code → run rescheduled (`failed`→`pending`), segments 0..k−1
  exist; the resumed attempt skips persisted segments, reconstructs
  `prev_translated_text` from persisted state (§4.1) and completes without
  re-translating earlier segments. A permanent code (`validation_permanent`)
  leaves the run terminally `failed` with segments 0..k−1 intact; the next
  `POST translate` inserts a *new* run rather than reviving it.
- **Provider outage:** all-transient failures → `failed` after the attempts
  budget; no segment rows for missing segments; originals untouched.
- **Completeness gate:** hand-crafted state with a missing segment row →
  completion is rejected (`translation_incomplete`); an extra unknown row →
  rejected as `validation_permanent`.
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
| 4 | **Resume-on-retry with contiguous-prefix invariant** | Sequential execution stops at first error; persisted segments always form a contiguous prefix of expected order; resumed attempts start from the first missing segment and preserve all earlier immutable ones (§4.1, §8.4) | Alternative: fail the whole run and start over (simpler, but wastes provider budget); parallelism would break the prefix guarantee |
| 5 | **Enqueue dedupe via partial unique index** | Only one active (pending/processing) run per `(artifact, provider_name, provider_version, model, input hash, glossary hash, provider-params hash)`; 200 `reused` vs 202; unique-violation loser re-reads safely (§8.2) | Contract-level behavior of `POST translate`; adding `provider_params_sha256` to the key means a parameter change creates a distinct concurrent run instead of being deduped |
| 6 | **Validation strictness** | Hard invariants: numbers (§5.4), bracketed citations, delimited formulas; warnings-only: tables, display-formula heuristics, glossary consistency, residual-English (§5.2, §6.2) — the split was audited and narrowed here, see items #10–#11 | False-positive risk on extracted PDF text; thresholds may need tuning |
| 7 | **API route shape** | 4 endpoints nested under documents (§12) | `api_design.md` §11 requires approval of the final contract before implementation |
| 8 | **Glossary input** | Submitted inline per request, snapshotted on the run; no glossary management table/CRUD in this milestone | Alternative is a persisted glossary entity (bigger scope) |
| 9 | **Worker config prefix** | `TRANSLATION_WORKER_*` settings, default disabled | Config surface addition |
| 10 | **No in-place revival of terminal failed runs** | A terminally `failed` run is restarted only as a new run; automatic resume exists solely within the attempts budget (§11.3). Alternative: an admin "resume" transition that reopens a `failed` run and translates only missing segments, keeping old rows | API/contract addition beyond `api_design.md` §11; adds a non-obvious state edge (`failed`→`pending` by user action) to the state machine |
| 11 | **Tables/heuristic display formulas downgraded to warnings** | Since `StructuredExtraction` has no table/formula AST, hard enforcement covers only lexically delimited formulas, numbers and citations; table cell counts and display-formula heuristics are warnings (§5.2). This narrows the earlier draft's "tables are hard failures" claim under item #6 | Changes the promised strictness of validation; requires sign-off that warning-only treatment is acceptable for the milestone's quality bar |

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

## 18. Architecture Review (audit of this contract against the current codebase)

### 18.1 Contradictions found and resolved

1. **Retry/resume vs terminal `failed`.** The draft declared `failed`
   terminal and had the worker claim only `pending`, yet §13 assumed a failed
   run resuming from its first missing segment. Resolved by making the state
   machine explicit (§11.3): retryable codes requeue `failed`→`pending` within
   the attempts budget (identical policy to `DocumentProcessingWorker`'s
   `_maybe_reschedule`), resume preserves persisted immutable segments
   (§8.4), lease-expiry recovery and shutdown release return runs to
   `pending` token-guarded, and a truly terminal `failed` run is restarted
   only as a new run (§15 #10). The test plan (§13) now matches the machine.
2. **Dedupe index narrower than the dedupe key.** The partial unique index
   omitted `model_name` and `glossary_sha256` although both participate in
   the application-level comparison; two runs differing only by model or
   glossary would have collided. Index columns now equal the full key, and
   `glossary_sha256` became NOT NULL (empty glossary hashes to the hash of
   `[]`) because PostgreSQL treats NULLs as distinct in unique indexes (§8.1,
   §8.2). Concurrent enqueue is resolved via unique-violation → reuse, not
   check-then-act.
3. **Truncated segment id.** `paragraph_id[:16]` offered no collision
   argument and hashed the paragraph text (content-derived identity for a
   position-addressable object). Replaced with the full SHA-256 over
   `{source_extraction_id, section_id, kind, paragraph_index}` — a stable
   coordinate-based key of the immutable artifact, with heading/paragraph
   ambiguity excluded by `kind` plus disjoint index spaces (§4.2).
4. **Unverifiable promises for tables/formulas.** Upstream stores only plain
   paragraphs + spans — no table/formula AST exists — so enforcing "row/column
   counts" or display-formula preservation as hard invariants promised more
   than the input DTO can prove. Hard invariants were restricted to what raw
   text can verify (numbers per §5.4 grammar, bracketed citation multiset,
   lexically delimited formula spans); the rest downgraded to named warnings
   (§5.2, pending approval as §15 #11).
5. **Numeric comparison false-equality risks.** The old rule normalized
   separators loosely (`1,000 ≡ 1000`, RU comma accepted), which equates
   values that differ semantically (decimal vs thousands comma, unordered
   ranges, collapsed exponents). §5.4 defines the token grammar, locale-aware
   separator disambiguation, ordered ranges, exponent folding, multiset
   counting and a fail-safe verbatim fallback for ambiguous spans; §10.3 now
   requires multiset *equality* (rejecting invented numbers, not just losses).
6. **Nondeterministic rolling context.** `prev_translated_text` was defined
    informally ("immediately preceding segment"), leaving resume behavior
    undefined after skipped segments. It is now read from PostgreSQL — one
    short SELECT executed immediately before **every** provider call, for the
    preceding segment of the total order `(section_position,
    paragraph_index)` which is total and tie-free; no attempt-local history
    is ever used (§4.1, §4.3, §8.4). Neighbor context follows the same total
    order.
7. **Corrupted document fragments.** Two sections of the previous draft were
   truncated mid-sentence (§8.4 completeness clause; an orphan fragment after
   the §11.2 error table). Both were rewritten coherently as part of this
   audit; no content was invented beyond the surrounding contract.

### 18.2 Technical clarifications adopted (no approval needed)

- Full-SHA positional `paragraph_id` with CHECK-constrained column type
  (§4.2, §8.3).
- DB CHECK binding `kind` to `paragraph_index` (`ck_translated_segments_kind_index`)
  and the position unique key reduced to `(run_id, section_position,
  paragraph_index)` — `kind` is provably redundant there (§4.3, §8.3).
- Strictly sequential per-run execution with stop-at-first-error and the
  contiguous-prefix invariant; resume starts at the first missing segment
  (§4.1, §8.4).
- `provider_params_sha256`: canonical hash of the complete output-affecting
  parameter snapshot (incl. prompt-template version), stored NOT NULL and
  added to the dedupe key and partial index (§8.1, §8.2, §8.2.1); persisted
  generation config explicitly separated from runtime-only credentials/endpoint.
- Exact hashed payload of `input_sha256` specified (sections with headings,
  labels, spans without redundant `raw_text`; normalized glossary) (§8.2).
- Safe concurrent-enqueue procedure after a unique violation, including the
  race where the winning run reaches a terminal state between collision and
  re-read (§8.2 step-by-step).
- Formal expected-segment set incl. preamble (no heading segment) and
  heading-only sections (§4.3), enforced bidirectionally at completion
  (§10.1); neighbor context includes heading segments (§3.4, §4.1).
- Atomicity contract for segment persistence: token-guarded relative counter
  UPDATE first, INSERT second, one transaction (§8.4, §11.4).
- `error_code` lifecycle across reschedule/requeue: kept as diagnostics on
  `pending`, overwritten on failure, cleared on completion (§11.3).
- Shutdown release aligned with the attempts budget: below → requeue to
  `pending`, at/above → terminal `failed/translation_interrupted` (§11.1,
  §11.3).
- Warning-code additions `table_structure_warning` and
  `unparsed_numeric_span` (§3.7) — additive to the warning contract, no
  existing code renamed.
- Numeric tokenizer bounds, total candidate-extraction contract (rule 0),
  closed v1 unit list with a closed RU alias table (exact code-point lookup,
  no implicit localization), deterministic range-join and scientific-join
  passes (spaced ranges/scientific constructions never split into independent
  numbers) and fail-safe fallback ladder formalized (§5.4);
  `unknown_unit_suffix` added as informational warning code (§3.7).

### 18.3 Decisions awaiting explicit approval

Items #1–#11 of §15 remain open; the audit added **#10 (no in-place revival
of terminal failed runs)** and **#11 (tables/heuristic display formulas as
warnings instead of hard failures)** and sharpened **#6** accordingly. Nothing
in this review changes fixed milestone decisions (module boundary, EN→RU,
PostgreSQL worker, immutability, completeness gate).

### 18.4 Remaining limitations

- Numeric validation operates on extracted PDF text; OCR-like noise degrades
  to verbatim requirements with warnings (§5.4 rule 5) — quality depends on
  upstream extraction fidelity.
- Table detection remains heuristic; without an upstream AST the engine can
  report drift but cannot guarantee table integrity.
- Resume granularity is one segment: a crash loses at most the in-flight
  segment's provider spend; there is no intra-segment checkpointing.
- Glossary morphological matching is out of scope for v1 (§6.2), so RU
  inflection consistency stays warning-level.
- Single-node assumption: all guarantees rely on one PostgreSQL instance as
  the coordination point; no distributed locking beyond row-level conditionals.
