# ResearchOS — Unified Scientific Reader: Architecture Audit & Design Contract

> **Task:** 07.7.0. **Status:** audit + design only. No code, API, DB, migration,
> dependency, configuration or UI was changed by this task.
> **Scope discipline:** this document does not restate existing design contracts.
> It references them and records discrepancies:
> - `docs/architecture.md` §7, `docs/api_design.md` §11–12 — Translation Engine;
> - `docs/translation_design.md` — EN→RU translation contract;
> - `docs/visual_assets_design.md` — Visual Assets V1–V8;
> - `docs/desktop_productization_design.md` — desktop/supervisor/packaging;
> - `docs/ux_ui_audit.md` — Reader UX audit;
> - `docs/development_roadmap.md` — milestone sequencing.

---

## 1. Current state (verified audit)

Audited at commit `8aa3aa9` ("hot fix", branch `main`, clean working tree).
Every statement below was checked against the actual source, not against docs.

### 1.1 Implemented pipeline

```
upload / open-access fetch
  → DocumentProcessingWorker (claim/lease/retry)
      → PypdfExtractor (pypdf)  → extraction_results.pages[]   (text only)
      → HeuristicSegmenter      → structured_extractions JSON  (sections/paragraphs)
  → TranslationWorker           → translation_runs + translated_segments
  → VisualExtractionWorker      → visual_extraction_runs + visual_assets
      ├─ V2 embedded raster (pypdf, NO placement/bbox)
      └─ V3 geometric regions (pdfplumber, EXACT bbox in D12 coordinate system)
  → Frontend Reader (React + Tauri WebView)
      ├─ TOC, original/translation/parallel modes
      ├─ VisualAssetsPanel (V7, frontend)
      └─ reading position persistence (workspace API, per paper)
```
### 1.2 Existing contracts and their hard constraints

| Contract | File | Constraint that the Reader must respect |
|---|---|---|
| `SourceSpan` | `src/researchos/documents/structuring/dto.py` | Offsets are code-point indices into the **exact `page.text` produced by pypdf**; half-open `[start, end)`; never crosses a page boundary; `raw_text == page.text[start:end]` (verified by `provenance.check_span_invariant`). Any new geometry layer must NOT assume offsets are compatible with another parser's text. |
| `ExtractedDocumentDTO` | `src/researchos/documents/extraction/dto.py` | Parser contract: page numbers 1-based, no page dropped, closed warning-code vocabulary (`page_empty`, `page_no_text`, `page_extraction_failed`, `metadata_missing`). |
| `StructuredDocumentDTO` | `src/researchos/documents/structuring/dto.py` | Sections carry `heading_level`, deterministic `section_id`, `SectionLabel` + classification evidence. Paragraph text is verbatim (lines joined with `\n`, no normalization). Warnings include `reading_order_uncertain` — the segmenter itself flags unreliable multi-column order. |
| Translation identity | `src/researchos/documents/translation/dto.py` | `paragraph_id` = SHA-256 over `{source_extraction_id, section_id, kind, paragraph_index}` — positional, text-independent. Segment kinds are exactly `heading`/`paragraph` (`SEGMENT_KINDS`, DB CHECK constraint). Captions/figures/tables are **not** translatable units today. |
| Translation run | `src/researchos/documents/translation/models.py` | Dedupe partial unique index on active runs; run lifecycle `pending→processing→completed/failed`; segments are append-only and immutable. |
| Visual bbox | `src/researchos/documents/visuals/dto.py` + design §16.3 | V3 `RegionCandidate.bbox` is pdfplumber-native (points, top-left origin, post-crop, post-rotation) — the fixed public coordinate contract D12. V2 rasters have **no placement information at all** and must never be presented as placed figures. |
| Workers | `main.py` lifespan | Three independent workers, each default-off via settings (`WORKER_ENABLED`, `TRANSLATION_WORKER_ENABLED`, `VISUAL_WORKER_ENABLED`); one loop per app instance; graceful drain on shutdown. |
### 1.3 Reader, TOC and reading position (frontend)

