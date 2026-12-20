# ResearchOS Visual Assets Extraction — Design Contract

Status: **living design contract, aligned with the implementation by Task
07.4-V7**. Implemented: V1 (persistence foundation), V2 (embedded raster
extraction), V3 (geometric region detection + rendering) — §15–§16 — V6
(persistent worker + REST API) — §17 — and V7 (Reader integration as a
gallery-only frontend panel; see README "Task 07.4-V7"). Planned and
**not** implemented: captioning (V4), tables (V5), inline block placement,
visual benchmark (V8). The Task 07.4-A audit of 2026-12-16 (branch `main`,
HEAD `8cd3a1e` "Reading Position Persistence") is preserved in §1–§14 as the
historical decision record; its library-capability claims were verified
against the installed pypdf 7.3.1 source and the official documentation of
the candidate libraries (PyMuPDF, pdfplumber, pypdfium2) at the time of
writing.

Current-state summary — what V1–V3 actually provide today:

- **V1**: persistence foundation — `VisualExtractionRun` + `VisualAsset`
  models, migration `0010`, repositories — and the `StorageAdapter`
  extension with an allowlisted physical extension (§5 Option 1,
  implemented).
- **V2**: discovery and storage of **embedded raster images** via pypdf +
  Pillow (§15) — method `embedded_raster`, always `bbox = NULL`.
- **V3**: **geometric detection and region rendering** via pdfplumber +
  pypdfium2 (§16) — method `rendered_region`, bbox in visible-space points.
- V2 and V3 are **different extraction methods** and may legitimately
  produce different results for the same PDF (see §16.7); the "both kinds"
  mode is two independent runs over one source extraction.
- Since task V6, runs are executed asynchronously by the persistent
  `VisualExtractionWorker` when `VISUAL_WORKER_ENABLED=true`, and are
  enqueued/retrieved through the REST API (§17). Since task V7, the Reader
  shows them in a gallery-only panel (no inline placement, no captions). A
  completed `VisualExtractionRun` never means "all visual material was
  extracted automatically" — it records only that the one run's extractor
  kind, under its frozen engine params, ran to completion.

## 1. Current architecture

### 1.1 How PDF storage works today

- `StorageAdapter` (ABC, `src/researchos/documents/storage/base.py`) accepts
  only a raw SHA-256 checksum; all paths/keys are derived internally, so path
  traversal is impossible by construction.
- `STORAGE_KEY_TEMPLATE = "sha256/{prefix}/{checksum}.pdf"` — **the `.pdf`
  suffix is hard-coded** with an explicit comment that Sprint 2 stores PDFs
  only. Original filenames never contribute to paths.
- `LocalStorageAdapter` (`storage/local.py`): root from settings
  (`storage_root`, default `data/documents`); atomic publish via temp file +
  `os.replace` with on-the-fly hashing; an existing object is only accepted
  after re-verifying its checksum (a corrupted object raises
  `ChecksumMismatchError` instead of being overwritten); bounded 64 KiB chunk
  reads; Windows race handling with bounded retry.
- **Immutable by design**: `save()` never overwrites; there is **no delete
  API anywhere** in the storage layer.
- Access to the original PDF bytes: `Document.sha256_checksum` →
  `storage.open_read(checksum)` (used by `DocumentProcessingService.
  _read_and_extract`). The document checksum is a reliable immutable "PDF
  version number" (identical files shared by different documents map to one
  physical object).

### 1.2 Persistence models and versioning of derived artifacts

- `ExtractionResult` (append-only): one row per successful parser run;
  `(document_id, parser_name, parser_version)` is intentionally non-unique —
  reprocessing appends history; latest run = order by `run_at`. Pages are
  stored as JSONB `{page_number, text}` with **1-based page numbers**.
- `StructuredExtraction` (append-only): dedupe unique constraint
  `(source_extraction_id, structurer_name, structurer_version, input_sha256)`;
  no `is_current` flag; document reachable only through the source extraction.
- `TranslationRun` (mutable lifecycle) + `TranslatedSegment` (immutable):
  the run carries status/attempts/token/lease and a **partial unique index**
  limiting one *active* (`pending`/`processing`) run per full dedupe key;
  terminal runs are continued only by inserting a new run. This is the exact
  pattern a `VisualExtractionRun` must copy.
- Worker pattern (`processing/worker.py`, `translation/worker.py`): PostgreSQL
  as the queue, atomic claim, ownership token, lease renewal, crash recovery,
  bounded retry on stable error codes. No message broker.

### 1.3 Processing pipeline and transaction discipline

`DocumentProcessingService` is explicitly phased: short claim transaction →
`asyncio.to_thread` blocking PDF work with **no open transaction** → short
token-guarded persist transactions. The staged flow adds `processing_stage`
transitions (`queued → extracting → structuring → completed`). Any new visual
stage must follow the same discipline.

### 1.4 Installed libraries (verified: `pyproject.toml`, `uv.lock`)

PDF-related: **`pypdf 7.3.1` only**. No PyMuPDF, pdfplumber, pypdfium2,
pdfminer.six, Pillow or NumPy is installed. `pypdf` image support requires
the optional extra `pypdf[image]` (Pillow): `pypdf/_page.py` raises
`ImportError("pillow is required to do image extraction...")` whenever image
decoding is attempted.

> Historical note (Task 07.4-V3.1): this section records the dependency state
> at audit time. Pillow was added for V2 (§15) and pdfplumber + pdfminer-six +
> pypdfium2 for V3 (§16); the currently locked versions and licenses are
> listed in §16.8. PyMuPDF and NumPy remain uninstalled.

### 1.5 What pypdf 7.3.1 can and cannot do for images (verified in source)

- `PageObject.images` → `VirtualListImages` of `ImageFile` objects with
  fields `name`, `data` (bytes), `image` (PIL, requires Pillow),
  `indirect_reference`, `is_inline`, `is_displayed`.
- `ImageFile.name` may contain arbitrary characters — the official docstring
  warns to sanitize before writing to disk. **Never use it in paths.**
- **No placement information**: pypdf does not expose where on the page an
  image is drawn (no bounding box without manually parsing the content
  stream).
- No rendering, no vector graphics access, no table support.

### 1.6 Reader and frontend

- `frontend/src/features/reader/`: modes original/translation/parallel;
  segments matched strictly by `(section_id, kind, paragraph_index)`;
  provenance display "с. N" derived from the first paragraph span; reading
  position persisted server-side bound to `structured_extraction_id`.
