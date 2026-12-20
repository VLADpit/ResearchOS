# ResearchOS

**ResearchOS** is an evidence-grounded, AI-assisted scientific research platform. Its goal is to help researchers discover scientific publications, process research documents, retrieve evidence, compare findings, identify limitations and research gaps, and produce traceable research reports.

The project is developed as a **modular monolith** with clear boundaries between API, application services, data persistence, and external research providers.

> **Current state:** Backend MVP (Task 06.8) end-to-end pipeline
> Paper Discovery → Open Access PDF discovery/download → Upload → Text
> Extraction → Structural Segmentation → Reader → optional Translation →
> Verified Results, plus Task 07.2 — Research Reader, Open Access Acquisition
> & Processing UX. The React workspace lives in `frontend/` (library, paper
> search, paper detail with OA acquisition, document pipeline stages, the
> structured-text reader with EN/RU modes, the visual assets panel and
> translation provider settings) and ships as a Windows desktop application
> through the Tauri 2 shell with a supervised frozen backend sidecar
> (Task 07.5).

---

## Project goals

ResearchOS is being developed towards the following capabilities:

- Discover scientific publications from external scholarly sources.
- Normalize publication metadata into a provider-independent format.
- Store and manage a local research library.
- Process scientific documents and extract structured information.
- Retrieve relevant evidence from research materials.
- Compare methods, findings, and limitations across publications.
- Produce research summaries with traceable references.
- Evaluate the reliability and evidence coverage of generated research outputs.

Research integrity is a core design principle: factual claims in future research reports should be traceable to their sources. Unsupported claims, interpretations, and hypotheses must be distinguishable.

## Current implementation status

### Sprint 0 — Engineering foundation

Implemented:

- Python project structure using `src/` layout.
- FastAPI application foundation.
- Pydantic Settings configuration.
- Asynchronous SQLAlchemy 2 integration.
- PostgreSQL database configuration.
- Alembic migration infrastructure.
- Dockerfile and Docker Compose.
- Health and readiness endpoints.
- Pytest, Ruff, and mypy configuration.
- GitHub Actions CI with PostgreSQL service and migration validation.

### Sprint 1 — Paper Discovery

Implemented foundation:

- Provider-independent `Paper` database model.
- Initial Alembic migration for the `papers` table.
- `InternalPaperDTO` as the normalized publication representation.
- `PaperProvider` abstraction.
- Initial OpenAlex API integration.
- OpenAlex response validation and metadata normalization.
- Optional OpenAlex API key configuration.
- Mock-based provider tests.
- `PaperRepository` with conflict-tolerant bulk persistence.
- `PaperService` coordinating provider and repository with explicit transactions.
- REST API for searching and managing the local paper library.
- Centralized exception handlers mapping domain errors to HTTP responses.
- PostgreSQL integration tests for persistence and deduplication.

In progress:

- OpenAlex provider hardening.

### Sprint 2 — Document Processing (foundation only)

Implemented:

- `Document` and `ExtractionResult` SQLAlchemy ORM models.
- Alembic migration `0002_create_documents_tables` for the `documents` and
  `extraction_results` tables, with deduplication, status CHECK and
  CHECK-constraint protections.
- Content-addressed file storage abstraction (`StorageAdapter`) with a local
  filesystem implementation, SHA-256 verification, atomic writes and a
  persistent Docker volume.
- `DocumentService` PDF ingestion (validation, streaming SHA-256, non-blocking
  file I/O in a worker thread) and the Document API (upload, list, retrieval).
- PDF extraction engine (`src/researchos/documents/extraction/`): a synchronous,
  infrastructure-free parser layer.
- `DocumentProcessingService` (`src/researchos/documents/processing/`):
  coordinates one processing run (storage read → extraction →
  `ExtractionResult` persistence → status update) and supports externally
  claimed ownership (`processing_token`) for worker-driven attempts.
- Persistent PostgreSQL-backed processing worker
  (`src/researchos/documents/processing/worker.py`): polls `pending`
  documents, claims them atomically, processes them with bounded concurrency,
  renews processing leases, recovers abandoned attempts after crashes and
  retries retryable failures up to three automatic attempts. Disabled by
  default (`WORKER_ENABLED=false`).

### Document Structuring

Implemented (`src/researchos/documents/structuring/`):

- `DocumentStructurer` protocol and heuristic-segmenter v0.1.0 implementation
  (`heuristics/`: heading detector, paragraph splitter, section classifier).
- DTOs with provenance spans referencing exact page text (`SourcePageDTO`,
  `SourceSpan`, `SectionDTO`, `ParagraphDTO`).
- `StructuredExtraction` ORM model + Alembic migration
  `0005_create_structured_extractions`; append-only artifacts deduplicated by
  source extraction + structurer name/version/input hash.
- Idempotent `POST .../structure` endpoint plus list/latest/by-id retrieval
  endpoints (see Document API table below).

### EN→RU Translation Engine (implemented: persistence, service, worker, API)

Contract: `docs/translation_design.md`. The module lives entirely in
`documents/translation/`:

- Persistence: `TranslationRun` + `TranslatedSegment` tables
  (migration `0006_create_translation_tables`), append-only immutable
  segments, race-safe enqueue dedupe via a partial unique index.
- `TranslationProvider` abstraction with an OpenAI-compatible HTTP provider
  (`httpx`, no vendor SDK). Runtime material (base URL, model, timeout, API
  key) is stored per provider in `translation_provider_settings`
  (migration `0011_provider_settings`; the API key only as a Fernet
  ciphertext, master key never in PostgreSQL) and is never part of any run
  snapshot or hash.
- Active-provider selection (Task T4.2-B) is a persisted operator choice
  (`translation_provider_settings.is_active`, migration
  `0012_active_provider`, at most one active row) managed via
  `POST /api/v1/documents/translation/providers/{provider_name}/activate`.
  Enqueue and the worker read it from the database — `LOCAL_TRANSLATION_ENABLED`
  no longer selects providers (it remains only the explicit consent gate for
  spawning the local model). A missing/invalid active configuration makes
  enqueue fail with HTTP 503 without creating a run; the worker fails a run
  whose stored provider configuration is absent with the terminal
  `provider_configuration` error code.
- Local provider (Task T3): the hash-verified Qwen3-1.7B Q8_0 checkpoint
  served by a long-lived loopback-only `llama-server` process
  (`LOCAL_TRANSLATION_ENABLED`, default disabled — enabling it is the
  explicit consent to load the model). `providers/local_llama.py` reuses the
  same OpenAI-compatible contract, so runs, validation, retry and resume are
  identical; see `docs/translation_local_provider_t3.md`.
- `TranslationService` (phased enqueue/segment processing) and a separate
  PostgreSQL-backed `TranslationWorker`
  (`TRANSLATION_WORKER_ENABLED`, default disabled) with claim/lease/retry,
  resume-from-first-missing-segment and a completeness/integrity gate.
- REST API (see Document API table above): `POST .../translate` returns 202
  for a new run and 200 for a reused identical active run; run history, run
  status and paginated segments never expose processing tokens, leases, raw
  error text or provider secrets.