- `frontend/src/features/reader/readerModel.ts`: `ReaderMode = 'original' | 'translation' | 'parallel'`; `buildToc` from the structured artifact; `segmentKey(sectionId, kind, paragraphIndex)`; `positionKey`/`resolvePositionFromScroll` for scroll-anchored positions.
- `ReaderPage.tsx`: TOC sidebar, translation enqueue + segment polling hooks (`useEnqueueTranslation`, `useReaderTranslationRuns`, `useAllTranslationSegments`), persisted reading position with debounced save (Task 07.3-T2), `VisualAssetsPanel` (V2/V3 launch buttons + galleries of the newest completed run).
- Reading position is stored **per paper** via the workspace API and anchored by `segmentKey` — positional keys of the structured artifact, not stable block IDs of a presentation model.
- Rendering is **text-only**: the Reader renders reconstructed structured text, not the original PDF layout. There is no way to jump to the original PDF page from the Reader.

### 1.4 Visual Assets V2/V3/V6/V7

- **V2** (implemented): embedded raster extraction via pypdf — discovery-level only, no bbox, dedupe by XObject identity when known.
- **V3** (implemented): geometric region detection + rendering via pdfplumber (detection) and pypdfium2 (rendering); candidates are explicitly *not* figure assertions; exact bboxes persisted.
- **V6** (implemented): persistent `VisualExtractionWorker` + REST API under `/api/v1/documents/.../visual-assets` (enqueue, runs, assets, asset content).
- **V7** (implemented, frontend only): `VisualAssetsPanel` inside the Reader — launch buttons and galleries. **Assets are shown in a separate panel, not inline in the article flow**, and there is no caption/figure/mention association.
- **V4 (captioning), V5 (tables), V8 (benchmark)** remain planned, not implemented.

### 1.5 Tauri packaging and resource constraints

- Backend is bundled as a PyInstaller sidecar (`scripts/build_backend_sidecar.ps1`, `freeze_entry.py`); the sidecar bundle already ships `pypdf`, `pdfplumber` (+ pdfminer.six), `pypdfium2_raw/pdfium.dll`, `Pillow`, SQLAlchemy/asyncpg. Packaging of these libraries on Windows is therefore already proven.
- `supervisor.rs` spawns the sidecar with: embedded PostgreSQL (or external `DATABASE_URL`), loopback port, per-run bearer token, `ROS_SHUTDOWN_FILE` graceful shutdown, orphan guard, and **forces `WORKER_ENABLED=true`, `TRANSLATION_WORKER_ENABLED=true`, `VISUAL_WORKER_ENABLED=true`** for the desktop build.
- Hardware envelope: Ryzen 5 7430, 16 GB RAM, no GPU. All workers are sequential/single-loop; any new processing stage must stay CPU-light, bounded in memory (per-page streaming, no whole-document rasters in RAM), and must respect the existing lease/heartbeat pattern so a crash is recoverable.
### 1.6 Why translation does not work — verified root causes

This was checked directly, not assumed.

1. **Provider configuration is absent in the dev environment.** In the local `.env`, every `TRANSLATION_PROVIDER_*` line is commented out (`# TRANSLATION_PROVIDER_BASE_URL=…`, `# TRANSLATION_PROVIDER_API_KEY=`, `# TRANSLATION_PROVIDER_MODEL=`). `OpenAICompatibleTranslationProvider` raises `ProviderConfigurationError("translation provider base_url is missing (TRANSLATION_PROVIDER_BASE_URL)")` when it resolves config, and settings default all three fields to `None`.
2. **The translation worker is disabled in the dev environment.** `.env` sets `TRANSLATION_WORKER_ENABLED=false`, and the code default is `False`. Enqueued runs therefore stay `pending` forever — nothing ever claims them. This is an *independent* blocker: fixing only the provider keys leaves runs unprocessed.
3. **Desktop build has the same gap in a different form.** The supervisor always enables the translation worker, but forwards `TRANSLATION_PROVIDER_BASE_URL/API_KEY/MODEL` only when present in `<app-data>\runtime-config.json` (`SupervisorConfig`, `load_supervisor_config`). That file does not exist by default, and **there is no UI for it**: `SettingsPage.tsx` contains no translation/provider/worker fields. Result: a packaged app without a hand-edited JSON file always hits `ProviderConfigurationError`.
4. **Failure surfacing is indirect.** `POST …/translate` only snapshots the provider generation identity and enqueues; it succeeds even when the provider is unconfigured. The error materializes later as a `failed` run (after `TRANSLATION_WORKER_MAX_ATTEMPTS` attempts, if the worker is running) with the provider error code on the run row. The Reader surfaces run status, but an enqueue-time "you have not configured a provider" signal does not exist. This is why the failure looks like "translation silently does nothing".
5. **The API/provider/worker code itself is not the problem.** Unit and integration tests for provider config resolution, key-leak safety, run lifecycle and the E2E translation pipeline exist and are exercised with a fake provider (`tests/integration/test_translation_pipeline.py`). There is no evidence of an API-layer defect.

