# ResearchOS Data Flow

> **Status:** Describes the implemented Paper → PDF → ExtractionResult →
> StructuredExtraction flow (Sprint 1 + Sprint 2 foundation) plus the planned
> Translation Artifact flow (EN→RU Translation Engine, not implemented).
> **Constraint:** Modular monolith only. No AI agents, RAG, embeddings,
> Qdrant, LangChain, LangGraph, or microservices.

## 1. Overview

This document describes how data moves through ResearchOS, from an incoming
HTTP request to the database and back. The application is a synchronous-in-logic
but async-in-I/O FastAPI service: request handling is async, database access
uses SQLAlchemy 2.0 async session + asyncpg, and all business logic runs in the
same process (modular monolith).

## 2. Paper Discovery data flow

```
Client
  │
  ▼
┌─────────────────────────────────────────────┐
│  uvicorn (ASGI server, single process)      │
└─────────────────────────────────────────────┘
  │
  ▼
┌─────────────────────────────────────────────┐
│  FastAPI middleware                         │
│  - request ID injection                     │
│  - global exception handling                │
└─────────────────────────────────────────────┘
  │
  ▼
┌─────────────────────────────────────────────┐
│  papers/router.py                                               │
│  - POST /api/v1/papers/search                                   │
│  - GET  /api/v1/papers                                          │
│  - GET  /api/v1/papers/{paper_id}                               │
│  - Pydantic request schema validation                           │
│  - dependency injection: get_session(), get_paper_service()     │
└─────────────────────────────────────────────┘
  │
  ▼
┌─────────────────────────────────────────────┐
│  PaperService                                                   │
│  - calls PaperProvider (OpenAlex) for external search           │
│  - normalizes provider response to InternalPaperDTO             │
│  - PaperRepository: upsert by (source, external_id)             │
│  - explicit transaction boundary                                │
└─────────────────────────────────────────────┘
  │
  ▼
┌─────────────────────────────────────────────┐
│  providers/openalex.py                                          │
│  - httpx client to OpenAlex API                                 │
│  - bounded retries for transient failures only                  │
│  - never accesses the database directly                         │
└─────────────────────────────────────────────┘
  │
  ▼
┌─────────────────────────────────────────────┐
│  asyncpg driver                             │
│  - async PostgreSQL protocol                │
│  - connection pool (configured in core)     │
└─────────────────────────────────────────────┘
  │
  ▼
PostgreSQL database (papers table)
  │
  ◀───────────────────────────────────────────────────────────────┘  (result sets, rows)
┌─────────────────────────────────────────────────────────────────┐
│  Repository → Service → Router → Pydantic response serialization│
│  → HTTP response                                                │
└─────────────────────────────────────────────────────────────────┘
  │
  ▼
Client
```

## 3. Layer responsibilities in data flow

| Layer | Input | Output | Data concerns |
|-------|-------|--------|---------------|
| **Router** | HTTP request (FastAPI `Request`, path/query/body params) | Validated Pydantic input models | HTTP concerns only; no SQL, no business rules |
| **Dependency (`get_session`)** | FastAPI context | Async SQLAlchemy `AsyncSession` | Session lifecycle (open → commit/rollback → close) |
| **Service** | Pydantic input models + `AsyncSession` | Domain models or Pydantic output models | Business rules, cross-repository coordination, transaction boundaries |
| **Repository** | SQLAlchemy expressions/models + `AsyncSession` | ORM instances or scalar results | Query construction only; no HTTP context |
| **Database** | SQL via asyncpg | Result sets / row data | Persistence, constraints, ACID transactions |

## 4. Session and transaction flow

1. FastAPI route calls `get_session()` dependency, which yields an `AsyncSession` from `core.database`.
2. The service receives the session and executes repository operations.
3. On success, the router commits the transaction (`await session.commit()`).
4. On exception, the router rolls back (`await session.rollback()`) and the global exception handler converts it to an HTTP error response.
5. The session is closed when the dependency context exits, returning the connection to the asyncpg pool.

## 5. Document Processing data flow (PDF → ExtractionResult)

Client
  │
  ▼
┌─────────────────────────────────────────────────────────────────┐
│  documents/router.py                                            │
│  - POST /api/v1/papers/{paper_id}/documents (multipart upload)  │
└─────────────────────────────────────────────────────────────────┘
  │
  ▼
┌─────────────────────────────────────────────────────────────────┐
│  DocumentService                                                │
│  - Phase A (short tx): verify paper, stream-upload to storage,  │
│    compute SHA-256, check deduplication, insert Document row    │
│  - storage: LocalStorageAdapter (content-addressed, atomic)     │
└─────────────────────────────────────────────────────────────────┘
  │
  ▼
┌─────────────────────────────────────────────────────────────────┐
│  DocumentProcessingWorker (Persistent PostgreSQL-backed worker) │
│  - polls pending documents, atomic claim with processing_token  │
│  - lease renewal + crash recovery                               │
│  - bounded retries (max 3 attempts)                             │
└─────────────────────────────────────────────────────────────────┘
  │
  ▼