- Settings secrets are protected by a Fernet master key that is never stored
  in PostgreSQL: the `TRANSLATION_SETTINGS_MASTER_KEY` environment variable
  always takes precedence; on Windows the backend provisions a DPAPI-protected
  key file under `%APPDATA%\ResearchOS\translation-master.key` automatically
  on first start (create-only: an existing, stale or corrupt file is never
  overwritten, and concurrent first starts publish exactly one key). On
  non-Windows platforms the environment variable is required.

### Task 07.4-V1 — Visual Assets foundation (implemented: persistence only)

Contract: `docs/visual_assets_design.md` §4–§5, §13 (V1). The module lives in
`documents/visuals/`; the V1 task itself provided the persistence foundation
only (the extractors and synchronous services were added later by the V2/V3
tasks, and the worker + HTTP API by task 07.4-V6 below):

- Storage contract extended with an allowlisted physical extension
  (`pdf`/`png`/`jpeg`, default `pdf`): `StorageAdapter.save(..., extension=...)`,
  `open_read`/`exists` and `build_storage_key` stay fully backward
  compatible for every existing PDF call site; keys remain derived only from
  validated SHA-256 digests, so path traversal is impossible by construction.
- Persistence: `VisualExtractionRun` (mutable worker lifecycle) +
  `VisualAsset` (immutable append-only artifacts) tables
  (migration `0010_create_visual_extraction_tables`), race-safe enqueue
  dedupe via the `uq_visual_runs_active_dedupe` partial unique index, and
  insert/read-only repositories. Captions, worker and API
  are planned follow-up tasks (V4–V6).

### Task 07.4-V2 — Embedded raster extraction (implemented: synchronous service)

Contract: `docs/visual_assets_design.md` §6.1, §15 (V2). Extends
`documents/visuals/` with the working extraction pipeline
`PDF → pypdf discovery → Pillow normalization → StorageAdapter → VisualAsset`:

- `EmbeddedRasterExtractor`: pypdf `page.images` discovery with per-item
  error isolation, XObject-identity dedupe (`(idnum, generation)`; objects
  without reliable identity are never merged), non-displayed images skipped
  with warnings; no bbox is ever fabricated.
- `ImageNormalizer`: format verified from decoded content (PNG/JPEG only),
  canonical PNG storage (lossless, alpha-preserving), EXIF orientation
  applied; configurable resource limits (source size, side/pixel caps,
  normalized size, assets per run) with Pillow decompression-bomb protection
  kept enabled and converted to controlled errors.
- `VisualExtractionService.run_extraction`: synchronous, phased lifecycle
  (claim transaction → blocking worker thread → token-guarded persist
  transaction); per-image failures become run-level warnings, only
  source/storage failures fail the run; re-runs append new runs.
- Dependency added: Pillow 13.0.0 (required by pypdf image decoding).
  Worker/API integration arrived with task 07.4-V6 below.

### Task 07.4-V3 — PDF geometry & region rendering (implemented: synchronous service)

Contract: `docs/visual_assets_design.md` §6.2, §16 (V3). Extends
`documents/visuals/` with the pipeline
`PDF → pdfplumber geometric analysis → candidate regions → validation → pypdfium2 rendering → PNG → StorageAdapter → VisualAsset`:

- `RegionDetector` (pdfplumber): deterministic single-pass greedy clustering
  of `rects`/`lines`/`curves`/`images` into candidate visual regions with
  false-positive filters (page decoration rules, tiny/page-filling/text-
  dominant regions, duplicate merging, embedded-image geometry already
  covered by V2). A candidate is never a semantic claim (no plot/chart/
  diagram classification).
- Coordinates: PDF points, top-left origin, absolute within the MediaBox and
  already rotated into the page's visible orientation (pdfplumber-native);
  persisted bbox order is `[x0, y0, x1, y1]`, rounded to 2 decimal places
  (rendering itself uses full precision). The CropBox is recorded per
  candidate in the detection DTO (not persisted; recoverable from the
  immutable PDF). Rendering converts them to pypdfium2 crop margins without
  mixing coordinate systems. The full contract, including test-confirmed
  tolerances (±1 pt detection, ±2 px rendering), is fixed in
  `docs/visual_assets_design.md` §16.3.1.
- `RegionRenderer` (pypdfium2): deterministic region crop rendering to
  canonical PNG (default 150 DPI, capped at 300 DPI), bounded output side/
  pixel/size limits checked before rendering, per-region error isolation,
  all PDFium handles closed.
- `RegionExtractionService.run_region_extraction`: separate synchronous run
  type (`extractor_name="pdfplumber-regions"`) from the V2 embedded runs;
  same phased transaction discipline; per-region failures are partial
  warnings; re-runs append new runs (append-only, deterministic checksums).
- Dependencies added: pdfplumber 0.11.11 (MIT) and pypdfium2 5.15.2
  (Apache-2.0 OR BSD-3-Clause; bundled PDFium binaries carry their own
  licenses). Worker/API integration arrived with task 07.4-V6 below.

The V2 and V3 methods are independent: an `embedded_raster` run (V2) and a
`rendered_region` run (V3) over the same PDF may legitimately produce
different results, and a completed `VisualExtractionRun` never means "all
visual material was extracted automatically" — it reports only what its own
extractor kind found under its frozen engine params. Region detection is
heuristic (no semantic classification, one candidate is not guaranteed to be
one scientific figure).

### Task 07.4-V6 — Visual Assets worker & API (implemented: async runs + REST)

Contract: `docs/visual_assets_design.md` §9, §17 (V6). Adds asynchronous
execution and the public REST surface for the existing V2/V3 services:

- `VisualExtractionWorker` (`documents/visuals/worker.py`): a persistent
  PostgreSQL-backed worker (same claim/lease/heartbeat/fencing/recovery
  pattern as the processing and translation workers, no broker). It dispatches
  claimed runs by their frozen extractor identity — `pypdf-embedded` → V2
  service, `pdfplumber-regions` → V3 service — and executes each run under
  the limits recorded at enqueue time (`engine_params`), never under newer
  settings. Unknown extractor identities fail the run with the stable
  non-retryable `extractor_unavailable` code. Disabled by default
  (`VISUAL_WORKER_ENABLED=false`).
- Transaction discipline: short transactions for claim/heartbeat/persist;
  PDF parsing, decoding and rendering run in `asyncio.to_thread` with no open
  transaction; Phase C (asset insert + completion) is token-guarded, so a
  stale worker that lost its lease persists nothing. Retryable failure codes
  (`storage_error`, `pdf_read_failed`, `visual_extraction_unexpected`) requeue
  the run while the attempts budget remains; per-image/per-region failures
  stay warnings and never fail the run; orphan files are never deleted.
- API services: `enqueue_extraction` / `enqueue_region_extraction` (race-safe
  enqueue without claiming) and `process_claimed_run` (worker entry) on the
  existing V2/V3 services; a read-only `VisualQueryService` for scoped
  retrieval.