**Minimal unblock (configuration only, not implemented here):** set the three `TRANSLATION_PROVIDER_*` values and `TRANSLATION_WORKER_ENABLED=true` in `.env` for dev; for desktop, write `runtime-config.json` with the provider fields. A durable fix (enqueue-time config validation + settings UI) belongs to the roadmap (§8, R0).

### 1.7 Documentation discrepancies found during the audit

- `docs/translation_design.md` header still says *"Design only. No code, migration, model or dependency exists"* — the module is fully implemented. The header is stale.
- `docs/visual_assets_design.md` lists V7 (Reader integration) as *"planned and not implemented"*, while `README.md` documents Task 07.4-V7 as implemented (frontend). Both are half-right: backend §17 (V6) is authoritative; V7 exists only in the frontend and §13 of that doc does not describe what the frontend actually does.
- `AGENTS.md` describes the Translation Engine as the *next, not started* milestone — severely stale relative to the repository (translation, visuals, workspace, desktop app all exist). This file needs a refresh task; it was intentionally not edited here (audit-only scope).

---
## 2. Target architecture: Document Presentation Model (DPM)

### 2.1 Concept

A **Document Presentation** is a new, append-only artifact per `StructuredExtraction` (1:1 with it): a single ordered list of typed blocks that the Reader renders as the article flow. It preserves the original article's structure *and* adds the geometry the current pipeline discards.

```
DocumentPresentation (new artifact, JSONB, immutable, versioned)
  schema_version: 1
  source_extraction_id: int
  source_document_sha256: str        (content-addressed source identity)
  builder_name / builder_version     (same convention as parser/structurer names)
  page_geometry: list[PageGeometry]  (per page: width/height, rotation, cropbox — D12 system)
  blocks: list[Block]                (total order, gapless ordinals)
  associations: list[Association]    (figure↔caption↔mentions, §4)
  warnings: list[Warning]            (closed codes, additive vocabulary)
```
### 2.2 Block contract

```
Block {
  block_id: str            # 64-hex SHA-256 over immutable coordinates:
                           # {source_extraction_id, block_kind, section_id, ordinal}
                           # — same hashing discipline as translation paragraph_id
                           # (translation_design.md §4.2): positional, text-independent.
  kind: BlockKind          # heading | paragraph | figure | table | formula |
                           # caption | list | page_break  (closed enum)
  ordinal: int             # global position in the document flow (gapless, 0-based)
  section_id: str | None   # owning section (section ids reused from the artifact)
  text: str | None         # verbatim text for text blocks; null for pure figure blocks
  spans: list[SourceSpan]  # provenance into the ORIGINAL pypdf page.text — inherited
                           # verbatim from the structured artifact; never recomputed
  geometry: Geometry | None {
      page_number: int
      bbox: (x0, top, x1, bottom)   # points, top-left origin — D12 coordinate contract
      geometry_source: str          # "pdfium-textpage" | "pdfplumber-region" | "inferred"
      confidence: str               # "exact" | "aligned" | "inferred" (§3.4 honesty rule)
  }
  source_block_ref: {               # links back to legacy coordinates (migration, §7)
      kind: "heading" | "paragraph"
      paragraph_index: int          # → paragraph_id via compute_paragraph_id()
  } | None
  translation_target: bool          # true for heading/paragraph/caption/list
}
```

### 2.3 Rules

- **Stable identity:** `block_id` never depends on text; re-running the builder on the same input yields the same IDs (same guarantee class as `section_id` and `paragraph_id`).
- **Provenance is inherited, not re-derived:** blocks originating from the structured artifact copy its `SourceSpan`s unchanged, so translation identity and provenance stay valid without touching existing tables.
- **Geometry is additive and optional:** a block without reliable geometry has `geometry: null` (or `confidence: "inferred"`); the Reader must degrade gracefully to the current text flow.
- **Formulas** are inline spans inside paragraph/heading text today; in DPM they become *candidate* blocks only when a delimiter-based extractor finds a display-level formula (own line, `$$…$$`), otherwise they stay inline. No formula rendering in this milestone.
- The DPM is a **derived artifact**: the source `StructuredExtraction` and `ExtractionResult` remain the immutable ground truth; DPM rebuilds are new rows, never in-place edits.

