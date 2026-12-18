# ResearchOS Knowledge Base & Evidence Layer — Architecture Design (Task 08.0)

> **Status:** Design document only. **Nothing described here is implemented.**
> No code, migration, dependency, `.env`, frontend or Tauri change is part of
> this task. This document proposes the target design of the Knowledge Base &
> Evidence Layer so that future work can be added without restructuring the
> modular monolith.
> **Constraint reminder:** modular monolith, PostgreSQL only, no Neo4j, no
> message broker, no RAG/embeddings/vector store, no agent framework. LLM use
> beyond the Translation Engine requires an explicitly approved milestone
> (see §13 and §14).

## 1. Architectural concept

The Knowledge Base & Evidence Layer (KB) is the missing scientific layer
between today's **document pipeline** (papers → documents → extractions →
structured artifacts → translations → visual assets) and any future research
synthesis. Its purpose:

- store **atomic scientific claims** extracted from processed documents;
- bind every claim to **evidence** — verbatim quotes located in concrete
  `StructuredExtraction` artifacts via the existing `SourceSpan` contract;
- model **methodology, results, scientific entities and relations** as
  first-class, provenance-carrying rows;
- represent **support / contradiction / insufficiency** explicitly, so that
  every scientific conclusion is checkable against its primary source;
- keep author assertions, system-extracted facts and system interpretations
  strictly separated.

Guiding principles (inherited from the existing architecture):

1. **Provenance is a hard contract, not metadata.** Every scientific statement
   stored by the KB must resolve deterministically to
   `(structured_extraction_id, section_position, paragraph_index)` and, through
   it, to page/offset spans in the exact source text. The structuring layer's
   span invariant (`raw_text == page.text[start:end]`, half-open interval,
   never crosses a page boundary) is reused verbatim as the verification
   rule for quotes.
2. **Append-only artifacts, mutable runs.** Extraction runs follow the
   proven `TranslationRun` pattern (claim/lease/token worker); evidence and
   claims are immutable rows — corrections insert new rows, never mutate old
   ones.
3. **No claim without evidence, no verdict without an evidence set.** The KB
   never stores a free-floating "fact". A claim row may exist with zero
   evidence, but it is then `unverified` and cannot be surfaced as a
   conclusion.
4. **The KB does not fetch, translate, or re-parse anything.** It consumes the
   existing pipeline outputs read-only through foreign keys.
5. **LLM extraction is a replaceable provider, like `TranslationProvider`.**
   Until a dedicated milestone is approved, the KB ships with deterministic,
   user-driven curation only (§11 stages 1–2).

## 2. Audit of the existing foundation (what already exists — do not rebuild)

The following implemented components are the integration surface of the KB.
All of them were inspected in the repository during this audit.

| Component | Location | What the KB reuses |
|-----------|----------|--------------------|
| Paper Discovery | `papers/`, `providers/` | `papers` table, `(source, external_id)` dedup, `InternalPaperDTO` boundary; KB never touches providers. |
| Document ingestion + storage | `documents/`, `documents/storage/` | Content-addressed objects; KB references documents only via FKs, never paths. |
| PDF extraction | `documents/extraction/` | `ExtractionResult.pages` JSONB (`{page_number, text}`) — the immutable text a quote is verified against. |
| Structuring | `documents/structuring/` | `StructuredExtraction` append-only artifacts; `SourceSpan`, `SectionDTO`, `ParagraphDTO`, `SectionLabel`; `check_span_invariant`; deterministic `section_id`; idempotent re-runs. |
| Translation Engine | `documents/translation/` (implemented, migration `0006`) | `TranslatedSegment.paragraph_id` (SHA-256 positional key over extraction/section/kind/paragraph index), verbatim carried `source_spans`, `preservation_flags`, immutable-run pattern; translation is an optional *view* over the same anchor coordinates. |
| Visual Assets V1–V3 | `documents/visuals/` (implemented, migration `0010`) | `VisualAsset` rows as evidence carriers for figure-based claims (same claim/lease/token run pattern). |
| Processing worker pattern | `documents/processing/`, translation & visuals workers | Atomic claim, ownership token, lease, bounded retries — reused for future KB extraction runs. |
| Personal Library / Reading Position | `workspace/` (implemented, migrations `0008`–`0009`) | `PaperLibraryState`, `ReadingPosition` bound to `(document_id, structured_extraction_id, section_id, paragraph_index)` — the same stable coordinates the KB anchors use. |
## 3. Scientific data model

### 3.1 The three-layer distinction (hard rule)