- REST endpoints (see Document API table): two enqueue routes (202 new / 200
  reused active run), run history/status, paginated per-run assets, asset
  metadata and the stored-content route. Responses never expose worker
  tokens, leases, raw error text, engine internals or storage keys; the
  `bbox` contract (PDF points, top-left origin, visible rotated orientation,
  MediaBox-absolute, `[x0, y0, x1, y1]`, 2-decimal rounding) is documented in
  `documents/visuals/schemas.py` and design §16.3.1.
- No Reader integration yet (superseded by task V7 below); captioning, tables
  and the visual benchmark remain planned (V4/V5/V8).

### Task 07.4-V7 — Reader Visual Integration (implemented: frontend)

Contract: `docs/visual_assets_design.md` §10, §17.4. Integrates the V2/V3
visual assets into the existing Research Reader (frontend only; no backend
algorithms, models or migrations changed):

- Extraction status panel in the Reader (`features/reader/VisualAssetsPanel`):
  separate launch actions for the V2 embedded-raster and V3 rendered-region
  runs (explicit user action only, backend dedupe per §4.1), live status from
  the persisted run fields (`status`, `attempts`, `asset_count`), manual retry
  after a failed run, and honest empty/error/loading states.
- Per-method galleries of the newest completed run with server-side
  pagination (`page`/`per_page`), thumbnails carrying page number, asset type,
  warning count, and a zoom modal with the asset provenance (page, ordinal,
  type source, pixel size, MIME/size, `bbox` under the §16.3.1 contract or an
  explicit "not determined", PDF xref, content hash prefix, warning codes).
- Provenance honesty: assets are **gallery-only** — the current contract
  carries no confirmed section/paragraph placement (caption association is
  planned V4), so no asset-to-paragraph link is invented or displayed.
- Tauri: asset bytes are fetched as Blobs and rendered via `blob:` object
  URLs; `tauri.conf.json` CSP `img-src` extended to `blob:` (the backend
  origin was already allowed in `connect-src`).
- Reading modes (original/translation/parallel) are untouched: the panel has
  its own query and never refetches or hides on mode switches.

### Task 07.2 — Research Reader, Open Access acquisition & processing stages

- Open Access acquisition (`src/researchos/documents/openaccess/`): candidate
  discovery from stored `Paper.raw_metadata` (`best_oa_location` /
  `locations[].pdf_url`), SSRF safety validation (scheme, credentials,
  resolved IPs, per-redirect revalidation) and a bounded streaming downloader
  (50 MiB cap, PDF signature) reusing `DocumentService` ingestion and
  content-addressed storage; origin and sanitized source URL are persisted.
- Observable processing stages: `documents.processing_stage` +
  `stage_started_at` (migration `0007_progress_origin`, reversible) written
  only on real transitions (`queued → extracting → structuring →
  completed/failed`); lease/fencing/retry semantics unchanged. With the
  worker enabled, structuring runs automatically after every successful
  extraction inside the same attempt.
- Manual reprocessing: `POST /api/v1/documents/{id}/reprocess` requeues an
  unowned `failed` document without destroying previous artifacts.
- Frontend research reader (`/papers/:paperId/documents/:documentId/reader`):
  table of contents from real section identifiers, EN/RU/parallel modes,
  segment matching by artifact coordinates `(section_id, kind,
  paragraph_index)` (never text comparison), persistent server-backed reading
  position (debounced PUT, restored by stable coordinates and pinned to the
  loaded structuring artifact; stale positions are never auto-restored),
  paginated segment loading, explicit translation enqueue with terminal-state
  handling, provenance page numbers and processing/warning states.
- Per-segment validation preserves structure, formulas, numbers, citation
  markers and provenance offsets; glossary snapshots are request-level and
  frozen with the run.

This is the only sanctioned LLM-backed feature; LangChain/LangGraph, Qdrant,
and microservices remain out of scope.

### Document Processing Worker

The worker is the automatic trigger for `DocumentProcessingService`.
PostgreSQL is the source of truth: there is no in-memory queue and no
external broker (no Redis/Celery/Kafka). One worker loop runs per
application instance and is started by the application lifespan only when
`WORKER_ENABLED=true` (default: disabled, so tests and development instances
never start background work accidentally; enable it in production deployments
via the `WORKER_*` environment variables, see `.env.example`).

Worker lifecycle and guarantees:

- **Atomic claim** — each pass selects up to `WORKER_MAX_CONCURRENCY -
  active` `pending` ids and claims each with a single conditional UPDATE
  (`WHERE status='pending' AND processing_token IS NULL`), writing a unique
  `processing_token`, `attempts = attempts + 1` and a lease deadline. Two
  concurrent workers can never claim the same document.
- **Ownership contract** — the worker passes its token to
  `process_document(document_id, processing_token=token)`; the service only
  verifies ownership (status `processing` + matching token) and never
  acquires a second token, so worker and service cannot compete for the same
  attempt. Success and failure persistence are token-guarded: a stale worker
  cannot persist an `ExtractionResult` or a failed outcome.
- **Lease and crash recovery** — every attempt renews `lease_expires_at`
  (every third of `WORKER_LEASE_DURATION_SECONDS`) guarded by id + status +
  token; a failed renewal means the attempt abandons ownership. Each worker
  pass atomically recovers expired-lease attempts: the stale token is
  invalidated and the document returns to `pending` (below the retry budget)
  or moves to `failed` (budget exhausted).
- **Retry policy** — `attempts` increments exactly once per successful claim.
  Retryable failure codes (`storage_error`, `pdf_read_failed`,
  `pdf_extraction_failed`, `extraction_unexpected`) requeue the document to
  `pending` while `attempts < WORKER_MAX_ATTEMPTS` (default 3); the delay
  between automatic retries is bounded by the poll interval. Non-retryable
  codes (`storage_object_missing`, `storage_checksum_mismatch`,
  `pdf_invalid`, `pdf_encrypted`) and exhausted budgets stay `failed`.
  Previous successful `ExtractionResult` rows survive every failure.
- **Transaction boundaries** — claims, renewals, recovery, reschedules and
  releases are short single-statement transactions with their own sessions;
  no transaction is held while files are read or the PDF parser runs
  (extraction executes via `asyncio.to_thread` inside the service).
- **Graceful shutdown** — `stop()` stops polling, lets active attempts finish
  within `WORKER_DRAIN_TIMEOUT_SECONDS`, then cancels the remainder and
  releases their claims, so cancellation never leaves a valid lease behind.

### Document Processing Service

`DocumentProcessingService` (injected `AsyncSession`, `StorageAdapter`,
`PdfExtractor`) processes one document at a time and persists its
extraction result. It is invoked either explicitly (self-claiming mode) or by
the persistent processing worker, which claims `pending` documents
atomically (moving them to `processing` with an ownership token) and calls
the service with that token.

Processing lifecycle (three explicit phases, no transaction held during I/O):