- Tauri CSP is `img-src 'self' data:` and `connect-src 'self'
  http://127.0.0.1:8000` — **the backend origin is not covered by `img-src`**;
  serving extracted images requires a `tauri.conf.json` change (approval
  needed, out of this task's scope).

### 1.7 Existing benchmark corpus

`benchmarks/segmentation/`: 12 documents (8 real + 4 synthetic). Real pages
are **normalized JATS logical extractions, not byte-faithful PDF text**; gold
annotations are draft (`adjudicated: false`) and the manual license
verification of real documents was never completed. The corpus is **not
usable as-is for visual extraction benchmarking** (no original PDF bytes at
all) — a separate visual corpus is required (§11).

### 1.8 Key constraints discovered by the audit

1. `STORAGE_KEY_TEMPLATE` hard-codes `.pdf`; the `StorageAdapter` contract
   derives keys exclusively from checksums (§5 analyzes the options).
2. No delete/GC story anywhere; FKs are `ON DELETE RESTRICT` everywhere.
3. pypdf alone cannot produce bounding boxes, rendering, vector graphics or
   tables — any of these needs a new dependency, and PyMuPDF's AGPL license
   is a project-level decision (§2, §14).
4. Page numbering convention across the whole backend is **1-based**;
   PyMuPDF/pdfplumber/pypdfium2 page indices are 0-based — conversions must
   live at the extractor boundary only.

## 2. Technology comparison

All claims verified against official documentation / installed source (see
§1 and §12 of the audit notes in §14 references).

### 2.1 pypdf 7.3.1 (installed; BSD-3-Clause)

- **Embedded raster images**: yes — `page.images`, per-image `data` bytes and
  optional PIL decode (Pillow required). XObjects inside form XObjects and
  inline images are reachable (`is_inline`, `is_displayed` flags).
- **Placement / bounding boxes**: no. Placement lives in the page content
  stream (`Do` operators with a transformation matrix); pypdf exposes no
  ready API for it.
- **Rendering**: no. **Vector graphics**: no. **Tables**: no.
- Iterating `page.images` raises on the first broken image; robust use
  requires per-item try/except (documented in pypdf "Extract Images" guide).
- Verdict: sufficient for a zero-extra-dependency *embedded raster* v1
  (plus Pillow for decode/format handling); insufficient for anything
  spatial.

### 2.2 PyMuPDF (MuPDF) — AGPL-3.0 **or** commercial license

- Richest feature set (verified in the official feature matrix and API
  index): `get_images` / `Document.extract_image` (embedded images with
  original encoder bytes), `get_image_rects` / `get_image_bbox` (placement
  rectangles), `get_pixmap` (rendering with `clip` rectangles and dpi/matrix
  scaling), `get_text("blocks"/"dict")` (text with coordinates),
  `get_drawings` (vector graphics), `find_tables` + `Table.extract` (table
  detection and cell grid extraction).
- Coordinates: documented as **relative to the unrotated page** for both
  input and returned values; `Page.rect` reflects rotation. Page numbers are
  **0-based**.
- Performance: fastest in the official benchmark suite (rendering 7 031 pages
  ~367 s vs pdfminer-based tools several times slower).
- Windows support: official binary wheels.
- **License is the blocker**: AGPL-3.0 requires the whole program to be
  released under AGPL when distributed (the ResearchOS repository is public;
  AGPL obligations trigger on distribution, not private local use). A
  commercial license is available from Artifex. This is an explicit project
  decision (§14, decision D1) — the audit does not add the dependency.

### 2.3 pdfplumber — MIT, built on pdfminer.six (MIT)

- Pure Python; gives characters, words, rects, lines, curves with bounding
  boxes in PDF points (top-left origin), `Page.crop`, and a high-level
  `extract_tables` with configurable table-finding strategies (lines-based,
  vertical, horizontal word alignment).
- **No rendering** and **no embedded image extraction**; no vector figure
  detection beyond raw rect/line/curve objects.
- Performance: explicitly documented as substantially slower than
  pdfminer-independent renderers (pure-Python layout analysis).

### 2.4 pypdfium2 — Apache-2.0 OR BSD-3-Clause (bindings; liberal-licensed PDFium engine)

- Fast, high-quality page rendering (`render_to_bitmap`), text with character
  boxes, page-object inspection including an "Image Extractor" CLI,
  pre-built Windows wheels (verified in the project's build configuration).
- **No raw PDF object access** (documented limitation), **no table
  detection**, no placement-rectangle API beyond object inspection.
- PDFium is inherently not thread-safe (documented) — rendering must be
  serialized per document or per worker.

### 2.5 OCR (out of the baseline pipeline)

Tesseract (Apache-2.0, external binary) is the standard option; PyMuPDF has
built-in Tesseract integration. OCR is **explicitly not part of the baseline
extraction pipeline** (external binary dependency, quality variance); it is
deferred to a later milestone with its own license/verification review.
Automatic *classification* of visual content by vision models is also out of
scope (AGENTS.md forbids LLM usage beyond the approved Translation Engine).

### 2.6 Recommendation

Two viable stacks, both requiring explicit dependency approval:

| Stack | Libraries | License | Capabilities |
|---|---|---|---|
| **A (recommended v1)** | pypdf (installed) + Pillow | permissive | embedded rasters only; no bbox, no rendering |
| **B (full)** | Stack A + pdfplumber (geometry/tables) + pypdfium2 (rendering) | permissive | rasters + bboxes + region crops + structured tables; vector *detection* only via rect/line clustering |
| C (rejected for now) | PyMuPDF | **AGPL** | everything in one library |

Stack B is the recommended target: it covers §3–§7 requirements with
permissively licensed, Windows-compatible libraries, at the cost of more
integration work than PyMuPDF's single-API approach. PyMuPDF stays on the
table **only** if the AGPL license question is explicitly resolved (§14 D1).

## 3. Proposed architecture

New subpackage **`src/researchos/documents/visuals/`** inside the existing
`documents` module boundary (same placement logic as `translation/`):

```text
documents/visuals/
  models.py        -- VisualExtractionRun, VisualAsset ORM models
  repository.py    -- append-only asset repository + run lifecycle repository
  service.py       -- VisualExtractionService (phased, no long transactions)
  worker.py        -- VisualExtractionWorker (claim/lease/token pattern)
  router.py        -- /api/v1 routes (thin handlers)
  schemas.py       -- public Pydantic schemas (never ORM, never storage keys)
  dto.py           -- extractor contract DTOs (stdlib-only, frozen dataclasses)
  base.py          -- VisualExtractor Protocol (mirrors PdfExtractor)
  captioning.py    -- caption candidate detection + scoring (pure functions)
  extractors/
    embedded.py    -- pypdf-based embedded raster extractor (v1)
    regions.py     -- pdfplumber geometry + pypdfium2 region rendering (v2)
    tables.py      -- structured table extraction (v3, Stack B)
  exceptions.py    -- stable error codes
```

Design rules inherited from existing modules:

- The extractor accepts a binary stream and returns JSON-friendly DTOs; no
  ORM types, no FastAPI, no file paths cross the extractor boundary.
- Storage writes go exclusively through `StorageAdapter` (checksum-derived
  keys); the extractor never touches the filesystem.
- The service owns transaction boundaries; extraction runs via
  `asyncio.to_thread` with no open transaction (Stack B libraries are
  synchronous and not thread-safe → one document per attempt, as today).
- Visual extraction is **user-triggered** (`POST` run), not wired into the
  automatic document pipeline: it can be minutes slower than text extraction
  and must not delay the core Reader availability (§14 D4).

## 4. Data model

Two new tables; migration `0010_create_visual_extraction_tables` (next free
revision number; revision id ≤ 32 chars per the existing convention).

### 4.1 `visual_extraction_runs` (mutable lifecycle — copy of TranslationRun)

| Column | Type | Notes |
|---|---|---|
| `id` | Integer PK | |
| `document_id` | FK→`documents.id` RESTRICT, index | owning document |
| `source_extraction_id` | FK→`extraction_results.id` RESTRICT | the text-layer artifact whose page texts feed caption association; guarantees the run is bound to a concrete extraction version |
| `extractor_name` / `extractor_version` | String(64) | e.g. `"pypdf-embedded"`, `"pdfplumber-regions"`; version = engine ruleset version, never hardcoded at runtime |
| `engine_params` | JSONB | frozen snapshot of output-affecting params (dpi, thresholds, min image size); credentials/endpoints never stored |
| `engine_params_sha256` | String(64), CHECK hex | canonical hash of the snapshot (dedupe key member) |
| `input_sha256` | String(64), CHECK hex | hash of the canonical caption-input page texts (same canonicalization as `compute_input_sha256`), i.e. the concrete text version the captioning ran over |
| `status` | String(32) CHECK IN pending/processing/completed/failed | |
| `attempts`, `error_code`, `error_message`, `processing_token`, `lease_expires_at` | — | identical semantics to the other workers |
| `page_count`, `asset_count` | Integer ≥ 0 | totals for progress and completeness verification |
| `created_at`, `updated_at` | TIMESTAMPTZ | |

Constraints:

- **Partial unique index** `uq_visual_runs_active_dedupe` on
  `(document_id, source_extraction_id, extractor_name, extractor_version,
  input_sha256, engine_params_sha256)` WHERE `status IN ('pending',
  'processing')` — at most one active run per full key (enqueue idempotency);
  terminal runs are continued only by inserting new rows.
- CHECK constraints for hex formats, non-negative counters, status list
  (project convention).

### 4.2 `visual_assets` (immutable, append-only — one row per visual object per run)

| Column | Type | Notes |
|---|---|---|
| `id` | Integer PK | |
| `run_id` | FK→`visual_extraction_runs.id` RESTRICT, index | |
| `page_number` | Integer ≥ 1 | **1-based**, matching the whole backend convention |
| `ordinal` | Integer ≥ 0 | deterministic reading order of assets within the page |
| `method` | String(32) CHECK IN `embedded_raster`, `rendered_region` | how the bytes were produced |
| `asset_type` | String(32) CHECK IN `figure`, `plot`, `chart`, `diagram`, `photograph`, `table`, `equation_image`, `unknown` | |
| `type_source` | String(32) CHECK IN `default`, `caption_label`, `heuristic`, `manual` | **why** the type was assigned; `default` means nothing was determined |
| `type_confidence` | REAL 0..1 NULL | heuristic confidence, never presented as ground truth |
| `bbox` | JSONB NULL | `[x0, y0, x1, y1]` points, unrotated page space, top-left origin (§8); `NULL` when placement is unknown (pypdf v1) |
| `page_rotation` | Integer NULL | stored rotation of the source page for reproducible crops |
| `pixel_width`, `pixel_height` | Integer NULL | derived-image dimensions |
| `mime_type` | String(127) | `image/png`, `image/jpeg`, … |
| `file_size_bytes` | BigInteger | |
| `content_sha256` | String(64), CHECK hex | checksum of the *derived* file (storage identity) |
| `storage_key` | String(512) | adapter-derived key; never exposed via API |
| `source_xref` | Integer NULL | PDF object xref of an embedded raster — stable cross-run dedupe hint |
| `caption_text`, `caption_number`, `caption_kind` (`figure`/`table`), `caption_confidence`, `caption_position` (`above`/`below`/`unknown`), `caption_provenance` (JSONB) | — | §7 |
| `group_key` | String(64) NULL | hash grouping panels `(a)/(b)/(c)` of one composite figure into one logical figure |
| `ambiguity_flags` | JSONB list | e.g. `multiple_caption_candidates`, `caption_on_next_page`, `no_caption`, `duplicate_image` |
| `warnings` | JSONB list | stable warning codes (parser contract, as elsewhere) |
| `created_at` | TIMESTAMPTZ | no `updated_at`: immutable |

Constraints:

- `UNIQUE (run_id, page_number, ordinal)` — deterministic order per run.
- No uniqueness on content within a run: the same image legitimately
  appears twice on a page; physical dedupe happens in content-addressed
  storage (identical bytes → one object), while each *placement* stays a row.
- Cross-run duplicate handling: same `source_xref` or same `content_sha256`
  across runs is expected and kept (runs are historical facts); the API's
  "latest run" view naturally shows only the newest set.

### 4.3 Why no separate caption table (v1)

One caption per asset fits v1: a composite figure yields *multiple asset rows
sharing the same caption values* linked by `group_key`, not a caption entity
referenced by many rows. A `visual_asset_captions` table becomes justified
only if captions must be edited/annotated by users or shared across asset
rows with independent provenance. Splitting now would add a table without a
consumer. Documented as trade-off (§14 D5).

### 4.4 Structured tables stay separate (task §4)

Structured table *data* is a different entity kind from a raster preview and
must not live in one row. Proposal (roadmap task V5): `structured_tables`
table — `id`, `run_id` FK, `page_number`, `bbox`, `rows` JSONB (grid of
strings), `extraction_method`, `warnings`, `preview_asset_id` FK→
`visual_assets.id` **NULL** (a preview image is a separate visual asset row
linked to the table row, never embedded in it).

### 4.5 Deletion and reuse semantics

- All FKs `ON DELETE RESTRICT`, consistent with the whole schema: deleting a
  document is impossible while artifacts exist; any future deletion feature
  must delete runs → assets in explicit order and is out of scope here.
- Content-addressed objects are **shared** between documents/runs; deleting
  one DB row must never delete the physical object (other rows may reference
  it). Physical GC would need a reference count across all asset rows —
  explicitly deferred (§14 D9).
- Re-running the extractor never overwrites: new run → new asset rows; old
  runs stay queryable, exactly like `ExtractionResult`/`StructuredExtraction`.

## 5. Storage design

The audit confirms `STORAGE_KEY_TEMPLATE = "sha256/{prefix}/{checksum}.pdf"`
hard-codes `.pdf` and the `StorageAdapter` contract deliberately derives keys
only from checksums. Options:

### Option 1 — Parameterize the suffix (recommended)

Extend the adapter contract with an optional, **allowlisted** extension:

```text
save(checksum, content, *, extension: str = "pdf") -> key
key = "sha256/<xx>/<checksum>.<extension>"   # extension ∈ {"pdf","png","jpeg"}
```

- The extension is validated against a fixed allowlist derived from known
  mime types; arbitrary strings can never reach the path, so the
  "keys derive exclusively from validated digests" security invariant is
  preserved (only the informational suffix is caller-supplied, whitelisted).
- **Backward compatible**: existing `.pdf` objects and all persisted
  `storage_key` values stay valid (default `pdf`); new keys simply use other
  extensions. No data migration, no rewrite of stored files.
- Different bytes → different checksum → different key regardless of suffix;
  the suffix never affects dedupe.
- Risk: the physical extension may not match actual content if a caller lies.
  Mitigation: the worker determines the extension from verified image format
  (magic bytes / decoded header via Pillow), never from untrusted metadata.

### Option 2 — Separate `ImageStorageAdapter`

A second adapter instance with its own key template. Pros: zero change to
the existing contract. Cons: duplicated adapter logic (atomic publish, race
handling, Windows workarounds — hundreds of carefully tested lines) or shared
base class refactoring; two roots or awkward root sharing. Rejected: it
duplicates battle-tested code for no functional gain.

### Option 3 — Drop the extension entirely (`sha256/<xx>/<digest>`)

Cleanest contract, but **breaks all existing objects and persisted
`storage_key` values** — requires file moves or compatibility shims. Rejected
for a non-breaking project.

**Recommendation: Option 1.** This is a public contract change and requires
explicit approval (§14 D2). The storage adapter itself is not modified in
this task.

## 6. Extraction algorithms

### 6.1 V1 — Embedded raster extraction (Stack A: pypdf + Pillow)

Algorithm per document:

1. Open the stored PDF bytes via `storage.open_read(document.sha256_checksum)`
   in a worker thread; reject encrypted PDFs (reuse the existing
   `EncryptedPdfError` policy).
2. Enumerate `page.images` with per-item error isolation (pypdf documented
   behavior: iteration raises on the first broken image).
3. Skip non-displayed images (`is_displayed == False`), skip images below
   filter thresholds (default: min side < 32 px or < 5 KiB decoded — engine
   params, versioned), dedupe identical XObjects referenced from multiple
   pages by `source_xref` (each placement still becomes its own asset row).
4. Decode and normalize the format via Pillow (DCTDecode→JPEG passthrough,
   FlateDecode/other→PNG encode; JPX/other exotic codecs → warning + skip).
   Apply `Image.MAX_IMAGE_PIXELS` decompression-bomb guard (§12).
5. Compute `content_sha256`, persist through the storage adapter, emit DTOs
   with `method="embedded_raster"`, `bbox=None`, `page_number` 1-based.

Honest limitations of V1 (must surface in UI and API, not be hidden):

- No placement information → no bounding box, no reading-order guarantee
  beyond page order; vector graphics invisible; composite panels are
  separate images.
- Caption association degrades to ordinal heuristics (§7.4) — the "Figure N"
  label is matched against the N-th embedded image *on the page*, which is
  frequently wrong; confidence must reflect that.

### 6.2 V2 — Region rendering (Stack B: pdfplumber + pypdfium2)

Purpose: bounding boxes, vector figures, reproducible crops.

1. pdfplumber page analysis: `words`, `rects`, `lines`, `curves` with
   coordinates (points, top-left origin); cluster contiguous drawing objects
   into candidate figure regions; union with embedded-image placements
   (image placement can be recovered by walking the content stream operators
   that reference the known XObject names — pdfplumber exposes the page's
   underlying layout objects needed for this, at measurable complexity).
2. Caption anchors (§7) provide vertical positioning signals: a figure region
   immediately above a "Figure N:" caption block is promoted to a candidate.
3. Crop rendering: pypdfium2 renders the page clipped to the region rect at
   a fixed DPI (engine param, default 150) → deterministic PNG. Rotation is
   applied by the renderer; the stored `page_rotation` documents it.
4. Everything deterministic: same PDF + same engine version + same params →
   byte-identical output (verified in benchmark, §11).

Complexity warning: content-stream placement recovery and drawing-object
clustering are the hardest parts of the whole feature; V2 is scheduled as an
independent task (V3) and may be descope-able to "render whole page regions
around captions" if clustering proves unreliable on the corpus.

### 6.3 V3 — Tables (Stack B)

- Structured tables: pdfplumber `extract_tables` with the three documented
  strategies (lines / vertical / horizontal), chosen per table by the
  availability of ruling lines; results stored in `structured_tables.rows`
  JSONB.
- Visual preview: the table bounding box rendered via pypdfium2 as a normal
  `rendered_region` asset, linked from the table row.
- **Never merged into one entity** (§4.4). Detection quality is heuristic;
  tables that fail strategy detection get a warning row instead of a
  fabricated grid.

## 7. Caption association

Pure, deterministic, no LLM in the baseline pipeline. Inputs: page texts from
the referenced `ExtractionResult` (or pdfplumber words with coordinates in
V2) and the page's visual objects.

### 7.1 Candidate detection

Regex on line starts of the page text (multiline, per page):

```text
^(Figure|Fig\.?|Figures)\s+(\d{1,3})\s*[:.\u2014-]?\s+   -> figure captions
^(Table|Tables)\s+(\d{1,3})\s*[:.\u2014-]?\s+           -> table captions
```

Rules to suppress false positives from in-text mentions:

- The match must start a **line** (or a text block, V2) — "as shown in
  Figure 3" mid-sentence never qualifies.
- The character immediately before the match must not be a letter (kills
  "Extended Figure 2 shows…").
- Candidate caption extent = the label line plus following lines until a
  blank line, a heading-like line, or the next caption label (handles
  multi-line captions and hyphenation-free wraps).
- A line that *mentions* a figure number but starts with lowercase or common
  mention verbs is rejected.

### 7.2 Scoring and ranking (V2, spatial)

For each visual object, score caption candidates:

| Signal | Effect |
|---|---|
| Caption number == ordinal position of the object on the page | strong positive |
| Caption directly below object (figures) / above (tables), small vertical gap | strong positive |
| Same page | positive; adjacent page only as fallback (flag `caption_on_next_page`) |
| Multiple candidates with matching number on the page | ambiguity flag, score penalty |
| No candidate | caption fields stay NULL, flag `no_caption` |

Confidence tiers (persisted `caption_confidence`, 0..1):

- **high (≈0.9)**: number match + spatial adjacency + single candidate;
- **medium (≈0.6)**: number match without spatial confirmation;
- **low (≈0.3)**: ordinal heuristic only (V1 fallback: N-th image ↔ "Figure
  N");
- **NULL**: no caption attached — the honest state; the UI must render
  "без подписи" rather than guess.

### 7.3 Composite figures and panels

- Assets whose captions carry the same number and are on the same page(s)
  share one `group_key` (deterministic hash of page + caption number +
  extractor version) — logical figure = the group.
- Panel labels `(a)`, `(b)`, `(c)` inside the caption text are recorded in
  `caption_provenance.panel_labels`; per-panel bboxes (V2 clustering) set
  per-asset `ordinal` order. Panels are **not** merged into one image in v1:
  each embedded/rendered region stays a row; the Reader groups them.

### 7.4 V1 degraded mode (no coordinates)

Only the number/ordinal heuristic is available:

- "Figure N" captions are attached to the N-th embedded image of the page by
  page-local image order — flagged `type_source="heuristic"` and confidence
  **low**, with `ambiguity_flags` when counts mismatch (more captions than
  images, or vice versa).
- If the page has zero embedded images, captions are **not** attached to
  anything (no invented objects) — they surface only as document-level
  information, never as fake assets.

### 7.5 Caption provenance

`caption_provenance` JSONB records everything needed to re-verify the link:

```json
{
  "page_number": 7,
  "line_start": 12, "line_end": 14,
  "start_offset": 4310, "end_offset": 4695,
  "raw_text": "Figure 3: …verbatim…",
  "section_id": "…",
  "paragraph_index": 2,
  "matched_by": "number+adjacency"
}
```

Offsets follow the existing `SourceSpan` discipline wherever the text comes
from the stored `ExtractionResult` pages: half-open `[start, end)` code-point
intervals with `raw_text == text[start:end]`, never crossing page boundaries.

## 8. Provenance and coordinate model

Explicit decisions (each with justification):

| Decision | Value | Justification |
|---|---|---|
| Page numbering | **1-based** | matches `ExtractionResult.pages`, all DTOs and the Reader "с. N" display; 0-based library indices are converted once at the extractor boundary (PyMuPDF/pdfplumber/pypdfium2 are 0-based) |
| Units | **PDF points** (1/72 inch) | the only unit stable across all libraries and the PDF spec itself; pixels depend on DPI which is a render-time concern |
| Origin | **top-left, y down** | pdfplumber and MuPDF both use this convention; matching it avoids conversion bugs; documented explicitly in the DTO docstrings |
| Rotation handling | bbox is in the **unrotated** page space; `page_rotation` (0/90/180/270) stored per asset | matches PyMuPDF's documented "coordinates relative to the unrotated page" convention; crop rendering applies rotation via the renderer; consumers can reconstruct the visible orientation |
| Normalized coordinates | **not stored**; derived at display time as `bbox / page_size` | storing two representations invites drift; page size + rotation are recorded in run engine params/page metadata |
| Reproducibility of a crop | `document.sha256` + `page_number` + `bbox` + `page_rotation` + fixed DPI + renderer name/version | the full recipe; DPI and renderer are part of `engine_params` / `extractor_version`, so any stored asset can be re-rendered deterministically |
| Checksums | source: `documents.sha256_checksum` (immutable PDF identity); derived: `visual_assets.content_sha256` | two-level provenance: exact input version + exact output bytes |
| Re-processing | a new run inserts new runs/assets; old rows are never mutated or deleted | same invariant as `ExtractionResult`/`StructuredExtraction`; "latest" is computed by ordering, never flagged |
| Artifact ↔ version binding | `VisualExtractionRun.source_extraction_id` + `input_sha256` binds the run to a concrete extraction (text) version; `document.sha256` binds it to a concrete PDF version | satisfies "asset tied to a concrete processing version, not only to the document" |
| Placement unknown | `bbox = NULL` is a valid, explicit state (V1 embedded rasters) | the honest representation; never fake a bbox to satisfy a NOT NULL |

Superseded in part by V3 (decision D12, §16.3): the *Rotation handling* row
above was the original design proposal. The implemented V3 stores bboxes in
the **visible (rotated) page space** instead — pdfplumber-native coordinates
that map 1:1 to the rendered PNG. No V1/V2 row ever stored a bbox, so no
existing semantics changed; the unrotated-space rationale above remains valid
for any future extractor that cannot recover rotation.

Asset ↔ structured artifact link: when caption provenance resolves to
`(section_id, paragraph_index)` inside the referenced structuring artifact,
the Reader can place the asset inline; resolution is best-effort and nullable
(assets exist even without any structuring artifact — the run only requires
an `ExtractionResult` for its text layer).

## 9. API design

Follows existing conventions: `/api/v1`, thin routers, service-owned
transactions, `page`/`per_page` (1..100), ownership-chain 404 checks, no
storage keys or internal fields in responses. Contract requires approval
before implementation (AGENTS.md §7).

```text
POST /api/v1/documents/{doc_id}/extractions/{ext_id}/visual-runs
     -- enqueue a run over one extraction result; 202 with the run,
     -- 200 with the existing run when an identical active run exists
     -- (idempotent enqueue via the partial unique index),
     -- 404 on unknown document or foreign extraction
GET  /api/v1/documents/{doc_id}/visual-runs
     -- paginated run history, newest first (status, counts, errors)
GET  /api/v1/documents/{doc_id}/visual-runs/{run_id}
     -- one run (404 when the run belongs to another document)
GET  /api/v1/documents/{doc_id}/visual-assets
     -- filters: run_id (default: latest completed run), page, asset_type;
     -- paginated; summary schema (no storage_key)
GET  /api/v1/documents/{doc_id}/visual-assets/{asset_id}
     -- full metadata incl. caption, confidence, provenance, bbox
GET  /api/v1/documents/{doc_id}/visual-assets/{asset_id}/content
     -- binary body with the asset's Content-Type; served by the backend
     -- (frontend renders via object URL); 404 when the stored object is
     -- missing — mapped to a stable error, never a stack trace
```

Public schemas never expose `storage_key`, absolute paths, engine internals
or raw exception text. The "latest completed run" is computed as
`status='completed'` ordered by `completed` transition time / `created_at
DESC, id DESC` — no `is_current` flag (project convention).

## 10. Reader UX

Principles: visual assets are **independent of the reading mode** (they come
from their own query, not from translation state), provenance is shown as
"с. N" like paragraph spans, and uncertainty is displayed honestly.

- **Data flow**: new TanStack Query hook `useVisualAssets(documentId)`
  (polling while a run is active — same pattern as translation status in
  `useReader`). Switching original/translation/parallel never refetches or
  hides assets.
- **Inline insertion**: assets whose caption provenance resolves to
  `(section_id, paragraph_index)` render as a figure block right after that
  paragraph, with caption text, "Рис. 3 / Табл. 2" label and "с. 7" anchor.
  Assets without resolvable placement (or with V1 `bbox=NULL`) are gallery-only.
- **Galleries**: two tabs below/next to the reader — "Рисунки" and
  "Таблицы" — thumbnails grouped by `group_key` (composite figures show
  panels side by side), ordered by page/ordinal. Click → zoom modal
  (full-size image + caption + page reference). No PDF viewer in this scope.
- **Confidence display**: low-confidence captions and ambiguity flags show a
  subtle warning icon **only in the gallery** (where the user compares
  figures); inline blocks show no confidence noise unless the caption is
  missing entirely (then "без подписи").
- **Structured tables** (V3): rendered as HTML tables in the gallery with a
  "показать изображение" toggle to the raster preview.
- **Missing / failed states**:
  - never extracted → empty state "Визуальные материалы не извлекались"
    with an "Извлечь" button (POST visual-run);
  - run active → progress state reusing the run `status`/`asset_count`;
  - run failed → stable Russian error message from `error_code` (same
    approach as document processing errors);
  - completed with zero assets → honest "изображений не найдено" (a paper
    may legitimately have none).
- **Tauri**: `img-src 'self' data:` must be extended to the backend origin
  (or blob: URLs from fetched content) — a `tauri.conf.json` change requiring
  separate approval; backend is not packaged into Tauri yet (documented
  limitation from the 07.3-A audit).

## 11. Benchmark and evaluation

### 11.1 Corpus

The existing segmentation corpus is **not reusable** (§1.7): its real pages
are normalized JATS text, there are no original PDF bytes, and its gold is
unadjudicated with unfinished license verification. New corpus
`benchmarks/visual/`:

- **8–10 real PDFs** from license-clean sources (arXiv, PMC OA with explicit
  CC-BY/CC0 licenses — verified **per document** and recorded in the
  manifest, mirroring the segmentation corpus rules), chosen to cover:
  figure-heavy IMRAD; vector plots; composite panels (a)(b)(c); table-heavy
  papers; a scanned (image-only) paper; a page with `/Rotate`; a malformed
  PDF (error path); a paper where figures are referenced but absent.
- **3–4 synthetic PDFs** generated deterministically by a checked-in script
  (license-clean by construction) with images/tables placed at known
  coordinates → gold by construction, no adjudication needed.

### 11.2 Gold annotations and adjudication

- Gold schema (new `gold_schema.py` in the visual evaluator, modeled on the
  segmentation one): per document — expected assets `{page_number, bbox,
  asset_type, caption_number, caption_text, group_id, is_table, expected_grid?}`
  plus `adjudicated`, `annotator`, `annotation_rules_version`.
- Manual adjudication tool: a small script rendering each page (via the
  selected stack) into an HTML overlay where the annotator confirms/rejects
  detected regions and fixes bboxes; output is the reviewed `gold.json`.
- **Automatically extracted results are never used as gold.** Metrics are
  only reported for documents with `adjudicated: true` (same rule as the
  segmentation benchmark review).

### 11.3 Metrics

| Metric | Definition |
|---|---|
| Asset recall/precision | matched ↔ gold assets; embedded rasters matched by content checksum, regions by IoU ≥ 0.5 |
| BBox accuracy | mean IoU over matched regions |
| Caption association precision/recall | correct `(asset ↔ caption number)` pairs among attached captions |
| Confidence calibration | error rate per confidence tier (high/medium/low) |
| Duplication rate | assets whose `content_sha256` repeats within a run beyond legitimate repeats |
| Composite grouping | group-level precision/recall for multi-panel figures |
| Table quality | normalized cell-grid similarity (rows/cols match + cell string equality) |
| Reproducibility | two runs, same engine version → byte-identical asset checksums |
| Performance | wall time and peak RSS per document (50 MiB cap input) |

Reports aggregate per extractor `(name, version)` on a fixed
`corpus_sha256`, exactly like the segmentation benchmark design.

## 12. Security and performance

Untrusted-input posture (PDF content is untrusted, per AGENTS.md §8):

- **Input bounds**: uploads are already capped at 50 MiB with signature
  validation; the visual extractor consumes only stored, checksum-verified
  objects. Encrypted PDFs are rejected (existing policy; passwords are never
  guessed).
- **Decompression bombs**: Pillow's `Image.MAX_IMAGE_PIXELS` guard is enabled
  (default ~178M pixels); decoded dimensions beyond the guard raise and the
  image becomes a warning row, never a crash. Malformed images are skipped
  per-item with stable warning codes (pypdf iteration semantics are
  per-item-fatal — isolation is mandatory).
- **Rendering bounds (V2/V3)**: fixed DPI (default 150); a hard cap on output
  pixel dimensions per crop (e.g. 4096 px per side) and on per-asset encoded
  size (e.g. 10 MiB); A4 @150 dpi ≈ 1240×1754 px ≈ 8.7 MB RGBA — bounded and
  acceptable; a full page at 300 dpi ≈ 35 MB per pixmap is the failure mode
  the caps prevent.
- **Asset count bound**: a configurable max assets per run (e.g. 500); beyond
  it the run completes with an `asset_limit_reached` warning instead of
  unbounded work.
- **Memory**: pixmaps and decoded images are freed immediately after hashing
  and streaming to storage; one page at a time; no document-wide materialization.
- **Paths**: extractor never builds filesystem paths (storage keys are
  checksum-derived); pypdf image `name` values (arbitrary characters,
  documented) are never used for anything physical.
- **No external processes, no network**: no subprocess calls, no uploading of
  PDF content to external services; OCR/vision models are out of baseline
  scope entirely.
- **Errors**: all upstream failures map to stable ResearchOS error codes with
  generic messages persisted (existing `_classify_failure` discipline); raw
  parser exception text never reaches the API or logs with sensitive content.
- **Thread safety**: pdfplumber/pypdfium2/pypdf are used inside a single
  `asyncio.to_thread` task per document attempt; PDFium is documented as not
  thread-safe, so no parallel rendering within one attempt.

## 13. Implementation roadmap

Eight sequential tasks; each gated by `ruff` + `mypy` + `pytest` and its own
tests. Dependencies are added only in the task that needs them, via `uv add`,
with the justification recorded then.

### V1 — Storage contract extension + data model + migration

- **Goal**: allowlist-extended `StorageAdapter.save(..., extension=...)`
  (§5 Option 1); `VisualExtractionRun` + `VisualAsset` models; migration
  `0010_create_visual_extraction_tables`; repositories; unit tests for key
  derivation (allowlist, backward compatibility of `.pdf` keys) and PG
  integration tests for constraints/dedupe index.
- **Files**: `documents/storage/base.py`, `documents/storage/local.py`,
  `documents/visuals/{models,repository,exceptions}.py`,
  `alembic/versions/0010_*.py`, storage/model/repository tests.
- **Dependencies**: none. **API**: none yet.
- **DoD**: `alembic upgrade head` + `alembic current` pass; existing storage
  tests green unchanged; revision-id length test passes.
- **Risks**: contract change needs approval (D2); partial unique index
  semantics must mirror translation dedupe exactly.

### V2 — Embedded raster extractor (Stack A)

- **Goal**: working extraction of embedded rasters from stored PDFs with
  checksums, size filters, format normalization, per-item error isolation;
  no captions, `bbox=NULL`.
- **Files**: `documents/visuals/{dto,base}.py`, `extractors/embedded.py`,
  `service.py` (synchronous invocation first), tests over synthetic PDFs
  (generated fixtures) + malformed PDF fixtures.
- **Dependencies**: `uv add pillow` (decode/format handling; pypdf itself
  refuses image decoding without it — verified in installed source).
- **DoD**: golden checksums reproducible; encrypted/malformed PDFs produce
  stable errors; quality gates pass.
- **Risks**: exotic codecs (JPX/JBIG2) unsupported → warning path only; no
  placement info must be clearly surfaced.

### V3 — Geometry and region rendering (Stack B)

- **Goal**: bounding boxes for visual objects; deterministic region crop
  rendering; vector-figure candidate detection.
- **Files**: `extractors/regions.py`, engine params schema, bbox recovery
  from content stream / drawing clustering; unit tests with coordinate
  fixtures; determinism tests (byte-identical reruns).
- **Dependencies**: `uv add pdfplumber pypdfium2` (both permissive, Windows
  wheels) — approval required (D1/D3).
- **DoD**: IoU against hand-checked fixtures ≥ agreed threshold; deterministic
  output verified.
- **Risks**: hardest task; clustering quality on real papers; descope to
  caption-anchored whole-band crops if clustering fails.

### V4 — Caption association

- **Goal**: candidate detection, scoring, confidence tiers, provenance,
  composite grouping; V1 degraded ordinal mode.
- **Files**: `captioning.py`, DTO/warning extensions, extensive unit tests
  (false-positive mentions, multi-line captions, next-page fallback, panels,
  no-caption).
- **Dependencies**: none new.
- **DoD**: precision/recall measured on synthetic corpus fixtures before any
  real-corpus claim.
- **Risks**: heuristic overfitting; mitigated by benchmark task V8.

### V5 — Table extraction

- **Goal**: `structured_tables` table + migration `0011_...`; pdfplumber
  strategy selection (lines/vertical/horizontal); raster preview asset linkage.
- **Files**: `extractors/tables.py`, model/migration, tests.
- **Dependencies**: Stack B from V3.
- **DoD**: synthetic tables extracted exactly; undetected tables warn, never
  fabricate grids.
- **Risks**: merged cells / multi-page tables — v1 limitation, documented.

### V6 — Worker and API

- **Goal**: `VisualExtractionWorker` (claim/lease/token, retry codes) +
  endpoints from §9; enqueue idempotency tested.
- **Files**: `worker.py`, `router.py`, `schemas.py`, `api/deps.py` wiring,
  `main.py` lifespan, integration tests (worker lifecycle, API, foreign-key
  scoping).
- **DoD**: full API contract tests; worker recovery tested like the other
  workers.
- **Risks**: lease pressure on long render runs — renewal loop already covers
  it; visual runs are their own run type, not part of the document attempt.

### V7 — Reader integration

- **Goal**: gallery + inline insertion + zoom modal + honest empty/failed
  states across all three reading modes.
- **Files**: `frontend/src/api/visuals.ts`, `types/api.ts` mirrors,
  `hooks/useVisualAssets.ts`, reader components; vitest coverage; Tauri CSP
  change (separate approval).
- **DoD**: assets persist across mode switches (test); Tauri `img-src` verified.
- **Risks**: CSP change is a config modification requiring approval (D8).

### V8 — Benchmark and quality evaluation

- **Goal**: `benchmarks/visual/` corpus (licenses verified per document),
  gold schema + adjudication tooling, metrics/report/CLI runner; baseline
  report for the shipped extractor version.
- **Files**: corpus + manifest, `evaluator/`, `scripts/run_visual_benchmark.py`.
- **DoD**: report produced on adjudicated gold; reproducibility and
  performance metrics included; unadjudicated documents excluded from
  headline metrics.
- **Risks**: real-document licensing must be verified before commit; corpus
  size kept small (≤ 14 documents) so annotation stays feasible.

## 14. Open decisions and trade-offs

| # | Decision | Recommendation | Alternative / trade-off |
|---|---|---|---|
| D1 | Rendering/geometry stack | **Stack B**: pdfplumber + pypdfium2 (permissive licenses, verified) | PyMuPDF: single powerful API, fastest, but **AGPL-3.0** — distributing ResearchOS under AGPL is a project-level decision; commercial license costs money |
| D2 | Storage key suffix contract (§5) | Option 1: allowlisted `extension` parameter, backward compatible | Separate `ImageStorageAdapter` duplicates hardened code; key-format change breaks existing objects |
| D3 | New dependencies | Pillow now (V2); pdfplumber + pypdfium2 at V3, each with recorded justification | Adding everything now violates minimal-dependency rule |
| D4 | Trigger model | User-triggered `POST` visual-run | Auto-stage in the document pipeline delays Reader availability and increases lease pressure |
| D5 | Caption entity | Embedded caption columns + `group_key` for panels (§4.3) | Separate `visual_asset_captions` table only if user-edited captions become a requirement |
| D6 | Page numbering | 1-based everywhere; conversions at extractor boundary | Storing 0-based would contradict every existing artifact |
| D7 | Default DPI / caps | 150 dpi, 4096 px/side, 10 MiB/asset, 500 assets/run — all engine params | Higher DPI quadruples memory; caps are tunable per deployment |
| D8 | Tauri CSP | Extend `img-src` to backend origin at V7 | Data-URL embedding bloats memory for large images |
| D9 | Storage GC | None in v1; content-addressed objects may outlive rows | Future GC needs cross-row reference counting — design then, not now |
| D10 | Benchmark corpus | New `benchmarks/visual/` with per-document license verification | Reusing the segmentation corpus is impossible (no PDF bytes, unadjudicated gold) |
| D11 | OCR / vision classification | Out of baseline; `unknown` type is the honest default | Adding OCR later needs its own license and quality review |

### Sources consulted (verification basis)

- Installed source: `.venv/Lib/site-packages/pypdf/_page.py` (ImageFile
  fields, `page.images`, Pillow requirement), `pyproject.toml`, `uv.lock`.
- PyMuPDF official docs (2.x): About/Feature-matrix/Performance/License page
  (AGPL-3.0 or commercial), Page guide (coordinates relative to the unrotated
  page; `Page.rect` reflects rotation; 0-based `pno`), API index (`find_tables`,
  `get_images`, `get_image_rects`, `get_image_bbox`, `get_image_info`,
  `Table.extract`/`to_pandas`/`to_csv`, `get_text`, `get_pixmap`).
- pdfplumber official README/docs: MIT license, pdfminer.six base, table
  extraction with visual debugging, documented comparison ("substantially
  faster than pdfminer.six" for PyMuPDF; pymupdf License: AGPL).
- pypdfium2 official docs/pyproject: SPDX `Apache-2.0 OR BSD-3-Clause`,
  PDFium rendering, no raw PDF access (documented limitation), PDFium not
  thread-safe (documented), Windows wheels in the build matrix.
- pypdf official "Extract Images" guide: iteration error semantics, image
  name sanitization warning.
- Repository: all files listed in the audit report of this task.

## 15. V2 implementation status (Task 07.4-V2 — implemented)

Status: **implemented** for the embedded raster extractor only. This section
documents what actually exists in `documents/visuals/` after Task 07.4-V2;
everything marked "planned" below remains a future task (§13 V3–V8).

### 15.1 What is implemented

- `documents/visuals/exceptions.py` — stable error codes
  (`AssetFailureCode`, `RunErrorCode`) and typed domain exceptions. PDF
  parsing failures reuse the existing `documents.extraction` exception types.
- `documents/visuals/limits.py` — `ExtractionLimits` (frozen dataclass):
  every bound is frozen into the run's `engine_params` snapshot, so a stored
  run always records the exact limits its assets were produced under.
- `documents/visuals/dto.py` — frozen stdlib-only DTOs
  (`DiscoveredRasterImage`, `EmbeddedRasterExtractionDTO`,
  `NormalizedRasterImage`, `RasterWarningDTO`). No ORM/FastAPI/filesystem
  types cross the boundary.
- `documents/visuals/extractor.py` — `EmbeddedRasterExtractor`
  (`extractor_name="pypdf-embedded"`, `extractor_version="0.2.0"`): pypdf
  `page.images` discovery with per-item error isolation; encrypted/invalid/
  unreadable PDFs raise the existing engine errors.
- `documents/visuals/normalizer.py` — `ImageNormalizer`: Pillow decoding,
  format verification from decoded content, EXIF orientation, canonical PNG
  encoding, all resource bounds enforced.
- `documents/visuals/service.py` — `VisualExtractionService.run_extraction`:
  synchronous, phased (claim transaction → blocking worker thread → persist
  transaction). **No worker, no polling, no lease recovery and no HTTP route
  exist yet** — the service interface is the integration point for task V6.
- `repository.py` gained an optional `warnings` argument on `complete_run`
  (run-level warning entries written in the same token-guarded UPDATE); the
  schema, models and migration are unchanged.
- Dependency added: **Pillow 13.0.0** via `uv add pillow` (required by pypdf
  image decoding — verified in installed source).

### 15.2 Detection and dedupe rules (as implemented)

- Discovery iterates `page.images` per page (1-based) and accesses each item
  individually inside try/except: pypdf decoding of one broken image raises,
  the rest of the page still processes (`image_read_failed` warning).
- Dedupe identity is the XObject indirect reference `(idnum, generation)`:
  the same reference always denotes the same stream, hence the same bytes.
  Only the first discovery of each XObject is kept per run; `source_xref`
  stores the idnum as a cross-run hint only.
- Objects without a reliable identity (inline images, missing reference) are
  **never merged** — merging by name or content equality could delete
  potentially different images. Two distinct XObjects carrying identical
  bytes stay two records.
- `is_displayed == False` images are skipped with an aggregated per-page
  `non_displayed_images_skipped` warning. pypdf cannot distinguish "not drawn"
  from "unknown", and one discovered object is not a guaranteed physical
  placement — neither fact is hidden.
- No bbox/coordinates are ever produced or fabricated (`bbox` stays NULL).

### 15.3 Normalization rules and the canonical format decision

- The real format is taken from the **decoded content** (`Image.format`),
  never from names, extensions or PDF metadata. Only `PNG` and `JPEG`
  sources are accepted for V2; anything else is `unsupported_format`.
- **Canonical storage format: PNG for every normalized image.** Rationale:
  lossless (figures/charts never degrade), alpha-preserving, one truthful
  extension (`png`) and MIME type (`image/png`) for all stored objects. The
  trade-off (photographic JPEGs grow as PNG) is bounded by
  `max_normalized_bytes`.
- EXIF orientation is applied via `ImageOps.exif_transpose` and recorded as
  the `exif_orientation_applied` per-asset warning; exotic color modes are
  converted to RGBA (`mode_converted` warning) — alpha semantics preserved.
- The extension passed to `StorageAdapter` always matches the actually
  written bytes; original PDF names never influence any path.
### 15.4 Resource limits (configurable via Settings, frozen per run)

| Setting | Default | Enforced at |
|---|---|---|
| `VISUAL_MAX_SOURCE_IMAGE_BYTES` | 25 MiB | before decoding |
| `VISUAL_MAX_IMAGE_SIDE_PX` | 4096 | image header, before `load()` |
| `VISUAL_MAX_IMAGE_PIXELS` | 40 000 000 | image header, before `load()` |
| `VISUAL_MAX_NORMALIZED_BYTES` | 10 MiB | encoded output size |
| `VISUAL_MAX_ASSETS_PER_RUN` | 500 | run asset budget |

Pillow's decompression-bomb guard stays globally enabled; the
`DecompressionBombWarning` is converted to a controlled error locally
(`warnings.catch_warnings`), and `DecompressionBombError` is caught directly.
Reaching the asset budget completes the run with an `asset_limit_reached`
warning — never an uncontrolled error.

### 15.5 Lifecycle and transaction boundaries (as implemented)

- Phase A (short transaction): document + source extraction validation,
  race-safe enqueue (`create_or_reuse_active`), token claim. `input_sha256`
  reuses `compute_input_sha256` over the source extraction pages;
  `engine_params_sha256` is the canonical hash of the limits snapshot.
- Phase B (no transaction, `asyncio.to_thread`): storage read → discovery →
  normalization → storage write. Per-image failures become run warnings;
  storage/source failures are fatal.
- Phase C (short transaction): asset inserts + `complete_run` (token-guarded,
  committed together). Fatal failures are recorded in their own token-guarded
  transaction with a stable `RunErrorCode`.
- One image failing never fails the run; successfully stored assets are
  persisted even on partial failure. Re-running after a terminal run appends
  a new run; previous assets are never mutated.

### 15.6 Known limitations of the implemented V2

- Synchronous invocation only *as of task V2*; the persistent worker and the
  API arrived with task V6 (§17). The V7 frontend shows assets in a
  gallery-only panel; inline placement is still absent.
- No bbox/placement, no reading-order guarantee beyond page order
  (pypdf limitation — §1.5).
- Exotic codecs (JPX/JBIG2/CCITT) surface only as warning codes: pypdf
  re-encodes most of them to PNG/JPEG before handover, and the normalizer
  rejects any other decoded format honestly.
- `asset_type` is always `unknown`/`default`: no classifier exists (V4+).
- Caption association, grouping, tables, rendering — all planned (§6.2–§6.3,
  §7), not implemented.
## 16. V3 implementation status (Task 07.4-V3 — implemented)

Status: **implemented** for geometric region detection and region rendering
(Stack B). This section documents what actually exists after Task 07.4-V3;
everything else marked "planned" remains a future task (§13 V4–V8).

### 16.1 What is implemented

- `documents/visuals/region_detector.py` — `RegionDetector`
  (`extractor_name="pdfplumber-regions"`, `extractor_version="0.3.0"`):
  pdfplumber geometry analysis (`rects`, `lines`, `curves`, `images`, `chars`),
  deterministic clustering and false-positive filtering. PDF-opening failures
  reuse the existing `documents.extraction` engine errors; encrypted PDFs are
  detected through pdfplumber's `PdfminerException` wrapping.
- `documents/visuals/region_renderer.py` — `RegionRenderer`
  (`renderer_name="pypdfium2"`): per-candidate crop rendering to deterministic
  canonical PNG; one `PdfDocument` opened per run, every bitmap/document
  handle closed, per-region error isolation.
- `documents/visuals/region_service.py` — `RegionExtractionService.
  run_region_extraction`: a separate synchronous run type from the V2
  embedded runs (one run has exactly one extractor identity; the "both
  extraction kinds" mode is therefore two independent runs over the same
  source extraction). Phase discipline identical to V2: claim transaction →
  no-transaction worker thread (detection + rendering + storage writes) →
  token-guarded persist transaction.
- V2 code, models, repositories and migration are unchanged. The `VisualAsset.
  bbox` column comment now documents the V3 coordinate semantics explicitly;
  no stored row ever carried a bbox before V3, so no data changed meaning and
  no migration was required.

### 16.2 Detection algorithm (as implemented)

1. Per page: collect every non-degenerate geometric object with its bbox and
   source kind; drop single-point objects; thin objects spanning ≥ 90% of the
   page with ≤ 2 pt thickness are page decoration
   (`page_decoration_skipped`). The per-page object budget truncates the
   sorted object list with `region_object_limit_reached`.
2. Clustering: objects sorted by `(top, x0)`; single-pass greedy
   agglomeration — an object joins the first cluster whose bbox expanded by
   `cluster_gap_pt` (default 6 pt) intersects it, otherwise it opens a new
   cluster. Nearby lines/curves/rects of one drawing become one cluster;
   individual objects are never candidates on their own.
3. Cluster filtering, in order: area `< min_area_pt2` (`region_too_small`);
   area `> max_area_fraction × page area` (`region_page_filling`); chars
   coverage `> text_dominance_threshold` (`region_text_dominant`); cluster
   geometry matching an embedded image placement with IoU ≥ 0.9
   (`embedded_image_region_skipped` — V2 already extracts those bytes);
   clusters mostly lying inside an already kept candidate are merged into it
   (`duplicate_region_merged`) instead of being dropped, so nested drawing
   evidence is preserved.
4. Budgets: `max_candidates_per_page` (`page_candidate_limit_reached`) and
   `max_candidates_per_run` (`candidate_limit_reached`).
5. Candidates are deterministically ordered by `(page, top, x0, x1, bottom)`;
   the service assigns per-page ordinals in that order.

Single-member non-image clusters are kept but flagged `sparse_region`: a lone
rect or line is weak evidence. **No semantic classification exists** — a
candidate never claims to be a plot/chart/diagram; `asset_type` stays
`unknown`/`default`.

### 16.3 Coordinate system (decision D12)

| Property | Value |
|---|---|
| Units | PDF points (1 pt = 1/72 inch) |
| Origin | top-left, y down |
| Reference box | absolute within the page's **MediaBox** (pdfplumber-native; verified against installed pdfplumber 0.11.11: object coordinates are not shifted by an inner CropBox) |
| Rotation | coordinates are **already rotated** into the page's visible orientation (verified: a `/Rotate 90` page reports swapped dimensions and rotated bboxes); `page_rotation` is stored per asset |
| CropBox | recorded per candidate (in the same coordinate system) and recoverable from the immutable PDF; not stored per asset — the reproducibility recipe (PDF bytes + page + bbox + rotation + DPI + engine version) stays complete because the CropBox is a deterministic function of the PDF |
| Pre/post-rotation mixing | impossible by construction: both the stored bbox and the renderer input live in the visible (rotated) space |

Note: design §8 originally proposed storing bboxes in *unrotated* space. V3
stores the pdfplumber-native **visible-space** coordinates instead: they map
1:1 to the rendered PNG (crop fidelity), require no lossy coordinate
conversion, and match the task recommendation "relative to the visible page
area". No V1/V2 row ever stored a bbox, so no existing semantics changed.

#### 16.3.1 Public bbox coordinate contract (fixed by Task 07.4-V3.1)

The public contract of `VisualAsset.bbox` for `method="rendered_region"`
rows — verified against `region_detector.py`, `region_renderer.py`,
`region_service.py` and the coordinate tests
(`test_visuals_region_detector.py`, `test_visuals_region_renderer.py`):

| Item | Contract |
|---|---|
| Units | PDF points (1 pt = 1/72 inch); never pixels |
| Origin | top-left, y grows downward |
| Space | the page's **visible orientation**: coordinates are already rotated by the stored page `/Rotate` value (pdfplumber-native) |
| Reference box | absolute within the page's **MediaBox** (pdfplumber 0.11.x does not shift object coordinates by an inner CropBox); a bbox may therefore extend beyond the CropBox |
| CropBox relation | the CropBox bounds the visible area: rendering clamps the bbox into it (a partially visible region renders the clamped part, a bbox fully outside is `region_bbox_invalid`); the CropBox is a deterministic function of the immutable PDF bytes |
| Coordinate order | `[x0, y0, x1, y1]` with `x0 < x1` and `y0 < y1` (JSONB array as persisted; the in-memory `RegionCandidate.bbox` uses the same order as `(x0, top, x1, bottom)`) |
| Rounding | the persisted bbox is rounded to 2 decimal places (`round(value, 2)` in `region_service`); detection and rendering itself operate on full-precision coordinates |
| PDFium correspondence | the rendered PNG is exactly the PDFium crop of the **full-precision, clamped** bbox: margins `(x0 - crop.x0, crop.bottom - y1, crop.x1 - x1, y0 - crop.top)` are cut off after rotation (§16.4); the stored rounded bbox therefore matches the rendered crop within ±0.005 pt |
| `page_rotation` | the stored source page `/Rotate` value (0/90/180/270, CHECK-enforced), recorded so consumers can reconstruct the visible orientation; it is metadata only — the bbox itself is already in rotated space and must not be rotated again |
| Test-confirmed tolerances | detection: `pytest.approx(abs=1.0)` point against PDF-spec-derived expectations (`top = mediabox_height - y`), including the exact `/Rotate` mappings 90°: `(x, top) → (H - top, x)`, 180°: `(W - x, H - top)`, 270°: `(top, W - x)`; rendering: `±2 px` against `size = pts × dpi / 72` (PDFium ceiling rounding of crop margins per side) |

Coordinate spaces that must never be mixed:

- **pdfplumber space** (detection input and `bbox` output): the space
  documented above (points, top-left, MediaBox-absolute, rotated);
- **PDFium space**: crop margins are *distances from the CropBox edges* in
  points, applied after rotation and scaled internally by `dpi / 72`;
- **source PDF space**: unrotated MediaBox/CropBox user-space coordinates
  (y up) — never surfaced by this module;
- **PNG pixel space**: bitmap pixels = points × dpi/72 rounded by the
  renderer; pixels are persisted only as the `pixel_width`/`pixel_height`
  totals, never as bbox values.

### 16.4 Rendering and coordinate conversion (as implemented)

Verified against installed pypdfium2 5.15.2 source: `PdfPage.render(crop=...)`
cuts *margins* `(left, bottom, right, top)` off the rendered bitmap **after**
page rotation, and the rendered canvas equals the visible (CropBox, rotated)
page size. Because candidate bboxes and the recorded CropBox share the same
coordinate system, the conversion is a direct subtraction — no rotation math:

```text
left   = x0 - cropbox.x0
bottom = cropbox.bottom - y1
right  = cropbox.x1 - x1
top    = y0 - cropbox.top
```

The bbox is clamped into the CropBox before conversion; a clamp leaving
< 1 pt of extent is `region_bbox_invalid`. Only the cropped bitmap is
allocated (PDFium creates it at the post-crop size), so memory is bounded by
the output size, not the page size. Output is deterministic: same PDF + same
engine version + same params → byte-identical PNG (verified in tests,
including the append-only re-run scenario).

### 16.5 Parameters and resource limits (configurable, frozen per run)

| Setting | Default | Enforced at |
|---|---|---|
| `VISUAL_REGION_MAX_PAGES` | 200 | page analysis loop |
| `VISUAL_REGION_MAX_OBJECTS_PER_PAGE` | 1500 | object collection |
| `VISUAL_REGION_MAX_CANDIDATES_PER_PAGE` | 20 | candidate keeping |
| `VISUAL_REGION_MAX_CANDIDATES_PER_RUN` | 200 | candidate keeping |
| `VISUAL_REGION_MIN_AREA_PT2` | 900 | cluster filtering |
| `VISUAL_REGION_MAX_AREA_FRACTION` | 0.85 | cluster filtering |
| `VISUAL_REGION_CLUSTER_GAP_PT` | 6.0 | clustering |
| `VISUAL_REGION_TEXT_DOMINANCE_THRESHOLD` | 0.35 | cluster filtering |
| `VISUAL_REGION_OVERLAP_THRESHOLD` | 0.6 | duplicate merging |
| `VISUAL_REGION_RULE_THICKNESS_PT` / `..._RULE_SPAN_FRACTION` | 2.0 / 0.9 | decoration detection |
| `VISUAL_REGION_RENDER_DPI` | 150 | rendering |
| `VISUAL_REGION_MAX_DPI` | 300 | rendering |
| `VISUAL_REGION_MAX_SIDE_PX` / `..._MAX_PIXELS` | 4096 / 40 000 000 | bounds checked before rendering and after |
| `VISUAL_REGION_MAX_PNG_BYTES` | 10 MiB | encoded output |

All of them are frozen into the run's `engine_params` snapshot together with
the detector identity (`pdfplumber-regions/0.3.0`) and the renderer identity
(`pypdfium2` + package version + DPI). There is **no per-region wall-clock
timeout**: a native PDFium call cannot be interrupted from Python
reliably, so per-region work is bounded through the deterministic size
bounds above instead (documented limitation).

### 16.6 Provenance and persistence (as implemented)

Per rendered-region asset: `page_number` (1-based), `bbox` (2-decimal rounded
visible-space points), `page_rotation`, `method="rendered_region"`,
`asset_type="unknown"`/`type_source="default"`, PNG MIME/canonical storage
key/`content_sha256`/`file_size_bytes`, `pixel_width`/`pixel_height`, and
candidate warnings (e.g. `sparse_region`). Per run: `source_extraction_id`
+ `input_sha256` (text version binding), `document.sha256` (PDF version
binding), `engine_params` (limits + detector + renderer recipe),
`asset_count`, and a `region_run_stats` warnings entry recording
`candidates_found` / `candidates_filtered` / `regions_rendered` /
`render_failures`. Per-region detection details (method, geometry sources,
object count, algorithm id) live on the candidate DTO; only the run-level
algorithm identity is persisted, since V3 runs use exactly one detector
version.

Run-level funnel counts are persisted as an informational `warnings` entry —
the run schema has no dedicated stats columns and none were added (no
migration). Orphan files between a storage write and the persist transaction
are possible and left in place, consistent with the content-addressed
storage design (§4.5, D9): nothing is ever deleted automatically.

What is **not** persisted per asset (exists only in the in-memory
`RegionCandidate`/`RegionPageGeometry` DTOs during the run): the MediaBox,
the CropBox, the visible page width/height, and per-candidate detection
details (`detection_method`, `geometry_sources`, `object_count`,
per-candidate `algorithm_id`). Only the run-level detector identity is
persisted (`extractor_name`/`extractor_version` + `engine_params`), which is
sufficient today because one V3 run uses exactly one detector version. The
reproducibility recipe stays complete regardless: PDF bytes
(`documents.sha256_checksum`) + page number + bbox + rotation + DPI + engine
version determine the CropBox and every rendered byte.

Minimal contract proposal for a future API (no schema change in this task):
asset responses should expose `page_number`, `bbox`, `page_rotation` plus a
derivation note that the CropBox/page size are recovered deterministically
from the stored PDF via the run's `engine_params` recipe; if geometry ever
must be queryable without the original PDF at hand, the natural extension is
a per-asset `geometry` JSONB column (`{cropbox, mediabox, page_width,
page_height}`) added by a dedicated migration with its own approval.

### 16.7 Known limitations of the implemented V3

- Synchronous invocation only *as of task V3*; the persistent worker and the
  API arrived with task V6 (§17). The V7 frontend shows assets in a
  gallery-only panel; inline placement is still absent.
- Detection is heuristic: tables inside ruling grids may surface as
  `rect_contour` candidates (table extraction is task V5); decorative
  graphics that form compact clusters are indistinguishable from figures and
  are kept with warnings rather than filtered with false confidence.
- No semantic classification, captions, grouping or OCR (tasks V4+).
- pdfplumber is pure Python and slow on large documents; the page/object/
  candidate budgets bound the work.
- `pypdfium2` ships no type stubs; the mypy configuration treats it as an
  untyped external boundary (recorded override in `pyproject.toml`).
- PDFium binaries bundled in the pypdfium2 wheels carry their own license
  terms (BSD-3-Clause for the default pdfium-binaries build); license
  notifications must be included in any distributed build (see §16.8).
- Detection is a greedy single-pass agglomeration over objects sorted by
  `(top, x0)`: each object joins the *first* intersecting cluster, so the
  result depends on the processing order. It is deterministic for a given
  input, but deterministic ≠ optimal — a different order can split or merge
  regions differently.
- False regions and missed illustrations are both possible: decorative
  clusters are kept with warnings rather than filtered with false confidence,
  and visual content without vector or `image` objects (e.g. figures drawn
  purely as shading patterns) is invisible to the detector and simply not
  reported.
- There is no guarantee that one candidate corresponds to one scientific
  figure: panels, plots overlapping caption text and multi-part figures can
  split or merge arbitrarily; caption-based grouping (V4) is not implemented.
- The V2 embedded-raster and V3 rendered-region methods can produce different
  results for the same PDF: V2 stores original encoder bytes with no
  placement, V3 stores rendered crops with visible-space bboxes; neither
  result set is a subset of the other.
- There is no per-region wall-clock timeout (§16.5): a pathological page is
  bounded only by the deterministic object/candidate/size budgets.
- No adjudicated-gold benchmark exists yet (task V8): every quality statement
  about the detector rests on synthetic fixtures, not on a measured corpus.

### 16.8 Installed versions and licenses (verified against `pyproject.toml`
and `uv.lock`, Task 07.4-V3.1)

| Package | Locked version | License | Distribution note |
|---|---|---|---|
| `pypdf` | 7.3.1 | BSD-3-Clause | notice in source/documentation copies |
| `pdfplumber` | 0.11.11 | MIT | notice only |
| `pdfminer-six` (pdfplumber dependency) | 20260107 | MIT | notice only |
| `pypdfium2` | 5.15.2 | Apache-2.0 OR BSD-3-Clause | license of the Python bindings |
| PDFium binaries bundled in `pypdfium2` wheels | per wheel | BSD-3-Clause (default `pdfium-binaries` build) | embedded third-party binaries: any distributed build must ship their license notices |
| `Pillow` | 13.0.0 | MIT-CMU (Pillow License) | notice only |

No dependency version or license was changed by this task.

## 17. V6 implementation status (Task 07.4-V6 — worker + API, implemented)

Status: **implemented**. This section documents what actually exists after
Task 07.4-V6 on top of the unchanged V2/V3 algorithms; captioning (V4),
tables (V5), Reader integration (V7) and the visual benchmark (V8) remain
planned.

### 17.1 What is implemented

- `documents/visuals/worker.py` — `VisualExtractionWorker`: a persistent
  PostgreSQL-backed worker cloning the `DocumentProcessingWorker` structure
  (bounded-concurrency dispatch, recovery, drain) with the
  `TranslationWorker` heartbeat semantics. No message broker; PostgreSQL is
  the single source of truth.
- `documents/visuals/query_service.py` — `VisualQueryService`: read-only,
  `(document_id, ...)`-scoped retrieval of runs, paginated assets, asset
  metadata and stored content (missing physical object → `None` → stable
  404; other storage failures → the centralized 503 handler).
- `documents/visuals/router.py` + `schemas.py` — the REST contract of §17.4;
  public schemas never expose `processing_token`, `lease_expires_at`,
  `error_message`, engine-param hashes, `input_sha256` or `storage_key`, and
  never fabricate a completion percentage (real `status` + persisted
  counters + stable warning entries only).
- Service integration entry points (algorithms unchanged):
  `VisualExtractionService.enqueue_extraction` /
  `RegionExtractionService.enqueue_region_extraction` (race-safe enqueue
  without claiming) and `process_claimed_run` on both services (worker
  entry for an already-claimed run). The historical synchronous
  `run_extraction` / `run_region_extraction` are re-expressed through the
  same phases.
- Repository worker primitives mirroring `TranslationRepository`:
  `list_claimable_run_ids`, `recover_expired_leases`, `release_claim`,
  `reschedule_failed_run` (every transition a single token-guarded
  conditional UPDATE).
- New stable run error codes: `extractor_unavailable` (non-retryable — the
  run's frozen extractor identity cannot be resolved in the current build)
  and `visual_interrupted` (terminal abandonment by lease expiry/shutdown at
  the attempts budget).
- Configuration `VISUAL_WORKER_*` (default disabled, `max_concurrency=1` so
  native PDFium/Pillow work stays single-threaded per process) validated
  with `heartbeat_interval < lease_duration`; `.env.example` updated
  (`.env` untouched).
- **No migration**: the `0010` schema fully supports the lifecycle
  (`status`/`processing_token`/`lease_expires_at`/`attempts`/`warnings`).
### 17.2 Dispatcher and engine resolution

A claimed run carries its frozen `(extractor_name, extractor_version)` and
`engine_params`. Resolution is exact: `pypdf-embedded/0.2.0` →
`VisualExtractionService`, `pdfplumber-regions/0.3.0` →
`RegionExtractionService`. The run executes under the limits **recorded at
enqueue time** (`ExtractionLimits.from_engine_params` /
`RegionExtractionLimits.from_engine_params`), never under newer settings —
the persisted `engine_params` stays the truthful recipe of the produced
assets. An unknown identity or an unparseable snapshot fails the run with
`extractor_unavailable` (mirroring the translation worker's provider
resolution). V2 and V3 are never merged into one extractor; one run always
has exactly one extractor identity.

### 17.3 Transaction boundaries, lease and fencing

- Phase A (claim), heartbeat renewals, recovery, reschedule and release each
  run in their own short transaction that commits immediately; sessions are
  never shared across tasks.
- Phase B (detection/extraction/normalization/rendering/storage) runs in
  `asyncio.to_thread` with **no open transaction** (unchanged from V2/V3).
- Phase C (asset insert + `complete_run`) is one token-guarded transaction:
  a stale attempt whose lease expired or whose token was replaced matches
  zero rows and persists nothing. Orphan files between a storage write and a
  fenced-out persist are never deleted automatically (§4.5/D9).
- Heartbeat failure (zero-row renewal or DB error) abandons the attempt: the
  process task is cancelled and the worker stops treating itself as owner.
- Retry policy: `attempts` increments once per successful claim; retryable
  codes `{storage_error, pdf_read_failed, visual_extraction_unexpected}`
  requeue the run (`failed` → `pending`, error fields kept as the requeue
  reason) while `attempts < max_attempts`; everything else stays `failed`.
  Requeue/resume is a full re-run: assets are append-only and each attempt
  persists at most one Phase C transaction.

### 17.4 API contract (mounted under `/api/v1/documents`)

```text
POST /{document_id}/extractions/{extraction_id}/visual-runs/embedded-raster
     -- enqueue one V2 run; 202 created / 200 reused active run (§4.1 dedupe)
POST /{document_id}/extractions/{extraction_id}/visual-runs/rendered-region
     -- enqueue one V3 run; same 202/200 semantics, separate dedupe key
GET  /{document_id}/visual-runs
     -- run history, newest first (id DESC); 404 unknown document
GET  /{document_id}/visual-runs/{run_id}
     -- one run; 404 when foreign or missing
GET  /{document_id}/visual-runs/{run_id}/assets?page=&per_page=
     -- paginated assets (page ≥ 1, per_page 1..100) in the deterministic
     -- reading order (§4.2); 404 when the run is foreign or missing
GET  /{document_id}/visual-assets/{asset_id}
     -- asset metadata incl. the bbox coordinate contract (§16.3.1)
GET  /{document_id}/visual-assets/{asset_id}/content
     -- stored bytes with the persisted Content-Type; 404 for a foreign
     -- asset or a missing physical object; other storage failures → 503
```

Error mapping: `VisualDocumentNotFoundError` → 404,
`VisualSourceExtractionMismatchError` → 404 (indistinguishable from a
missing document/extraction so ownership never leaks),
`VisualRunConflictError` → 409. The public `bbox` contract is documented in
`documents/visuals/schemas.py` and §16.3.1; the CropBox/MediaBox remain
**not persisted** — geometry is recovered deterministically from the stored
PDF via the run's `engine_params` recipe (the §16.6 proposal stands).

### 17.5 Known limitations of the implemented V6

- Worker disabled by default; enqueued runs stay `pending` until it is
  enabled. The synchronous service paths remain available for scripts/tests.
- Reader integration arrived later as the gallery-only V7 panel (no inline
  placement into text blocks); see README "Task 07.4-V7".
- Resume is a full re-run of the attempt (no per-asset resume): an attempt
  cancelled mid-Phase-B redoes the whole document scan on the next claim.
- `max_concurrency > 1` would run PDFium renders concurrently across
  documents; the default of 1 avoids that (PDFium is documented as not
  thread-safe).
- Orphan content-addressed objects from fenced-out attempts accumulate as
  documented (§4.5/D9): nothing is deleted automatically.