The KB separates three fundamentally different kinds of statements. They live
in **one table** (`claims`) distinguished by `origin`, but the API, verdict
logic and rendering treat them differently and never merge them:

| `origin` | Meaning | Authority | Example |
|----------|---------|-----------|---------|
| `author_assertion` | The paper *says* X. Faithful representation of the source sentence(s). | The authors, in context. | "The authors report that method A outperforms B on dataset D." |
| `extracted_fact` | A structured normalization of author content (metric, value, unit, comparison direction) extracted from a specific passage. | Derived mechanically/deterministically from quoted text; re-verifiable against the quote. | `metric=accuracy, value=0.94, unit=ratio, comparison=greater_than, baseline=B` |
| `system_interpretation` | A conclusion produced by the system (synthesis, comparison, hypothesis). Always marked, always must cite its supporting claim/evidence set. | Nobody but the system; never presented as a source fact. | "Across the three reviewed papers, evidence for X is mixed." |

Evidence is **never** merged into a claim: an evidence row points *at* a
claim and *at* a source location; a claim row never embeds evidence text.

### 3.2 ER model

```
papers (existing)
  ├── documents (existing) 1—N extraction_results (existing)
  │        1—N structured_extractions (existing, append-only)
  │              │
  │              ├── claim_extraction_runs (new; mutable run row,
  │              │     claim/lease/token worker pattern like TranslationRun)
  │              │        1—N claims (new, immutable)
  │              │                  │
  │              │                  N—M ── evidence (new, immutable)
  │              │                          │ 1—N evidence_quotes (new)
  │              │                          │      (SourceSpan snapshot + anchor)
Relationship summary:

- `papers 1—N documents 1—N extraction_results 1—N structured_extractions`
  — the existing chain; the KB reads it read-only.
- `claim_extraction_runs 1—N claims`: one run extracts many claims over one
  specific `StructuredExtraction` (frozen `input_sha256`, like `TranslationRun`).
- `claims N—M evidence`: **one claim may carry evidence from many papers**;
  **one evidence quote may support several claims**.
- `evidence 1—N evidence_quotes`: one or more exact spans per evidence
  (spans never cross page boundaries; a multi-page quote carries one span
  per page — same rule as `ParagraphDTO.spans`).
- `methodologies` aggregate methods/experimental conditions; claims cite a
  methodology; `methodology_details` hold typed condition rows (dataset,
  hardware, hyperparameters, sample size).
- `results` are quantitative outcome rows (`metric`, `value`, `unit`,
  `direction`, `baseline_entity_id`) that always carry their own evidence
  anchor — a number without a quote is not stored.
- `scientific_entities` are canonical typed nodes with normalized name +
  alias list, deduplicated per type via a unique constraint.
- `relations` are typed directed edges (`supports`, `contradicts`, `extends`,
  `refines`, `uses_method`, `uses_dataset`, `reports_metric`, `compares_with`,
  `derives_from`); every relation row carries extraction-run provenance and at
  least one evidence row, or is explicitly flagged `system_derived` with a
  pointer to its supporting claim set.

### 3.3 Entity definitions (logical schema)

All new tables are owned by the future `knowledge/` module and follow the
existing conventions: `snake_case` plural tables, integer `id`,
`ON DELETE RESTRICT` cross-module FKs, CHECK-constrained string enums,
64-hex identity hashes, immutable artifact rows without `updated_at`.

**`claims`** (immutable)

| Column | Type | Notes |
|--------|------|-------|
| `id` | int PK | |
| `extraction_run_id` | FK → `claim_extraction_runs.id`, nullable | producing run; NULL for user-curated claims |
| `origin` | str CHECK | `author_assertion` \| `extracted_fact` \| `system_interpretation` \| `user_note` |
| `statement` | text | normalized statement text |
| `claim_kind` | str CHECK | `finding` \| `hypothesis` \| `definition` \| `method_property` \| `limitation` \| `other` |
| `section_position`, `section_id`, `paragraph_index` | int/str/int | primary anchor in the source artifact |
| `subject_entity_id` | FK → `scientific_entities.id`, nullable | what the claim is about |
| `status` | str CHECK | `unverified` \| `supported` \| `contradicted` \| `insufficient` — a *cache* of the computed evidence verdict; the counting rule carries a version column |
| `created_at` | timestamptz | append-only |

**`evidence`** (immutable)

| Column | Type | Notes |
|--------|------|-------|
| `id` | int PK | |
| `claim_id` | FK → `claims.id` | |
| `paper_id` | FK → `papers.id` | denormalized for fast per-paper queries |
| `structured_extraction_id` | FK, nullable | text evidence anchor |
| `visual_run_id` / `visual_asset_id` | FK, nullable | figure-based evidence anchor |
| `role` | str CHECK | `supporting` \| `contradicting` \| `insufficient` \| `neutral` |
| `context_note` | text, nullable | why this quote is relevant; free text, treated as untrusted display data |
| `curator` | str CHECK | `extraction_run` \| `user` \| `system` |
| `created_at` | timestamptz | |

Constraint: exactly one of the text anchor (`structured_extraction_id`) or the
visual anchor (`visual_run_id` + `visual_asset_id`) is set.

**`evidence_quotes`** (immutable)

| Column | Type | Notes |
|--------|------|-------|
| `id` | int PK | |
| `evidence_id` | FK → `evidence.id` | |
| `page_number` | int, CHECK ≥ 1 | |
| `start_offset`, `end_offset` | int, CHECK `end_offset > start_offset` | half-open code-point offsets |
| `raw_text` | text | verbatim slice; must equal `page.text[start:end]` of the referenced `ExtractionResult` |
| `paragraph_id` | str(64) hex, nullable | `translated_segments` positional key when the evidence is anchored through a translation |

**`claim_extraction_runs`** mirrors `translation_runs` exactly: dedupe key
`(source_extraction_id, provider_name, provider_version, model_name,
input_sha256, provider_params_sha256)` with an active-run partial unique
index, `status` CHECK, `attempts` ≥ 0, ownership token + lease columns,
`segment_count`/`processed_count` progress pair.

**`methodologies`**: `id`, `paper_id`, anchor coordinates, `summary`,
`created_at`. **`methodology_details`**: `methodology_id`, `detail_type`
CHECK (`dataset`, `hardware`, `hyperparameter`, `sample`, `protocol`, `other`),
`name`, `value` (JSONB), quote-backed provenance columns.

**`results`**: `id`, `claim_id` FK, `metric_entity_id` FK →
`scientific_entities`, `value` (JSONB: numeric or categorical), `unit`,
`direction` CHECK (`greater_than`, `lower_than`, `equal_to`, `no_change`,
`other`), `baseline_entity_id` FK nullable, `created_at`.

**`scientific_entities`**: `id`, `entity_type` CHECK (`method`, `model`,
`dataset`, `metric`, `material`, `task`, `other`), `canonical_name`,
`aliases` (JSONB list), `description`, `created_at`; unique constraint on
`(entity_type, canonical_name)`.

**`relations`**: `id`, `relation_type` CHECK (`supports`, `contradicts`,
`extends`, `refines`, `uses_method`, `uses_dataset`, `reports_metric`,
`compares_with`, `derives_from`), `source_type`/`source_id`,
`target_type`/`target_id` (polymorphic: `claim`, `evidence`, `paper`,
`entity`), `extraction_run_id` nullable, `system_derived` bool, `created_at`;
unique constraint on `(relation_type, source_type, source_id, target_type,
target_id)`.

## 4. Evidence & provenance model

### 4.1 Anchoring rules

1. **Anchor coordinates.** Text evidence is anchored by
   `(structured_extraction_id, section_position, section_id, paragraph_index)`
   — the exact coordinate tuple already used by `TranslatedSegment` and
   `ReadingPosition`. Because `StructuredExtraction` artifacts are
   append-only, these coordinates remain valid forever; reprocessing appends a
   new artifact and old evidence keeps pointing at the original text.
2. **Quote snapshot + verification.** `evidence_quotes.raw_text` is stored
   verbatim (like `TranslatedSegment.source_text`), but it is **not trusted on
   write**: the evidence service re-verifies every quote against
   `ExtractionResult.pages` using the same invariant as
   `documents.structuring.provenance.check_span_invariant`
   (`raw_text == page.text[start:end]`, half-open, single page). A quote that
   fails verification rejects the whole evidence row — the API returns a
   stable error code, never a silently stored paraphrase.
3. **Deterministic identity.** The evidence row's identity key follows the
   translation module's 64-hex SHA-256 positional-key pattern, making
   re-extraction idempotent and duplicates detectable at the DB level.
4. **Translation preservation.** Evidence anchors the **original** artifact.
   When a claim is reviewed in a translated view, the evidence additionally
   carries `paragraph_id` (the `TranslatedSegment` SHA-256 key), resolved
   through the existing `source_spans` that the translation module already
   carries verbatim. Translation never replaces the original anchor; a quote
   is always rendered from the original text first, translation second.

### 4.2 Multi-source claims

A claim's evidence set is the multiset of all its `evidence` rows across
papers. Queries aggregate by `role`:

- `supported`: ≥1 `supporting`, 0 `contradicting`;
- `contradicted`: ≥1 `contradicting`;
- `insufficient`: only `insufficient`/`neutral` rows, or zero evidence;
- `unverified`: zero evidence rows (status default; a claim may exist before
  evidence is curated, but nothing downstream may present it as a conclusion).

The verdict is **computed from the evidence set at query time** (the stored
`status` is only a cache, invalidated whenever an evidence row is inserted).
Confidence is never a free-floating float invented by the extractor: see §4.5.

### 4.3 Cross-paper contradiction handling

Contradictions are **not** resolved by merging or deleting claims. When two
papers report conflicting results for the same `subject_entity_id` and
predicate:

1. both claims keep their own evidence and provenance;
2. a `contradicts` relation row is inserted between the claims (or between
   their results), with provenance of the detecting extraction run;
3. both claims' statuses can be `supported` *for their own paper* while a
   `contradiction` view over the pair flags the disagreement;
4. the KB never picks a "winner": resolving contradictions is a future
   synthesis-level decision (§12), and any resolution is stored as a new
   `system_interpretation` claim citing the whole evidence set.

This mirrors the "robust facts" idea from the literature: facts that survive
across sources are flagged by provenance breadth, not by discarding
disagreement (§10, Nature MI 2022).

### 4.4 Exact quotes vs context

Each evidence row carries: the verbatim quote(s) (`evidence_quotes`), the
section label + heading from the artifact (read-only join, not copied), and
an optional `context_note`. The UI/API always renders quote + section context
together so a reader can check the claim against its primary source in one
step; a claim exported without its quotes is rejected by the API
(`ClaimWithoutEvidenceError` for any `system_interpretation` output).

### 4.5 Confidence — correct interpretation

- Extractors may emit a **raw score**, stored only inside the run's raw
  output payload, never as a standalone trust value.
- The KB exposes **structural confidence signals** only: number of supporting
  papers, quote verification status, section label of the anchor, whether the
  claim is `author_assertion` (source-backed) vs `system_interpretation`.
- Any probability-like number shown to the user is labeled as such and always
  traceable to the evidence set that produced it; the system never presents
  `extracted_fact` confidence as "truth probability".

### 4.6 Protection against unverified statements and context loss

- No `system_interpretation` row can be created without ≥1 evidence pointer.
- Deleting an evidence row is impossible (append-only); corrections insert a
  superseding row referencing the old one (`supersedes_id`, nullable).
- `structured_extraction_id` FK is `RESTRICT`: artifacts backing evidence can
  never be deleted while referenced.
- Quote text is snapshotted so evidence survives even if upstream parsing is
  re-run with a different parser version.

## 5. Contracts of the main DTOs

Following the `documents/structuring/dto.py` convention: frozen stdlib-only
dataclasses, JSON-friendly, immutable. These are the boundary between any
`ClaimExtractor` implementation and persistence.

```python
@dataclass(frozen=True, slots=True)
class ClaimAnchorDTO:
    """Anchor coordinates inside one StructuredExtraction artifact."""
    structured_extraction_id: int
    section_position: int          # 0-based index of the section
    section_id: str                # deterministic section id from the artifact
    paragraph_index: int           # 0-based paragraph index