1. **Phase A** — load the Document, validate its status and atomically claim
   processing ownership by writing a unique `processing_token` (only allowed
   while the document is unowned) in one short transaction. Accepted input
   statuses: `processing` (worker-claimed) and `completed` (explicit
   reprocessing). `pending`, `uploaded` and `failed` are rejected with
   `InvalidDocumentStatusError`.
2. **Phase B** — read the stored object and run the extractor in a worker
   thread (`asyncio.to_thread`), outside any database transaction; the file
   stream is closed deterministically.
3. **Phase C** — in one short transaction, insert a new `ExtractionResult`
   and mark the Document `completed`, guarded by the same ownership token;
   the token and stale error fields are cleared in the same commit. A stale
   or stolen token matches zero rows, so both writes roll back together.

Mutual exclusion is enforced by the `documents.processing_token` column, not
by status alone: two concurrent reprocessing attempts of a `completed`
document cannot both succeed, because the second claim finds the token
already set (`DocumentStateConflictError` before extraction starts) and a
stale attempt whose token was replaced cannot persist an
`ExtractionResult`. Both terminal transitions (success and failure) clear
the token, releasing ownership for the next attempt.

Failure semantics: storage and extraction failures record a stable
`error_code` (`storage_object_missing`, `storage_checksum_mismatch`,
`storage_error`, `pdf_invalid`, `pdf_encrypted`, `pdf_read_failed`,
`pdf_extraction_failed`, `extraction_unexpected`) and a safe generic message
on the Document, never an `ExtractionResult`, and raise
`ExtractionFailedError`. Previous successful `ExtractionResult` rows are
append-only and survive later failures; every successful run (including
reprocessing) appends a new row. Persistence failures propagate unchanged
and are never disguised as parsing failures.

### PDF Extraction Engine

The extraction engine is an isolated, parser-independent layer. It does not
run automatically after upload: documents remain in `pending` status until a
future processing worker invokes an extractor.

- **Interface** — `PdfExtractor` (`typing.Protocol`) in
  `extraction/base.py`: a single synchronous method
  `extract(content: BinaryIO) -> ExtractedDocumentDTO`. Extractors must not
  touch the database, storage, document status, HTTP or FastAPI; a future
  worker can run them in a thread pool or a separate process.
- **Current implementation** — `PypdfExtractor` backed by `pypdf`, returning:
  - per-page text in original order (1-based page numbers, empty pages kept);
  - JSON-safe metadata (`title`, `author`, `subject`, `creator`, `producer`,
    `creation_date`, `modification_date`; absent fields are `None`);
  - the actual installed parser version (never hardcoded);
  - structured warnings with stable codes: `page_empty`, `page_no_text`,
    `page_extraction_failed`, `metadata_missing`.
- **DTO** — `ExtractedDocumentDTO` (`parser_name`, `parser_version`,
  `page_count`, `extracted_metadata`, `pages`, `warnings`) maps directly onto
  the `ExtractionResult` columns and serializes to JSONB-compatible payloads
  via `dataclasses.asdict`.
- **Errors** — `PdfExtractionError` base with `InvalidPdfError`,
  `EncryptedPdfError` (no password guessing) and `PdfReadError`; encrypted or
  unreadable PDFs raise instead of returning partial results, while
  single-page extraction failures degrade to warnings.

### Document API