### 2.4 Who builds it

A new `documents/presentation/` subpackage (aligns with the modular-monolith rule): `PresentationBuilder` orchestrating (a) the existing structured artifact, (b) a new geometry extractor (§3), (c) visual assets and associations (§4). Execution follows the established worker pattern (PostgreSQL-backed claim/lease, no broker) or runs synchronously inside the existing processing worker's attempt chain — decision deferred to R1 (§8, Q5).

---
## 3. PDF layout: library analysis

### 3.1 Requirements

Per-page text blocks with coordinates; line and column structure (two-column papers are the norm); low CPU/memory (16 GB, no GPU); Windows/PyInstaller-packaging proven; permissive license (product is distributed as a desktop app).

### 3.2 Candidates

| Library | License | Geometry | Speed / memory | Packaging status | Verdict |
|---|---|---|---|---|---|
| **pypdfium2** (+ bundled pdfium.dll) | Apache-2.0 (PDFium: BSD-3) | Char-level bboxes via `TextPage`; no ready blocks/columns — must be derived | Fast (C backend), low memory, streaming per page | **Already shipped** in the sidecar (`pypdfium2_raw/pdfium.dll`) | **Primary choice** for text geometry |
| **pdfplumber** (+ pdfminer.six) | MIT | Chars/words/lines/rects with coordinates | Slow (pure Python), heavy on big PDFs; per-page cost already accepted in V3 | Already shipped | Keep for ruled-line/rect work (V3 regions); do **not** extend it into the text layout path |
| **pypdf** | BSD-3 | None (`extract_text` is layout-free) | Already the text source of truth | Already shipped | Keep as the **text/provenance source**; do not add geometry to it |
| **PyMuPDF** | **AGPL-3.0** (dual commercial) | Best-in-class: blocks, columns, tables, spans | Fastest | Would add a new native dependency | **Not adopted by default** — see §3.3 |
| Docling / marker / unstructured / GROBID | mixed, many AGPL/ML stacks | Full pipeline | Heavy ML (PyTorch) | Massive bundle growth | **Out of scope**: AGENTS.md forbids ML deps; bundle would break the sidecar size/16 GB envelope |

### 3.3 PyMuPDF: separate AGPL analysis (required by the task)

PyMuPDF is licensed **AGPL-3.0** with a commercial dual license. Distributing a desktop application that bundles an AGPL library makes the whole distributed work a derivative work whose source-correspondence obligations extend to it under AGPL terms; shipping it inside a closed installer is legally untenable without either (a) purchasing a commercial license or (b) open-sourcing the backend under AGPL. Performance benefits are real but do not outweigh this for the current product posture. **Recommendation: do not adopt.** If the pypdfium2-derived layout proves insufficient on a measurable corpus (§9), revisit only as an explicit user decision with a licensing memo.

### 3.4 Column and block derivation from pypdfium2

Plan (R2): per page, collect char bboxes from `TextPage`; cluster into lines by y-overlap; derive column boundaries by a vertical-projection histogram of char x-intervals (classic two-column split; robust enough for the arXiv/OA corpus we ingest); group lines into blocks by whitespace and font-size heuristics (reuse `heading_detector`/`paragraph_splitter` logic where possible). Every derived geometry carries `confidence: "aligned"` or `"inferred"` — never `"exact"` unless it comes straight from a single source primitive.

### 3.5 The text-provenance collision (critical constraint)

`SourceSpan` offsets address **pypdf's** `page.text`. pypdfium2 produces *different* text (different segmentation, ligatures, spacing). Therefore DPM geometry **cannot** reuse pypdfium2 offsets against existing spans. Two coherent options:

- **Option A (recommended): dual-source alignment.** Text and provenance stay 100% pypdf-based (zero risk to `StructuredExtraction`, `paragraph_id`, translation). Geometry comes from pypdfium2 and is attached to pypdf blocks by a deterministic alignment pass (normalized-token matching, block-level), recorded with `geometry_source` and `confidence`. Unaligned blocks get `geometry: null`.
- **Option B: new parser version** (`pypdfium` extractor) producing its own text + exact offsets, stored as a *new* `ExtractionResult` row with a new `parser_name`. Exact geometry, but a second text source diverges from the one translation consumed; provenance for old artifacts never migrates. Higher risk, larger surface.