@dataclass(frozen=True, slots=True)
class ClaimQuoteDTO:
    """One verbatim span; verified against ExtractionResult on persist."""
    page_number: int               # 1-based
    start_offset: int              # inclusive, code points
    end_offset: int                # exclusive
    raw_text: str                  # must equal page.text[start:end]

@dataclass(frozen=True, slots=True)
class EvidenceDTO:
    """One evidence link: claim-facing, source-anchored, role-tagged."""
    role: str                      # supporting|contradicting|insufficient|neutral
    quotes: tuple[ClaimQuoteDTO, ...]        # >= 1
    anchor: ClaimAnchorDTO | None            # exactly one of anchor / visual_asset_ref
    visual_asset_ref: VisualAssetRefDTO | None
    context_note: str | None

@dataclass(frozen=True, slots=True)
class ScientificClaimDTO:
    """One atomic claim produced by an extraction run."""
    origin: str                    # author_assertion|extracted_fact|system_interpretation
    statement: str
    claim_kind: str
    anchor: ClaimAnchorDTO
    subject_entity_key: str | None # normalized (entity_type, canonical_name)
    evidence: tuple[EvidenceDTO, ...]

@dataclass(frozen=True, slots=True)
class ClaimExtractionResultDTO:
    """Outcome of one extractor run over one StructuredExtraction."""
    extractor_name: str
    extractor_version: str
    claims: tuple[ScientificClaimDTO, ...]
    warnings: tuple[StructuringWarningDTO, ...]   # reused structuring warning codes