Implemented endpoints (versioned under `/api/v1`):

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/api/v1/papers/{paper_id}/documents` | Upload a PDF for an existing paper |
| `GET` | `/api/v1/papers/{paper_id}/open-access` | Discover Open Access PDF locations from stored provider metadata |
| `POST` | `/api/v1/papers/{paper_id}/documents/open-access` | Download one discovered Open Access PDF and attach it (SSRF-safe, streamed, 50 MiB cap) |
| `POST` | `/api/v1/documents/{document_id}/reprocess` | Requeue a failed document for user-initiated reprocessing (202) |
| `GET` | `/api/v1/papers/{paper_id}/documents` | List documents attached to a paper |
| `GET` | `/api/v1/documents/{document_id}` | Retrieve one document by ID |
| | `GET` | `/api/v1/documents/{document_id}/extraction` | Latest successful extraction result |
| | `GET` | `/api/v1/documents/{document_id}/extractions` | Extraction run history (newest first) |
| | `GET` | `/api/v1/documents/{document_id}/extractions/{extraction_id}` | One specific extraction result |
| | `POST` | `/api/v1/documents/{document_id}/extractions/{extraction_id}/structure` | Run structural segmentation over one extraction result (idempotent) |
| | `GET` | `/api/v1/documents/{document_id}/structured-extractions` | Paginated list of stored structuring artifacts (summaries, newest first) |
| | `GET` | `/api/v1/documents/{document_id}/structured-extractions/latest` | Latest structuring artifact or `{"available": false}` |
| | `GET` | `/api/v1/documents/{document_id}/structured-extractions/{structured_extraction_id}` | One specific structuring artifact with its full payload |
| | `POST` | `/api/v1/documents/{document_id}/structured-extractions/{extraction_id}/translate` | Enqueue an EN→RU translation run (202 new / 200 reused active run) |
| | `GET` | `/api/v1/documents/{document_id}/structured-extractions/{extraction_id}/translations` | Translation run history for one artifact (newest first) |
| | `GET` | `/api/v1/documents/{document_id}/translations/{run_id}` | One translation run status with progress and safe error info |
| | `GET` | `/api/v1/documents/{document_id}/translations/{run_id}/segments` | Paginated translated segments in deterministic total order |
| | `GET` | `/api/v1/documents/translation/providers` | List translation provider settings (non-secret fields only) and the persisted active provider |
| | `PUT` | `/api/v1/documents/translation/providers/{provider_name}/config` | Create or fully replace one provider's settings (API key stored encrypted only) |
| | `DELETE` | `/api/v1/documents/translation/providers/{provider_name}/config` | Delete one provider's settings (the active provider is protected, 409) |
| | `POST` | `/api/v1/documents/translation/providers/{provider_name}/activate` | Persist the active-provider choice used by fresh translation enqueues |
| | `POST` | `/api/v1/documents/translation/providers/{provider_name}/test-connection` | Probe provider connectivity cheaply without saving anything |
| | `POST` | `/api/v1/documents/{document_id}/extractions/{extraction_id}/visual-runs/embedded-raster` | Enqueue a V2 embedded-raster visual run (202 new / 200 reused active run) |
| | `POST` | `/api/v1/documents/{document_id}/extractions/{extraction_id}/visual-runs/rendered-region` | Enqueue a V3 geometric region detection + rendering run |
| | `GET` | `/api/v1/documents/{document_id}/visual-runs` | Visual run history for a document (newest first) |
| | `GET` | `/api/v1/documents/{document_id}/visual-runs/{run_id}` | One visual run status with safe error info |
| | `GET` | `/api/v1/documents/{document_id}/visual-runs/{run_id}/assets` | Paginated visual assets of one run (deterministic reading order) |
| | `GET` | `/api/v1/documents/{document_id}/visual-assets/{asset_id}` | One visual asset metadata (bbox contract per design §16.3.1) |
| | `GET` | `/api/v1/documents/{document_id}/visual-assets/{asset_id}/content` | Stored asset bytes with the persisted Content-Type (404 when the object is missing) |
#### `POST /api/v1/papers/{paper_id}/documents`

Accepts `multipart/form-data` with a single `file` field:

```powershell
curl.exe -F "file=@paper.pdf" http://localhost:8000/api/v1/papers/1/documents
```

- The file content is signature-validated as PDF; the client-provided
  content type is informational only.
- Maximum upload size: 50 MiB (enforced while streaming).
- The same PDF uploaded twice for the same paper is rejected as a duplicate;
  the same PDF for different papers is allowed and reuses one physical
  object.
- After a successful upload the document receives `pending` status; with
  `WORKER_ENABLED=true` the processing worker extracts its text automatically.

Status codes:

| Status | Meaning |
|---|---|
| 201 | Document created (`status: "pending"`) |
| 404 | Paper not found |
| 409 | Duplicate document for this paper |
| 413 | File exceeds the 50 MiB limit |
| 415 | File is not a PDF |
| 422 | Empty or otherwise invalid upload |
| 503 | Document storage infrastructure unavailable |

Responses never expose physical storage paths or internal storage keys.

#### Document processing status

`GET /api/v1/documents/{document_id}` returns the document with its client-facing
processing state (`status`, `processing_stage`, `stage_started_at`, `attempts`,
`error_code`, `origin`, `source_url`, timestamps). Internal
ownership data (`processing_token`, `lease_expires_at`), storage keys and raw
error text are never exposed.

`processing_stage` complements `status` with the pipeline stage the worker is
currently in (`queued`, `extracting`, `structuring`, `completed`, `failed`;
`downloading` is reserved for future automatic acquisition paths). Stages are
written only on real transitions, so clients render honest stage labels and
elapsed time instead of fabricated percentages. With `WORKER_ENABLED=true`
every successful extraction is automatically followed by the structuring stage
within the same worker attempt.

Failed documents can be requeued by the user via
`POST /api/v1/documents/{document_id}/reprocess` (404 unknown document, 409
when the document is not an unowned `failed` document); previous artifacts are
never destroyed.

`status` semantics:

| Status | Meaning |
|---|---|
| `uploaded` | Accepted and stored, not yet queued for processing |
| `pending` | Waiting for a worker to claim it for processing |
| `processing` | Currently owned by a worker attempt |
| `completed` | The latest processing attempt completed successfully |
| `failed` | The latest attempt failed or exhausted its retries |

**Important:** `status` describes only the *latest* attempt. Extraction results
are append-only, so a document whose latest status is `failed` may still have
historical successful extraction results — those remain retrievable through the
extraction endpoints below.

#### `GET /api/v1/documents/{document_id}/extraction`

Returns the latest **successful** extraction result of a document:

```powershell
curl.exe http://localhost:8000/api/v1/documents/1/extraction
```

- 404 when the document does not exist.
- When no successful extraction exists yet (still `pending`/`processing`, or
  every attempt so far failed), the response is HTTP 200 with
  `{"available": false, "extraction": null}`.
- Otherwise the newest successful run is returned, regardless of the document's
  current status (a later `failed` attempt never hides it).

Full-result payload (maps 1:1 onto the persisted extraction record):

```json
{
  "available": true,
  "extraction": {
    "id": 7,
    "document_id": 1,
    "parser_name": "pypdf",
    "parser_version": "5.1.0",
    "run_at": "2026-01-01T12:00:00Z",
    "page_count": 2,
    "extracted_metadata": {"title": "Paper", "author": null},
    "pages": [
      {"page_number": 1, "text": "extracted text"},
      {"page_number": 2, "text": ""}
    ],
    "warnings": [
      {"code": "page_empty", "message": "page has no content", "page_number": 2}
    ]
  }
}
```

Empty pages are preserved (empty `text`, never dropped), warnings are never
discarded, and page order matches the original PDF (1-based page numbers).

#### `GET /api/v1/documents/{document_id}/extractions`

Lists all successful extraction runs of a document, newest first
(`run_at DESC, id DESC`):

```powershell
curl.exe http://localhost:8000/api/v1/documents/1/extractions
```

- 404 when the document does not exist.
- The history schema is compact — run metadata only, no page-level content:
  `{"items": [{"id": 8, "document_id": 1, "parser_name": "pypdf",
  "parser_version": "5.1.0", "run_at": "...", "page_count": 2}], "total": 2}`.
- No pagination: extraction runs are append-only and a document typically has
  only a handful of them (one per successful run or reprocessing).

#### `GET /api/v1/documents/{document_id}/extractions/{extraction_id}`

Retrieves one specific historical result with the full payload described above.
404 when the document or extraction does not exist, or when the extraction
belongs to a different document (the lookup is scoped to the document id).

Extraction responses never expose internal storage paths, processing tokens or
lease data.

### Paper Discovery API

Implemented endpoints (versioned under `/api/v1`):

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/api/v1/papers/search` | Search external scholarly sources and persist results |
| `GET` | `/api/v1/papers` | List locally stored papers; server-side filters `q` (title/DOI search), `is_favorite`, `read_status`, `sort` (`newest`/`oldest`/`title`/`year_desc`/`year_asc`); `total` reflects the filtered set |
| `GET` | `/api/v1/papers/{paper_id}` | Retrieve a paper by local ID |

### Workspace API (personal library state and reading position)