This is a user decision (Q2, §10) — the design recommends Option A.

---
## 4. Visual association

### 4.1 Available evidence today

- V3 `RegionCandidate`s: exact bbox, page, detection method, geometry sources.
- V2 rasters: page-level existence only, no placement.
- Structured text: paragraphs with exact pypdf offsets.
- Captions are *not* separate objects anywhere today — they live inside paragraph text.

### 4.2 Association algorithm (proposed)

For each page:

1. **Caption candidates:** lines matching `^(Figure|Fig\.|Table)\s+(\d+|[IVX]+)\b[:.\s]` (case-insensitive) — captured as `caption` blocks with the label number.
2. **Figure candidates:** V3 rendered regions on the same page; region ordinal assigned by reading order (top→bottom, left→right within column).
3. **Pairing:** a caption pairs with the region **above it in the same column** when no other region/caption intervenes and no other caption on the page claims the same label number. Label-number agreement (caption "Figure 3" ↔ third figure in document order) is used as a global consistency check.
4. **Mentions:** regex scan of paragraph text for `Fig\.?\s*(\d+)` / `Table\s+(\d+)` yields reference edges paragraph→figure.
5. **Result tiers (hard honesty rule):**
   - `confirmed` — caption label matches a uniquely identified figure and the geometric pairing agrees;
   - `candidate` — geometric proximity only, or label ambiguity (e.g. two "Figure 2" candidates, subfigure labels 2a/2b);
   - `unlinked` — everything else, including **all V2 rasters** (no placement exists).

   The API and UI must render `candidate` visually distinct and must never label a candidate as the article's figure. V3's own doctrine ("a candidate is not an assertion") is extended, not replaced.

Associations are persisted in the DPM `associations` list with `algorithm_id`, evidence spans and tier — append-only, recomputed only via a new DPM version.

---

## 5. Translation in the Reader

### 5.1 Modes

`original | translation | parallel` already exists in `readerModel.ts` and must be preserved as-is:

- **original** — DPM blocks rendered from `text` (pypdf-verbatim) + inline figures/tables;
- **translation** — block text replaced by `translated_text` when a completed run covers the block; untranslated blocks fall back to original with a per-block "not translated" marker (§5.3);
- **parallel** — original and translation stacked per block (not per document), so alignment stays local.

### 5.2 What gets translated