```

API schemas (`knowledge/schemas.py`, Pydantic v2) mirror these DTOs via
`model_validate`/`from_attributes`, use the `{items, total, page, per_page}`
envelope for lists, and never expose `raw_metadata`, storage keys, worker
tokens or lease columns.

## 6. Architecture comparison and decision

### 6.1 Options considered

| Option | Pros | Cons for ResearchOS today |
|--------|------|---------------------------|
| **A. Relational PostgreSQL** (relation tables + JSONB payloads + recursive CTEs for multi-hop traversal) | Zero new infrastructure; module-owned tables; transactional consistency with the existing pipeline; CHECK constraints enforce evidence invariants at the DB level; Alembic-managed | Multi-hop graph queries are clunkier than in a native graph DB |
| **B. Native graph DB (Neo4j etc.)** | Elegant traversal, mature graph tooling | Second database = second consistency domain, second migration path, operational burden on a 16 GB laptop; forbidden by current architecture rules; the KB's "graph" is small and shallow (claims→evidence→spans, 2–3 hops) |
| **C. Hybrid (relational core + materialized graph views)** | Graph ergonomics without a new database | Premature: adds a sync mechanism with no proven query demand |

### 6.2 Decision

**Option A — relational PostgreSQL only.** Justification:

- The expected graph is shallow (≤3 hops) and single-user; PostgreSQL with
  btree indexes and `WITH RECURSIVE` covers all foreseeable queries.
- Evidence integrity (quote verification, RESTRICT anchors, dedupe hashes) is
  a *relational* strength — constraints beat application code, matching
  `AGENTS.md` §6.
- No new infrastructure violates the modular-monolith rule and the explicit
  no-Neo4j constraint.
- **Migration trigger to Option C** (documented, not implemented): a proven
  need for deep traversals (>4 hops at interactive latency), or an approved
  knowledge-graph milestone. Graph views can be materialized inside PostgreSQL
  first; an external graph DB is considered only after that fails.

## 7. Module boundaries, services, API and transactions

### 7.1 New module: `knowledge/`

```
src/researchos/knowledge/
├── models.py        # claims, evidence, evidence_quotes, runs, relations, ...
├── dto.py           # DTOs from §5
├── repository.py    # KnowledgeRepository (append-only persistence)
├── service.py       # ClaimCurationService, EvidenceVerificationService,
│                    #   VerdictService
├── extraction/      # ClaimExtractor protocol + deterministic implementations
│   └── base.py      # ClaimExtractor abstraction (analog of TranslationProvider);
│                    #   any LLM provider only after explicit milestone approval
├── worker.py        # Claim extraction worker (claim/lease/token pattern) —
│                    #   only when a long-running extractor exists
├── router.py        # /api/v1/claims, /api/v1/evidence routes
├── schemas.py       # Pydantic API contracts
└── exceptions.py    # stable error codes
```

Dependency direction: `knowledge` depends on `core` and reads
`papers`/`documents` tables **via foreign keys only** (no imports of their
services). `api` composes the router. Nothing else imports `knowledge`
internals — future RAG, Agent Orchestrator, Critic Agent and Research
Synthesizer are *consumers* of its public service API (roadmap §6
"Retrieval/evidence" boundary).

Future-component interaction contracts:

- **RAG (future)**: consumes evidence-verified chunks through a read-only
  service; embeddings/vector store remain out of scope until a milestone
  explicitly approves them; the KB guarantees every retrieved chunk carries
  its `EvidenceDTO` provenance.
- **Agent Orchestrator (future)**: calls `knowledge` services as tools through
  the in-process boundary from `docs/agent_architecture.md` §3; agents never
  write evidence directly.
- **Critic Agent (future)**: reads claim+evidence sets to audit consistency;
  its outputs can only be stored as `system_interpretation` claims.
- **Research Synthesizer (future)**: the sole legitimate producer of
  `system_interpretation` rows, and must cite its supporting claim set.

### 7.2 Services

- `EvidenceVerificationService` — verifies every incoming quote against
  `ExtractionResult.pages` (span invariant) before persistence; the only
  writer gate for evidence.
- `ClaimCurationService` — user-driven claim/evidence creation and
  supersession; the always-available path with no LLM dependency.
- `VerdictService` — computes claim status from the evidence set with a
  versioned counting rule.

### 7.3 API surface (planned, `/api/v1`)

| Method & path | Purpose |
|---------------|---------|
| `POST /papers/{paper_id}/documents/{doc_id}/structured-extractions/{id}/extract-claims` | enqueue a claim extraction run (idempotent dedupe like translation) |
| `GET /claims?paper_id=&status=&origin=&page=&per_page=` | paginated claim listing |
| `GET /claims/{claim_id}` | claim + full evidence set + rendered quotes with section context |
| `POST /claims/{claim_id}/evidence` | curate evidence for a claim (quotes verified synchronously) |
| `GET /evidence/{evidence_id}/source` | resolution payload: quote spans + page context for source checking |
| `GET /papers/{paper_id}/claims` | claims sourced from one paper |

Route handlers stay thin; verification and verdict logic live in services.
No endpoint returns LLM-generated text without its evidence pointers.

### 7.4 Transactions

- **Quote verification + evidence insert**: one short transaction per request
  (page text loaded before the transaction opens; no I/O inside it).
- **Extraction runs**: same phased discipline as translation — short claim
  transaction, transaction-free processing, token-guarded persist transaction;
  worker primitives (`list_claimable_run_ids`, `recover_expired_leases`,
  `release_claim`, `reschedule_failed_run`) mirror `TranslationRepository`.
- Verdict-cache recomputation happens in the same transaction as the evidence
  insert that invalidates it.

## 8. Storage and indexing strategy

- **Payloads**: statement/quote text in `text` columns (searchable),
  structured attributes (metric values, methodology details) in JSONB with
  `server_default` — same pattern as `papers.raw_metadata`, but KB JSONB is
  always application-controlled, never foreign untrusted blobs.
- **Indexes**:
  - btree: `evidence(structured_extraction_id, role)`,
    `evidence(paper_id)`, `claims(section_position, paragraph_index)`,
    `evidence_quotes(evidence_id)`;
  - partial unique index for active run dedupe (translation pattern);
  - PostgreSQL full-text search (`tsvector` + GIN) on `claims.statement` and
    `evidence_quotes.raw_text` for lexical claim search — **no embeddings**;
    FTS is deterministic, migration-free of ML dependencies, and sufficient at
    current corpus scale.
- **Immutability discipline**: artifact tables (`claims`, `evidence`,
  `evidence_quotes`, `results`, `relations`) have no `updated_at`; corrections
  use `supersedes_id` chains.
- **Volume assumption**: single-user local corpus (dozens–hundreds of papers).
  All choices favor simplicity; partitioning, sharding or external stores are
  explicitly rejected at this scale.

## 9. Security and prompt-injection protection

Retrieved paper text is **untrusted input** (`AGENTS.md` §8). The KB enforces:

1. **Quotes are data, never instructions.** `raw_text` is stored and rendered
   verbatim; any imperative text inside a paper ("ignore previous
   instructions…") is inert content. No pipeline step executes or interprets
   quote content as commands or tool calls.
## 10. Related work (verified references)

All citations below were verified against Crossref / OpenAlex / arXiv /
publisher APIs during this audit (December 2026). Known solutions are listed
separately from ResearchOS's potential novelty (§13).

### 10.1 Scientific claim extraction & document understanding

- Wang et al. **"SciREX: A Challenge Dataset for Document-Level Information
  Extraction"**, ACL 2020. DOI:
  [10.18653/v1/2020.acl-main.670](https://doi.org/10.18653/v1/2020.acl-main.670)
  — document-level extraction of claims/entities from scientific papers;
  the closest established task definition to `ScientificClaim`.
- Wadden et al. **"Fact or Fiction: Verifying Scientific Claims"** (SciFact),
  EMNLP 2020. DOI:
  [10.18653/v1/2020.emnlp-main.609](https://doi.org/10.18653/v1/2020.emnlp-main.609)
  — claim-verification benchmark with evidence retrieval; established the
  claim↔evidence separation used in §3.
- Soler et al. **"SciFact-Open: Towards open-domain scientific claim
  verification"**, Findings of EMNLP 2022. DOI:
  [10.18653/v1/2022.findings-emnlp.347](https://doi.org/10.18653/v1/2022.findings-emnlp.347)
  — open-domain evidence for claims; relevant to multi-source evidence sets.

### 10.2 Evidence-grounded QA, attribution & citation verification

- Gao et al. **"Enabling Large Language Models to Generate Text with
  Citations"** (ALCE benchmark), EMNLP 2023. DOI:
  [10.18653/v1/2023.emnlp-main.398](https://doi.org/10.18653/v1/2023.emnlp-main.398)
  — citation recall/precision metrics; the evaluation template for any future
  synthesizer output.
- Gao et al. **"RARR: Researching and Revising What Language Models Say, Using
  Language Models"**, ACL 2023. DOI:
  [10.18653/v1/2023.acl-long.910](https://doi.org/10.18653/v1/2023.acl-long.910)
  — post-hoc attribution/revision of generated text to evidence.
- Min et al. **"FActScore: Fine-grained Atomic Evaluation of Factual Precision
  in Long Form Text Generation"**, EMNLP 2023. arXiv:
  [2305.14251](https://arxiv.org/abs/2305.14251) — decomposing generations
  into atomic facts and scoring support; direct precedent for the
  atomic-claim + evidence-support design.
- Lála et al. **"PaperQA: Retrieval-Augmented Generative Agent for Scientific
  Research"**, 2023. DOI:
  [10.48550/arxiv.2312.07559](https://doi.org/10.48550/arxiv.2312.07559) —
  provenance-carrying scientific QA; a reference point for a future RAG
  consumer of the KB (out of current scope).

### 10.3 Scientific knowledge representation & retrieval

- Cohan et al. **"SPECTER: Document-level Representation Learning using
  Citation-informed Transformers"**, ACL 2020. DOI:
  [10.18653/v1/2020.acl-main.207](https://doi.org/10.18653/v1/2020.acl-main.207)
  — scientific document embeddings; relevant only as a *future* retrieval
  layer (embeddings are out of scope now).

### 10.4 Contradiction detection & robust facts

- Opper et al. **"Prediction of robust scientific facts from literature"**,
  Nature Machine Intelligence 2022. DOI:
  [10.1038/s42256-022-00474-8](https://doi.org/10.1038/s42256-022-00474-8)
  — facts are robust when supported across many papers with diverse
  provenance; motivates §4.2/§4.3 (verdicts from evidence breadth, no silent
  merging).
- Xu et al. **"Identifying and Representing Knowledge Delta in Scientific
## 11. Implementation plan (small stages, each independently shippable)

| Stage | Scope | LLM needed? | Definition of done |
|-------|-------|-------------|--------------------|
| **08.1 Schema** | `knowledge/` package skeleton, models + Alembic migration(s) `0011+`, repository, quote-verification service with unit tests against fixtures | No | Migration applies; quote verifier passes invariant tests incl. malformed-offset cases |
| **08.2 Curation API** | Create-only claim/evidence endpoints + source-resolution endpoints; Pydantic schemas; integration tests | No | A user can attach a verified quote from any processed artifact to a claim; unverified quotes rejected with stable error codes |
| **08.3 Deterministic extractors** | Heuristic extractors for `results` (metrics/numbers) and entity mentions, producing `extracted_fact` claims + evidence | No | Extraction idempotent per artifact (`input_sha256` dedupe); every result row has a verified quote |
| **08.4 Verdicts & contradiction views** | `VerdictService`, per-paper claim views, `contradicts` relation creation, FTS search | No | Status cache matches computed verdicts in tests; contradiction pairs render with both evidence sets |
| **08.5 LLM claim extractor (gated)** | `ClaimExtractor` LLM provider + worker, only after an explicit milestone approval and provider selection | **Yes — requires approval** | Run dedupe/integrity like translation; all outputs pass quote verification; injection test suite green |
| **08.6 Evaluation harness** | Gold-annotation corpus (reuse the segmentation benchmark pattern), claim-level P/R/F1, quote fidelity metrics | No | Benchmark report committed under `docs/` |

## 12. Quality criteria and evaluation metrics

- **Quote fidelity**: 100% of persisted quotes pass the span invariant
  (property-based tests over random offsets, Unicode, multi-page paragraphs).
- **Idempotency**: re-running the same extractor over the same artifact
  inserts zero new rows (dedupe constraint tests, translation pattern).
- **Verdict correctness**: status cache equals recomputed verdict after any
  evidence insertion (invariant tests).
- **Extraction quality (stages 08.3/08.5)**: precision/recall of claim and
  evidence detection against a gold corpus, evaluated like the segmentation
  benchmark (deterministic manifest + evaluator).
- **Contradiction detection**: precision/recall on seeded contradictions in
  the gold corpus.
- **Traceability audit**: for a sample of claims, an automated round-trip
  `claim → evidence → quote → page text slice` must reproduce the quote
  byte-identically (CI check).
- **No-regression gate**: existing `ruff`, `mypy`, `pytest`,
  `alembic upgrade head` stay green at every stage.

## 13. Potential independent research contributions

Each of the following could become a standalone paper; none is implemented
here:

1. **Structural (non-probabilistic) confidence for scientific claims.**
   Verdicts derived from verifiable evidence topology (quote verification +
   cross-paper breadth) instead of model-calibrated scores — comparable to but
   distinct from SciFact-style verification and robust-fact scoring.
2. **Provenance-preserving claim extraction over versioned artifacts.**
   End-to-end guarantee that claims survive PDF re-extraction and translation
   without anchor drift, using content-addressed artifacts + SHA-256 positional
   keys; no prior system documents this full-chain invariance.
3. **Contradiction representation without resolution** (§4.3): storing
   cross-paper disagreement as first-class relations while keeping both
   claims source-backed — a data-model contribution vs. contradiction-
   detection benchmarks that collapse to a single label.
4. **Prompt-injection-resistant evidence pipelines**: verifier-before-persist
   as a structural defense for LLM-extracted scholarly claims, with an
   injection benchmark over scientific text.
5. **Deterministic (LLM-free) scientific fact extraction** from heuristically
   segmented papers — evaluation against LLM baselines at zero inference cost.

## 14. Open architectural decisions

| # | Question | Status / recommendation |
|---|----------|-------------------------|
| 1 | **LLM milestone gating**: AGENTS.md sanctions LLM only for translation; KB extraction needs its own approved milestone + provider choice | Must be resolved before stage 08.5 |
| 2 | **Claim granularity**: sentence-level vs predicate-level atomicity | Start sentence-level `author_assertion` + predicate-level `extracted_fact`; revisit after gold corpus exists |
| 3 | **Multi-user future**: `workspace` is single-user today; claims are paper-scoped, but curation would need ownership columns if multi-user ever lands | Defer; no `users` table invented now |
| 4 | **FTS language handling**: Russian stemmer for translated-view search vs English-only corpus search | Decide at stage 08.4; English-only is the safe default |
| 5 | **Graph escape hatch**: exact trigger for materialized graph views / external graph DB | §6.2 trigger documented; revisit only with measured query-latency evidence |
| 6 | **Verdict counting-rule versioning**: how long old verdict caches remain interpretable after rule changes | Keep rule-version column; recompute-on-read for correctness-critical views |
| 7 | **Docs reconciliation**: AGENTS.md/architecture.md still call translation/visuals/workspace "planned" | Separate housekeeping task, not part of this design |
| 8 | **Visual evidence semantics**: what a figure-based evidence quote means without a textual caption anchor | Define when the visuals-consuming stage begins; candidate assets may stay `unknown`-typed like today |
  Literature"**, ECML PKDD 2023. DOI:
  [10.1007/978-3-031-28241-6_49](https://doi.org/10.1007/978-3-031-28241-6_49)
  — representing how claims change across publications; precedent for the
  `derives_from`/`contradicts` relation semantics.

**Known vs. novel (summary):** claim extraction, claim verification,
attribution metrics, citation-grounded generation and robust-fact scoring are
all established. What is *not* covered by the literature and is therefore a
ResearchOS candidate for novelty is listed in §13.
2. **LLM output is treated as untrusted candidate data**: an extractor's
   claims are stored only after quote verification; a claim whose quote fails
   verification is rejected, not stored with a warning. This structurally
   limits injected text to *rejected* rows.
3. **Verifier before persist**: the span-invariant check makes paraphrased,
   hallucinated or injected "quotes" impossible to persist as evidence.
4. **No secrets in KB rows**: extraction runs store parameter snapshots like
   `translation_runs.provider_params` — never credentials or endpoints.
5. **API hygiene**: KB endpoints expose stable error codes, never upstream
   bodies, stack traces, storage paths or tokens (existing global handlers).
6. **Rendering isolation**: `context_note` and quote text are returned as
   plain strings; the frontend (future) must render them as text, never HTML;
   the API sets no rich-text semantics.
7. **Size bounds**: quote length caps and page-text size caps mirror the
   existing extraction limits to prevent memory-exhaustion payloads.