User-owned state lives in separate tables referencing `papers.id` (Tasks
07.3-T1 / 07.3-T2); bibliographic provider metadata stays immutable.

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/api/v1/papers/{paper_id}/library-state` | Favorite flag and read status (defaults when never saved) |
| `PATCH` | `/api/v1/papers/{paper_id}/library-state` | Partially update `is_favorite` / `read_status` |
| `GET` | `/api/v1/papers/library-states?paper_ids=1&paper_ids=2` | Batch library states of up to 100 papers in one request (no N+1); missing state rows come back as defaults, unknown IDs are omitted |
| `GET` | `/api/v1/papers/{paper_id}/reading-position` | Saved reading position or `null` |
| `PUT` | `/api/v1/papers/{paper_id}/reading-position` | Save or fully replace the reading position |
| `DELETE` | `/api/v1/papers/{paper_id}/reading-position` | Delete the saved position (idempotent) |

The reading position is one row per paper, pinned to a concrete
`structured_extraction_id`:

```json
{
  "document_id": 1,
  "structured_extraction_id": 3,
  "section_id": "sec-...",
  "paragraph_index": 4
}
```

PUT validates the whole chain (paper → document → structuring artifact →
section → paragraph): 404 for an unknown paper/document/artifact, 422 for a
foreign document, an unknown section, an out-of-range or negative paragraph
index. A position saved against an older structuring artifact is returned by
GET unchanged and stays in the database; the reader refuses to restore it
into a newer artifact version and shows a safe notice instead.

#### `POST /api/v1/papers/search`

Request body:

```json
{
  "query": "quantum machine learning",
  "page": 1,
  "per_page": 20
}
```

- `query`: non-empty, whitespace-only queries are rejected.
- `page`: integer, minimum 1, default 1.
- `per_page`: integer, 1..100, default 20.

The search calls the external provider, persists the results, and returns
them. An empty provider result returns HTTP 200 with `"items": []`.

#### `GET /api/v1/papers?page=1&per_page=20`

Returns the locally persisted library with the same pagination limits.
`total` is the number of records in the local database (for searches it is
the provider-reported match count).

#### Response structure

Search and list responses use the pagination envelope:

```json
{
  "items": [
    {
      "id": 1,
      "source": "openalex",
      "external_id": "W123456789",
      "title": "Example paper",
      "doi": "10.xxxx/example",
      "publication_year": 2025,
      "publication_date": "2025-03-15",
      "abstract": "Example abstract",
      "authors": [{"name": "Example Author", "author_id": "A123"}],
      "created_at": "2026-12-14T10:00:00Z",
      "updated_at": "2026-12-14T10:00:00Z"
    }
  ],
  "total": 1250,
  "page": 1,
  "per_page": 20
}
```

`GET /api/v1/papers/{paper_id}` returns a single paper object. Raw provider
metadata (`raw_metadata`) is never exposed.

#### Error status codes

| Status | Meaning |
|---|---|
| 404 | Paper not found |
| 422 | Invalid request or query parameters |
| 502 | Upstream provider request failed |
| 503 | Upstream provider unavailable or rate limited (may include `Retry-After`) |

Error responses contain a fixed, safe `detail` message; internal exception
details, provider response bodies and credentials are never returned.

### Explicitly out of scope for Sprint 1

- PDF downloading and parsing.
- Embeddings and semantic search.
- Vector databases and Qdrant.
- RAG pipelines.
- LLM integrations and model-provider selection.
- LangChain and LangGraph.
- Autonomous or multi-agent workflows.
- Frontend application.
- Distributed microservices.

These capabilities may be introduced in later milestones after the discovery and persistence foundation is stable.

---

## Architecture

ResearchOS follows a modular monolith architecture.

Main architectural boundaries:

- **API layer** — HTTP routes, request validation, response serialization.
- **Application layer** — use cases and coordination of providers and repositories.
- **Provider layer** — external scholarly data sources and provider-specific normalization.
- **Persistence layer** — SQLAlchemy models, repositories, and database transactions.
- **Core** — configuration, database setup, logging, and shared infrastructure.

The provider layer must not access the database directly. It returns provider-independent DTOs. Persistence is handled by the application/service and repository layers.

### Current project structure

```text
ResearchOS/
├── .github/
│   └── workflows/
│       └── ci.yml
├── alembic/
│   ├── env.py
│   └── versions/
├── docs/
├── src/
│   └── researchos/
│       ├── core/
│       │   ├── config.py
│       │   └── database.py
│       ├── api/
│       │   ├── deps.py
│       │   └── errors.py
│       ├── documents/
│       │   ├── __init__.py
│       │   ├── models.py
│       │   ├── repository.py
│       │   ├── router.py
│       │   ├── schemas.py
│       │   ├── service.py
│       │   ├── extraction/
│       │   │   ├── __init__.py
│       │   │   ├── base.py
│       │   │   ├── dto.py
│       │   │   ├── exceptions.py
│       │   │   └── pypdf_extractor.py
│       │   ├── openaccess/         (OA PDF discovery + SSRF-safe download)
│       │   │   ├── __init__.py
│       │   │   ├── discovery.py
│       │   │   ├── downloader.py
│       │   │   ├── exceptions.py
│       │   │   ├── router.py
│       │   │   ├── safety.py
│       │   │   ├── schemas.py
│       │   │   └── service.py
│       │   ├── processing/
│       │   │   ├── __init__.py
│       │   │   ├── exceptions.py
│       │   │   ├── service.py
│       │   │   └── worker.py
│       │   ├── storage/
│       │   │   ├── __init__.py
│       │   │   ├── base.py
│       │   │   └── local.py
│       │   ├── structuring/
│       │   │   ├── __init__.py
│       │   │   ├── base.py
│       │   │   ├── dto.py
│       │   │   ├── exceptions.py
│       │   │   ├── provenance.py
│       │   │   ├── repository.py
│       │   │   ├── serialization.py
│       │   │   ├── service.py
│       │   │   └── heuristics/
│       │   │       ├── __init__.py
│       │   │       ├── heading_detector.py
│       │   │       ├── paragraph_splitter.py
│       │   │       ├── section_classifier.py
│       │   │       └── segmenter.py
│       │   ├── translation/
│       │   │   ├── __init__.py
│       │   │   ├── models.py
│       │   │   ├── repository.py
│       │   │   ├── router.py
│       │   │   ├── schemas.py
│       │   │   ├── service.py
│       │   │   ├── worker.py
│       │   │   ├── dto.py
│       │   │   ├── glossary.py
│       │   │   ├── validation.py
│       │   │   ├── exceptions.py
│       │   │   └── providers/
│       │   │       ├── __init__.py
│       │   │       ├── base.py
│       │   │       └── openai_compatible.py
│       │   └── visuals/          (V1 persistence, V2 embedded rasters, V3 regions, V6 worker+API)
│       │       ├── __init__.py
│       │       ├── models.py
│       │       ├── repository.py
│       │       ├── dto.py
│       │       ├── exceptions.py
│       │       ├── limits.py
│       │       ├── extractor.py
│       │       ├── normalizer.py
│       │       ├── service.py
│       │       ├── region_detector.py
│       │       ├── region_renderer.py
│       │       ├── region_service.py
│       │       ├── query_service.py
│       │       ├── router.py
│       │       ├── schemas.py
│       │       └── worker.py
│       ├── health/
│       ├── papers/
│       │   ├── dto.py
│       │   ├── models.py
│       │   ├── repository.py
│       │   ├── router.py
│       │   ├── schemas.py
│       │   └── service.py
│       ├── workspace/          (user library state + reading position)
│       │   ├── __init__.py
│       │   ├── dto.py
│       │   ├── exceptions.py
│       │   ├── models.py
│       │   ├── repository.py
│       │   ├── router.py
│       │   ├── schemas.py
│       │   └── service.py
│       ├── providers/
│       │   ├── base.py
│       │   ├── schemas.py
│       │   └── openalex.py
│       └── main.py
├── tests/
│   └── integration/   (end-to-end MVP pipeline and worker lifecycle tests)
├── frontend/
│   ├── src/
│   │   ├── api/       (API client + endpoint modules + client tests)
│   │   ├── components/(Spinner, ErrorMessage, EmptyState, Pagination, StatusBadge)
│   │   ├── features/  (papers/PaperCard, documents/DocumentPipelineCard + stages,
│   │   │               UploadPdfForm, openaccess/OaAcquisitionPanel,
│   │   │               reader/ReaderPage + readerModel + VisualAssetsPanel)
│   │   ├── hooks/     (TanStack Query hooks: papers, documents, translations,
│   │   │              reader, visuals, library state, reading position)
│   │   ├── layouts/   (AppLayout with navigation)
│   │   ├── lib/       (queryClient, formatting helpers)
│   │   ├── pages/     (Library, Search, PaperDetail, NotFound + page tests)
│   │   ├── styles/    (global.css design system)
│   │   ├── test/      (setup, test utilities)
│   │   └── types/     (API contract mirrors)
│   ├── index.html
│   ├── vite.config.ts (dev proxy /api -> backend)
│   ├── package.json
│   ├── README.md      (frontend + Tauri desktop documentation)
│   └── src-tauri/     (Tauri 2 Windows desktop shell, capabilities, icons)
├── .env.example
├── .gitignore
├── .python-version
├── AGENTS.md
├── Dockerfile
├── docker-compose.yml
├── alembic.ini
├── pyproject.toml
├── uv.lock
└── README.md
```

This tree describes the intended current layout. Update it when modules are added or moved.

---

## Technology stack

| Area | Technology |
|---|---|
| Language | Python 3.12+ |
| Dependency management | uv |
| API | FastAPI |
| Data validation and settings | Pydantic v2, pydantic-settings |
| HTTP client | httpx |
| ORM | SQLAlchemy 2 async |
| Database | PostgreSQL |
| PDF parsing | pypdf |
| Migrations | Alembic |
| Testing | pytest (backend), Vitest + Testing Library (frontend) |
| Linting and formatting | Ruff (backend), ESLint (frontend) |
| Static typing | mypy (backend), TypeScript strict (frontend) |
| Containers | Docker, Docker Compose |
| CI | GitHub Actions |

### Frontend stack (Task 07.1)

| Area | Technology |
|---|---|
| Language | TypeScript (strict) |
| UI | React 19 + Vite 7 |
| Routing | React Router 7 |
| Server state | TanStack Query 5 |
| Styling | Own minimal CSS design system (no component library) |
| Testing | Vitest + Testing Library (jsdom, mocked fetch) |
| Package manager | npm |

Future technologies such as PyTorch, Transformers, Qdrant, LangGraph, and MLflow are not required for the current milestone.

---

## Development environment

### Prerequisites

- Windows 10/11 or Linux.
- Python 3.12.
- [uv](https://docs.astral.sh/uv/).
- [Docker Desktop](https://www.docker.com/products/docker-desktop/) with WSL 2 backend on Windows.
- Git.
- Visual Studio Code or another Python-compatible IDE.

The current development environment is CPU-only. No NVIDIA GPU, CUDA, or local LLM is required.

### 1. Clone the repository

```powershell
git clone https://github.com/VLADpit/ResearchOS.git
cd ResearchOS
```

### 2. Install dependencies

```powershell
uv sync --locked
```

### 3. Configure environment variables

Create a local `.env` file:

```powershell
Copy-Item .env.example .env
```

Set the database URL and application configuration in `.env`.

Example:

```dotenv
APP_ENV=development
DEBUG=true
DATABASE_URL=postgresql+asyncpg://researchos:researchos@localhost:5432/researchos
OPENALEX_API_KEY=
STORAGE_ROOT=./data/documents
```

`OPENALEX_API_KEY` is optional. Do not commit `.env` or real API credentials.

### 4. Start PostgreSQL

```powershell
docker compose up -d db
```

If the database service in `docker-compose.yml` has a different service name, use that actual name.

Check the containers:

```powershell
docker compose ps
```

### 5. Apply database migrations

```powershell
uv run alembic upgrade head
```

### 6. Run the application

```powershell
uv run researchos
```

Alternatively:

```powershell
uv run uvicorn researchos.main:create_app --factory --reload
```

The API is expected at:

- API root: `http://localhost:8000`
- Swagger UI: `http://localhost:8000/docs`
- Health: `http://localhost:8000/health`
- Readiness: `http://localhost:8000/health/ready`
- Paper API: `http://localhost:8000/api/v1/papers`