- Headings: already first-class (`kind='heading'`, `index=-1`) — unchanged.
- Paragraphs: unchanged (`paragraph_id` identity).
- **Captions become new translation targets** in DPM. Since `SEGMENT_KINDS` is a closed contract (`heading|paragraph` + DB CHECK), captions must NOT be smuggled into `translated_segments`; they require an additive `caption` segment kind via migration (same positional identity scheme: `compute_paragraph_id(source_extraction_id, section_id, 'caption', ordinal)`), guarded by a migration that only extends the CHECK — old rows remain valid.
- Figures/tables: never translated as text; table *content* translation is deferred to V5+ (out of this design's implementation scope).

### 5.3 Partial translation and errors

- The run-completeness contract already distinguishes `completed` runs (all segments) from in-flight ones. Reader rules:
  - Run `completed` → every covered block shows translation; missing coverage is a bug surfaced as a warning — silently showing original is forbidden;
  - Run `processing`/`pending` → per-block: show original + subtle progress indicator; blocks already committed show translation progressively (segments are appended per segment);
  - Run `failed` → show original + a banner carrying the run's stable error code (e.g. provider configuration) with a retry action that re-enqueues (the dedupe index already permits terminal→new run).
- Translation never modifies DPM text, spans or `block_id`; identity is preserved by construction because translation keys off artifact coordinates, exactly as today.

---
## 6. Reader UX

- **Hierarchical TOC:** built from `heading_level` (already extracted) — the current `buildToc` is flat; DPM enables nesting by level. TOC entries deep-link to `block_id` anchors.
- **Single article flow:** DPM blocks in `ordinal` order; figures render inline at the associated block position (confirmed tier only; candidates collapse into a side marker), captions render under figures and are translation targets.
- **Inline tables:** placeholder position reserved (V5 pending); until then, ruled-region candidates that V3 flagged show as "figure-like region" with the candidate badge.
- **Formulas:** rendered verbatim as text (no MathML/OCR in this milestone — explicitly out of scope per AGENTS.md ML restrictions).
- **Reading settings:** font size, line height, content width, mode; persisted like reading position (workspace API extension or localStorage — decision at implementation).
- **Jump to original PDF page:** every block with `geometry` exposes "view PDF page N" — implemented by rendering the page with the already-bundled pypdfium2 (`render_page`) served through a new documents endpoint (page-scoped PNG, bounded size), opened in an overlay. The original PDF stays the ground truth; the Reader never replaces it.
- **Reading position:** migrate the anchor from `segmentKey(sectionId, kind, index)` to `block_id`; the workspace API stores an opaque anchor string, so the change is forward-compatible if the reader writes both keys during transition (§7).

---

## 7. Migration strategy (no breakage)

Principle: **additive only**; every existing contract keeps working untouched.

1. **Unchanged:** `extraction_results`, `structured_extractions`, `translation_runs`, `translated_segments`, `visual_extraction_runs`, `visual_assets`. No column semantics change anywhere.
2. **New tables (one Alembic migration):**
   - `document_presentations` — immutable DPM artifact (JSONB `presentation` + identity columns + partial unique index on `source_extraction_id` for the active version, mirroring the existing artifact pattern);
   - optional `presentation_build_runs` if the builder becomes async (same claim/lease shape as the other workers) — deferred to the R1 decision (Q5).
3. **Translation caption support (separate migration, R4):** extend `ck_translated_segments_kind` CHECK to include `'caption'` (additive; existing rows/constraints untouched). No backfill.
4. **Backward compatibility of the Reader:** Reader keeps parsing the structured artifact; it renders DPM **only when a presentation exists** for the artifact, otherwise it uses today's flow. Old artifacts never lose functionality.
5. **Backfill policy:** existing artifacts are *not* auto-reprocessed. Presentation building triggers on demand (per artifact) or on new uploads; a bulk backfill is an explicit user action (Q6). This respects the "never silently alter artifacts" culture.
6. **Reading position:** workspace rows keep working (anchor is opaque); transition writes dual keys for one release window, then single-key.
7. **Rollback:** dropping the new tables restores the exact previous behavior; no data in old tables is ever mutated, so downgrade is trivial.

---
## 8. Implementation roadmap

Small sequential stages; each is independently shippable and testable.

| # | Stage | Depends on | Acceptance criteria | Tests |
|---|---|---|---|---|
| **R0** | Translation unblock UX: validate provider config at enqueue (return a stable error instead of a silently dead run); surface failed-run error codes in the Reader; document desktop `runtime-config.json` provider fields in README | none | enqueue with missing provider → 4xx with stable code; failed run shows reason in UI; docs updated | unit (router/service), frontend component tests |
| **R1** | DPM schema + migration + `documents/presentation/` builder v0.1: blocks (heading/paragraph) copied from the structured artifact with `block_id`, ordinals, `source_block_ref`; no geometry yet; builder invoked on demand | — | DPM built for any artifact reproduces identical block IDs on rebuild; provenance spans byte-identical to artifact; GET endpoint returns schema-valid DPM | unit (identity, ordering), API tests, strict JSON round-trip |
| **R2** | Geometry extractor (pypdfium2 TextPage): page geometry, line/column detection, block↔geometry alignment (Option A) with confidence tiers | R1 | Two-column benchmark PDFs produce correct column order; unaligned blocks carry `geometry: null`; no block claims `"exact"` falsely; per-page memory bounded (measured) | unit on synthetic + real PDFs; benchmark harness (§9) |
| **R3** | Visual association: caption blocks, figure pairing, mention edges, tiers | R1, R2 (needs reading order) | `confirmed` figure↔caption precision target (§9) holds; candidates never labeled confirmed; V2 rasters always `unlinked` | unit (association matrix), benchmark metrics |
| **R4** | Caption translation: additive `caption` segment kind (migration), translation of headings+captions, parallel-mode rendering | R3 | Completed run translates all `translation_target` blocks; failed/partial states render per §5.3 | migration test, worker/service tests, UI tests |
| **R5** | Reader DPM rendering: inline figures/captions, nested TOC, reading settings, position anchor migration | R1–R4 | Reader renders DPM when present and legacy flow otherwise; position persists across restarts with new anchors | frontend component tests, E2E |
| **R6** | PDF page jump: page-render endpoint (pypdfium2), overlay viewer | R2 | Any block with geometry opens the correct original page; bounded response size; encrypted/invalid PDFs handled per existing error mapping | API tests, smoke |
| **R7** | Evaluation harness (§9) + doc refresh (`translation_design.md` header, `visual_assets_design.md` V7 status, `AGENTS.md`) | R2–R4 | Metrics report committed; docs consistent with code | benchmark scripts |

Sequencing note: R0 is deliberately first — user-visible value with near-zero architectural risk. R2 is the riskiest stage; its benchmark gate must pass before R3/R5 depend on geometry.

---
## 9. Evaluation

### 9.1 Corpus (real PDFs, one per failure class)

1. **Two-column, dense figures** (e.g. a recent arXiv paper, ACL/NeurIPS style);
2. **Two-column, table-heavy** (empirical ML paper with wide tables);
3. **Single-column** (arXiv math/theory style, display formulas);
4. **Figure-rich** (≥15 figures, e.g. a biology/chemistry paper with subfigures 2a/2b);
5. **Scanned PDF** (image-only pages) — expected graceful degradation: `page_no_text` warnings, text-flow fallback, V3 region rendering still works;
6. **Rotated/cropped pages** — regression for the D12 coordinate contract;
7. Existing `benchmarks/` + `scripts/generate_synthetic_corpus.py` / `generate_gold_drafts.py` assets are reused where they cover a class.

### 9.2 Metrics

- **Reading order:** normalized Kendall tau between DPM block order and gold paragraph order (gold from `generate_gold_drafts.py` + manual adjudication per `visual_assets_design.md` §11.2); target: ≥0.95 on classes 1–3, ≥0.90 on class 4.
- **Structure:** section boundary recall/precision vs. gold headings; heading-level accuracy; target ≥0.95 on classes 1–3.
- **Column detection:** fraction of pages with correct column count/order; target ≥0.98 on the two-column class.
- **Visual association:** precision of `confirmed` figure↔caption pairs (a false "confirmed" is a contract violation, not a metric to trade off); recall of caption pairs overall; mention-link precision.
- **Geometry alignment:** fraction of text blocks with `geometry != null`; median bbox IoU against pdfplumber-derived gold rects where available.
- **Resource envelope:** peak RSS per document during build (target: < 500 MB on a 30-page two-column PDF, keeping the 16 GB desktop budget); wall-clock per document on the target hardware.
- **Scanned class:** zero crashes; correct `page_no_text` warnings; no fabricated text (fabrication is an automatic fail per research-integrity rules).

---

## 10. Open questions requiring the user's decision

1. **Translation provider selection.** Which OpenAI-compatible endpoint/model to configure (dev `.env` and desktop `runtime-config.json`)? Nothing in the repository records a chosen provider; this blocks any live translation verification.
2. **Text source for geometry (§3.5, Option A vs. B).** Recommended: Option A (pypdf text + aligned pypdfium2 geometry). Option B means a second parser and divergent provenance — approve or reject.
3. **PyMuPDF.** Confirmed rejection by default (§3.3, AGPL)? If performance benchmarks later justify it, a commercial-license decision is needed then — not now.
4. **Desktop provider settings UI.** Build an in-app settings screen for `TRANSLATION_PROVIDER_*` (and where to persist it), or keep the manual `runtime-config.json` flow? R0 assumes docs-only; a UI widens R0.
5. **Presentation builder execution model.** Inside the existing processing worker attempt chain, or a dedicated presentation worker (more moving parts, cleaner isolation)? Affects R1 scope.
6. **Bulk backfill.** Should existing library artifacts get DPM lazily on first Reader open (per-artifact build), or strictly on demand?

---

## 11. Blockers register (current state)

| # | Blocker | Severity | Unblock |
|---|---|---|---|
| B1 | No `TRANSLATION_PROVIDER_*` configured in dev `.env` | Blocks all live translation | Set the three values (decision Q1) |
| B2 | `TRANSLATION_WORKER_ENABLED=false` in dev | Runs stuck `pending` | Set `true` (config only) |
| B3 | Desktop: no UI and no default for provider config | Packaged apps cannot translate | `runtime-config.json` now; UI = R0/Q4 |
| B4 | Enqueue succeeds with unconfigured provider (silent failure) | UX bug | R0 |
| B5 | Captions are not translation units | Blocks caption translation | R4 migration |
| B6 | No geometry in the text pipeline; V2 assets unplaced | Blocks inline figures | R2/R3 |
| B7 | Stale docs (`translation_design.md` status, `visual_assets_design.md` V7, `AGENTS.md` milestone) | Misleads future work | R7 doc refresh |