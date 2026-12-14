# ResearchOS Database Design

> **Status:** Sections 1–7 describe the **implemented** schema (migrations
> `0001`–`0005`). Section 8 describes **planned** Translation tables — they do
> not exist yet.
> **Constraint:** No AI agents, RAG, embeddings, Qdrant, or microservices.
> Database design covers relational schema only.

## 1. Overview

ResearchOS uses a single PostgreSQL database accessed asynchronously via
SQLAlchemy 2.0 (`asyncpg` dialect) and Alembic for migrations. The database is
shared by the monolith (one process, one database).

Database design follows **module-boundary ownership**: each feature module owns
its tables, and no module mutates another module's tables directly.

## 2. Database boundaries

| Boundary | Rule |
|----------|------|
| **Module table ownership** | `papers` owns `papers`; `documents` owns `documents`, `extraction_results`, `structured_extractions`. The planned `documents.translation` subpackage will own its own translation tables. |
| **Cross-module references** | Foreign keys may point from one module's table to another's (e.g. `documents.paper_id → papers.id`, `ON DELETE RESTRICT`), but the referenced module is the source of truth for that table. |
| **No shared tables** | Feature modules do not create or share generic "blobs" or "metadata" tables across module lines without explicit ownership. |
| **Schema** | All tables live in the `public` schema. Module ownership is logical (naming + Alembic migration files), not enforced by PostgreSQL schemas. |
| **Migration tooling** | Alembic at `alembic/`, migrations created per feature module and applied sequentially to the single database. |

## 3. Naming conventions

| Object | Convention | Example |
|--------|------------|---------|
| Tables | `snake_case`, plural | `papers`, `documents`, `extraction_results` |
| Primary keys | `id`, autoincrement integer | `id Integer PRIMARY KEY` |
| Foreign keys | declared inline with `ondelete="RESTRICT"` | `documents.paper_id → papers.id` |
| Indexes | SQLAlchemy-managed `ix_<table>_<column>` | `ix_documents_paper_id` |
| Constraints | `uq_<table>_<columns>` / `ck_<table>_<condition>` | `uq_papers_source_external_id` |
| Alembic migrations | `<rev>_<slug>.py` | `0001_create_papers_table.py` |

## 4. Implemented tables (migrations 0001–0005)

### `papers` (migration 0001)

Provider-independent scientific paper record.

Key columns: `source` String(64) NOT NULL, `external_id` String(128) NOT NULL,
`title` String(512) NOT NULL, `doi` String(256) nullable indexed,
`publication_year`/`publication_date` nullable, `abstract` Text nullable,
`authors` JSONB default `[]`, `raw_metadata` JSONB default `{}` (original
provider record, never exposed via API), `created_at`/`updated_at`.

Constraints: `uq_papers_source_external_id` on `(source, external_id)` — the
authoritative deduplication mechanism.

### `documents` (migrations 0002–0004)

A PDF attached to a paper, plus processing-lifecycle state.

Key columns: `paper_id → papers.id` (RESTRICT, indexed), `original_filename`,
`mime_type`, `file_size_bytes` (CHECK > 0), `sha256_checksum` (indexed),
`storage_key` (relative content-addressed key, never an absolute path),
`status` (CHECK IN uploaded/pending/processing/completed/failed),
`attempts` (CHECK ≥ 0), `error_code`, `error_message`,
`processing_token` (worker ownership token, NULL = unowned),
`lease_expires_at` (nullable lease deadline), timestamps.

Constraints: `uq_documents_paper_sha256` on `(paper_id, sha256_checksum)` —
duplicate upload protection per paper; identical files for different papers
share one physical storage object.

### `extraction_results` (migration 0002)

Append-only successful parser-run artifacts. Only successes are stored;
failures land on `documents.error_code/error_message`.

Columns: `document_id → documents.id` (RESTRICT, indexed), `parser_name`,
`parser_version`, `run_at`, `page_count`, `extracted_metadata` (JSONB),
`pages` (JSONB array of `{page_number, text}`), `warnings` (JSONB). Multiple
runs per document are allowed; the latest successful run is selected by
`run_at` (no `is_current` flag).

### `structured_extractions` (migration 0005)

Append-only structural segmentation artifact over one extraction result.

Columns: `source_extraction_id → extraction_results.id` (RESTRICT),
`structurer_name`, `structurer_version`, `input_sha256` (CHECK matches
`^[0-9a-f]{64}$`), `created_at`, `structured_data` (JSONB payload), `warnings`
(JSONB). No `updated_at`, no mutable flag — append-only by design.

Constraints: `uq_structured_extractions_dedupe` on
`(source_extraction_id, structurer_name, structurer_version, input_sha256)` —
idempotent re-runs of the same algorithm over the same input.

The owning document is reachable through `extraction_results.document_id`;
`structured_extractions` deliberately does not duplicate it.

## 5. Common columns & mixins (core)

All feature-module tables inherit from the shared declarative base in `core`:

- `id` — integer primary key
- `created_at` — timestamptz, server default `now()`
- `updated_at` — timestamptz where mutable; absent on append-only tables

## 6. Async session management

- Engine: `create_async_engine("postgresql+asyncpg://...", ...)`
- Session factory: `async_sessionmaker(bind=engine, expire_on_commit=False)`
- Dependency: `get_session()` yields an `AsyncSession`; commits/rollbacks are
  explicit, the session closes on exit.
- Worker transactions are short single-statement units (claim/renew/recover);
  no transaction is held during file I/O or parsing.

## 7. Migration strategy

- Alembic env configured for async SQLAlchemy (`asyncpg` URL).
- Each module/subsystem introduces tables in dedicated linear migrations
  (`0001`–`0005` today), applied with `alembic upgrade head` locally and in CI.
- Schema changes always go through migrations; `Base.metadata.create_all()` is
  never used outside tests.

## 8. Planned tables: EN→RU Translation Engine (NOT implemented)

> **Planned — no migration, model, or column exists yet.** Ownership will be
> the future `documents/translation/` subpackage.

| Table (planned) | Purpose | Intended key content |
|-----------------|---------|----------------------|
| `translation_runs` | One translation run over one specific `StructuredExtraction` | source artifact reference, provider name/version, language pair (`en→ru`), status, attempt/lease fields mirroring the processing worker pattern, completeness/integrity check results, timestamps |
| `translated_segments` | Per-segment translated output of a run | run reference, segment order, provenance offsets into the source artifact (section/page/line), source text snapshot, translated text, preservation flags (formulas/numbers/references) |

Fixed design rules (approved decisions):

- Original text and every previous translation are **immutable and versioned**;
  a new run inserts new rows, never updates old ones.
- Completeness verification: every source segment must be accounted for by a
  segment row in the run.
- Integrity: preserved formulas, numbers, citations/references and provenance
  offsets must survive the round trip.
- Exact column layout is finalized when the milestone is approved (including
  the Alembic migration); this document will be updated then.

## 9. What is NOT in the database

- No embeddings or vector columns.
- No RAG document chunks or retrieval indexes.
- No agent state machines or LLM conversation logs.
- No Qdrant collections or external NoSQL stores.
- No `users`, `projects`, or `tasks` tables (earlier planning drafts referred
  to them; they were never implemented and are not part of the roadmap).
- No `translation_runs` / `translated_segments` rows yet (planned, §8).