### 7. Stop the environment

```powershell
docker compose down
```

This stops containers without deleting persistent database volumes.

Do not use `docker compose down -v` unless you explicitly intend to delete local database data.

---

## Frontend application (research workspace)

The frontend is a React single-page application in `frontend/` that talks to
the versioned REST API (`/api/v1`). It provides:

- **Research Library** (`/`) — the locally persisted paper collection with
  pagination and links to paper details.
- **Paper Search** (`/search`) — external discovery via
  `POST /api/v1/papers/search`; results are persisted into the library by the
  backend automatically.
- **Paper Detail** (`/papers/{id}`) — paper metadata, attached documents with
  processing pipeline states (extraction, structuring, translation run
  progress) and PDF upload (`POST /api/v1/papers/{id}/documents`).
- **Research Reader**
  (`/papers/{paperId}/documents/{documentId}/reader`) — structured text with
  EN/RU/parallel modes, provenance page numbers, translation controls, the
  visual assets panel (V7 gallery) and a persistent reading position.
- **Settings** (`/settings`) — translation provider management (create/replace
  provider settings with the API key stored encrypted only, activate, delete,
  test connection).

No business logic is duplicated on the frontend: statuses, availability flags
and error codes come exclusively from the backend. Missing backend states are
reported as "not available yet", never simulated.

### Run the frontend (development)

Requires Node.js 20+ and the backend running on `http://localhost:8000`
(see above). All commands run in Windows PowerShell from the repository root:

```powershell
cd frontend
npm install
npm run dev
```

The dev server starts at `http://localhost:5173` and proxies `/api` requests
to the backend (configurable via `VITE_PROXY_TARGET`). To point the frontend
at a different backend origin, create `frontend/.env` from
`frontend/.env.example` and set `VITE_API_BASE_URL` (no secrets are ever
stored in the frontend).

### Frontend quality checks

```powershell
cd frontend
npm run test        # Vitest unit tests (mocked fetch, no external API calls)
npm run typecheck   # TypeScript strict typecheck
npm run lint        # ESLint
npm run build       # typecheck + production build
```

### Desktop mode (Tauri 2, Windows)

The frontend also runs as a native Windows desktop application via the Tauri 2
shell in `frontend/src-tauri/`. Full documentation (prerequisites, commands,
CORS requirements, security configuration) lives in
[`frontend/README.md`](frontend/README.md).