┌─────────────────────────────────────────────────────────────────┐
│  DocumentProcessingService                                      │
│  - Phase A (short tx): claim ownership via token                │
│  - Phase B (no tx): read stored object via StorageAdapter,      │
│    run PypdfExtractor in asyncio.to_thread                      │
│  - Phase C (short tx): insert ExtractionResult, mark completed  │
└─────────────────────────────────────────────────────────────────┘
  │
  ▼
┌─────────────────────────────────────────────────────────────────┐
│  ExtractionResult (JSONB: pages, extracted_metadata, warnings)  │
│  - append-only per successful run                               │
└─────────────────────────────────────────────────────────────────┘
  │
  ▼
PostgreSQL database (documents, extraction_results tables)
```

## 6. Document Structuring data flow (ExtractionResult → StructuredExtraction)

```text
Client
  │
  ▼
┌─────────────────────────────────────────────────────────────────┐
│  documents/router.py                                            │
│  POST /api/v1/documents/{id}/extractions/{extraction_id}/structure│
│  GET  .../structured-extractions[/latest|/{id}]                 │
└─────────────────────────────────────────────────────────────────┘
  │
  ▼
┌─────────────────────────────────────────────────────────────────┐
│  StructuringService                                             │
│  - Phase A (short tx): load ExtractionResult, validate pages,   │
│    compute input_sha256                                         │
│  - Phase B (no tx): run DocumentStructurer (heuristic-segmenter │
│    v0.1.0) in asyncio.to_thread                                 │
│  - Phase C (no tx): serialize DTO to JSONB                      │
│  - Phase D (short tx): insert StructuredExtraction (dedup by    │
│    source_extraction_id + structurer_name + version + hash)     │
└─────────────────────────────────────────────────────────────────┘
  │
  ▼
┌─────────────────────────────────────────────────────────────────┐
│  StructuredExtraction (JSONB: structured_data, warnings)        │
│  - append-only; provenance spans reference page text            │
└─────────────────────────────────────────────────────────────────┘
  │
  ▼
PostgreSQL database (documents, extraction_results,
structured_extractions tables)
```

Structuring is idempotent: re-running the same algorithm over the same input
hits the `uq_structured_extractions_dedupe` constraint and returns the existing
artifact instead of inserting a duplicate.

## 7. Error flow

1. Repository raises SQLAlchemy/asyncpg error (e.g. constraint violation, connection loss).
2. Service catches domain-relevant errors and raises `core.exceptions` domain exceptions.
3. FastAPI global exception handler maps domain exceptions to HTTP status codes (400, 404, 409, 500, etc.).
4. Error response body is a Pydantic-serialized problem object; connection is returned to the pool; session is closed.

## 8. Data flow boundaries (what does NOT happen)

- No data is sent to an LLM, embedding model, or vector store in the current codebase. (LLM-backed translation is planned behind the `TranslationProvider` abstraction.)
- No inter-service HTTP calls (monolith is a single process).
- No message broker or event bus (the processing worker polls PostgreSQL directly).
- No background worker pulls tasks in Sprint 0 (worker disabled by default via `WORKER_ENABLED=false`).

## 9. Async boundaries

All I/O boundaries are async:

- `uvicorn` → FastAPI (ASGI)
- FastAPI → SQLAlchemy async session
- SQLAlchemy → asyncpg → PostgreSQL

CPU-bound work (PDF extraction, structural segmentation, planned translation) must be explicitly offloaded via `asyncio.to_thread` so the async event loop is not blocked. No such work exists in Sprint 0 beyond extraction and structuring.

## 10. Planned Translation data flow (StructuredExtraction → Translation Artifact)

> **Planned — not implemented.** This section describes the intended flow for the EN→RU Translation Engine (`documents/translation/` module). No code exists for it yet.

```text
Client
  │
  ▼
┌─────────────────────────────────────────────────────────────────┐
│  documents/translation/router.py  (planned routes)              │
│  - POST /api/v1/documents/{id}/structured-extractions/{id}/translate│
└─────────────────────────────────────────────────────────────────┘
  │
  ▼
┌─────────────────────────────────────────────────────────────────┐
│  TranslationService (planned)                                   │
│  - load StructuredExtraction artifact                           │
│  - for each section: context = heading + label                  │
│  - TranslationProvider: EN → RU (replaceable)                   │
│  - preserve structure, formulas, numbers, references, provenance│
│  - source text + previous translations immutable/versioned      │
└─────────────────────────────────────────────────────────────────┘
  │
  ▼
┌─────────────────────────────────────────────────────────────────┐
│  TranslationWorker (planned, PostgreSQL-backed)                 │
│  - same atomic-claim / lease / retry pattern as processing worker│
│  - no message broker                                            │
└─────────────────────────────────────────────────────────────────┘
  │
  ▼
┌─────────────────────────────────────────────────────────────────┐
│  TranslationRun + TranslatedSegment (planned tables)            │
│  - completeness and integrity checks                            │
└─────────────────────────────────────────────────────────────────┘
  │
  ▼
PostgreSQL database (translation tables, planned)
```