Additional prerequisites: [Rust (rustup)](https://rustup.rs/) and Visual
Studio Build Tools with the MSVC toolset; WebView2 Runtime is preinstalled on
Windows 11.

```powershell
cd frontend
npm run dev:desktop     # desktop development (same Vite dev server + native window)
npm run build:desktop   # Windows desktop build (NSIS installer + exe)
```

Browser mode (`npm run dev`) does not require Rust or Tauri. Packaged desktop
builds run the backend as a supervised frozen sidecar (Task 07.5-E1): the Tauri
shell starts `researchos-backend.exe` on `127.0.0.1`, on a port from the fixed
range 8765–8774, with a per-run API token. The frontend receives the runtime
origin and token from the shell (`get_runtime_config` command); CORS for the
`http://tauri.localhost` origin and the token gate are configured by the
supervisor. Build the backend sidecar first:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_backend_sidecar.ps1
```

Architecture, lifecycle, security and verification details:
[`docs/tauri_backend_supervisor.md`](docs/tauri_backend_supervisor.md).

### Current frontend limitations

- No authentication or user accounts (matches the backend scope).
- No embedded PDF viewer next to the structured text; the original PDF is
  opened as a file (no page-render overlay yet).
- Visual assets are gallery-only: no inline placement into text blocks, no
  caption association (planned V4).
- Translation is verified against a deterministic fake provider in tests;
  quality against a live LLM endpoint is a manual step.
- The production bundle is not served by the backend yet; use `npm run
  preview` or a static host behind the same origin as the API.

---

## End-to-end MVP scenario

The complete user scenario is verified end to end by
`tests/integration/test_translation_pipeline.py` (requires PostgreSQL and
`TEST_DATABASE_URL`; the tests use a fake translation provider, never a paid
external API).

### Environment requirements

In `.env` (see `.env.example`):

```dotenv
DATABASE_URL=postgresql+asyncpg://researchos:researchos@localhost:5432/researchos
STORAGE_ROOT=./data/documents
OPENALEX_API_KEY=              # optional, higher OpenAlex rate limits

# Enable both persistent workers for the full pipeline:
WORKER_ENABLED=true
TRANSLATION_WORKER_ENABLED=true

# Master key encrypting persisted provider API keys (Fernet). On Windows the
# backend provisions a DPAPI-protected key file under
# %APPDATA%\ResearchOS\translation-master.key automatically on first start,
# so this variable is optional there; non-Windows deployments must set it:
# TRANSLATION_SETTINGS_MASTER_KEY=<urlsafe-base64 Fernet key>

# Optional local provider (Task T3): Qwen3-1.7B Q8_0 behind a long-lived
# loopback-only llama-server. Enabling it is the explicit consent to load
# the model (~6.3 GB peak RAM). Weights are never downloaded by the app.
# LOCAL_TRANSLATION_ENABLED=true
# LOCAL_TRANSLATION_SERVER_PATH=C:\path\to\llama-server.exe
# LOCAL_TRANSLATION_MODEL_PATH=C:\path\to\Qwen3-1.7B-Q8_0.gguf
```

Then start PostgreSQL (`docker compose up -d db`), apply migrations
(`uv run alembic upgrade head`) and run the app (`uv run researchos`).

Translation provider configuration is **not** environment-based: the worker
and enqueue path read the persisted, encrypted provider settings from the
database (no fallback to `TRANSLATION_PROVIDER_*` environment variables).
Configure and activate a provider through the Settings page or the settings
API before enqueuing a translation.

### Full pipeline walkthrough (Windows PowerShell)

```powershell
# 1. Discover a paper (persisted locally)
Invoke-RestMethod -Method Post -Uri http://localhost:8000/api/v1/papers/search `
  -ContentType "application/json" -Body '{"query": "quantum machine learning"}'

# 2. Upload its PDF (returns a document with status "pending")
curl.exe -F "file=@paper.pdf" http://localhost:8000/api/v1/papers/1/documents

# 3. Wait until the processing worker finishes (status "completed")
Invoke-RestMethod http://localhost:8000/api/v1/documents/1

# 4. Retrieve the extracted text
Invoke-RestMethod http://localhost:8000/api/v1/documents/1/extraction

# 5. Run structural segmentation (idempotent)
Invoke-RestMethod -Method Post `
  http://localhost:8000/api/v1/documents/1/extractions/1/structure

# 6. Configure and activate the translation provider (the API key is stored
#    encrypted; the settings master key resolves from the environment or the
#    Windows DPAPI key file provisioned on first start)
Invoke-RestMethod -Method Put `
  -Uri http://localhost:8000/api/v1/documents/translation/providers/openai_compatible/config `
  -ContentType "application/json" `
  -Body '{"base_url":"https://api.example.com/v1","default_model_name":"<model-name>","api_key":"<provider-key>"}'
Invoke-RestMethod -Method Post `
  -Uri http://localhost:8000/api/v1/documents/translation/providers/openai_compatible/activate

# 7. Enqueue an EN→RU translation (202 = new run)
Invoke-RestMethod -Method Post `
  http://localhost:8000/api/v1/documents/1/structured-extractions/1/translate

# 8. Poll the run until status "completed" (translated_count == segment_count)
Invoke-RestMethod http://localhost:8000/api/v1/documents/1/translations/1

# 9. Retrieve translated segments with provenance (paginated)
Invoke-RestMethod "http://localhost:8000/api/v1/documents/1/translations/1/segments?page=1&per_page=20"
```

Each translated segment carries the verbatim source text, provenance spans
(pointing at exact code-point offsets of the original pages), preservation
flags and warnings. The source extraction and structuring artifacts are never
modified by translation.

### Current MVP limitations

- Translation is EN→RU only; one worker instance per application instance
  (no horizontal scaling of workers yet).
- The translation provider must be an external OpenAI-compatible endpoint;
  translation quality depends on the chosen model.
- PDF ingestion extracts text only (no figures, tables as images or OCR).
- No authentication or multi-tenancy: resources are scoped per document, not
  per user.
- Integration tests cover the pipeline with a deterministic fake provider;
  verification against a live LLM endpoint is a manual step.

---

## Quality checks

Run the following commands before submitting changes:

```powershell
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run mypy src
uv run pytest
```

For database-related changes, also run:

```powershell
uv run alembic upgrade head
uv run alembic current
```

For integration tests, PostgreSQL must be available and a dedicated test database must be configured via `TEST_DATABASE_URL` (for example, a `researchos_test` database). The test database must be separate from the development `DATABASE_URL` because integration tests truncate tables; when `TEST_DATABASE_URL` is not set, PostgreSQL integration tests are skipped. Unit tests for external providers should use mocked HTTP transports and must not depend on live external API calls.

## CI

GitHub Actions runs on pushes to `main` and pull requests.

The workflow includes:

- Dependency installation using `uv`.
- Ruff linting.
- Ruff formatting validation.
- mypy static type checking.
- pytest.
- PostgreSQL service for database tests.
- Alembic migration validation.

A local passing test suite does not replace checking the actual GitHub Actions run.

## Engineering principles

1. **Modular monolith first.** Do not introduce microservices without a concrete requirement.
2. **Provider independence.** Application logic must not depend on OpenAlex-specific response models.
3. **Explicit boundaries.** Keep HTTP routes, services, repositories, and providers separate.
4. **Evidence traceability.** Preserve source identifiers and metadata needed to trace research claims.
5. **Safe external data handling.** Treat all external content as untrusted input.
6. **Testability.** Mock external services and use PostgreSQL integration tests for database behavior.
7. **No premature complexity.** Do not add distributed infrastructure, vector databases, or agent frameworks before they are needed.
8. **Reproducibility.** Keep `uv.lock` committed and use migrations for schema changes.

## License

Private — all rights reserved. No license for reuse is currently granted.
