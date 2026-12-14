# ResearchOS Architecture

> **Status:** Implemented through Sprint 1 (Paper Discovery) plus the
> Document Processing and Document Structuring foundation (Sprint 2 scope).
> Parts described here as **implemented** exist in `src/researchos/`; parts
> marked **planned** are design targets only and do not exist in code yet.
> **Constraint:** Modular monolith only. No AI agents, RAG, embeddings,
> Qdrant, LangChain, LangGraph, or microservices. LLM-backed translation is
> planned as a single replaceable module behind a `TranslationProvider`
> abstraction — see section 7.

## 1. Overview

ResearchOS is a single deployable Python application (a **modular monolith**)
built on FastAPI, SQLAlchemy 2.0 (async), asyncpg, and Alembic, targeting
Python 3.12+ on Windows.

A modular monolith was chosen because it:

- Delivers one deployable unit with a single database and single process.
- Enforces explicit, testable module boundaries so the system can later be
  decomposed into services if operational needs ever require it (not planned).
- Avoids the operational complexity of service discovery, inter-service
  networking, and distributed transactions at this stage.

## 2. Guiding design rules

| Rule | Description |
|------|-------------|
| **One process, one database** | The monolith runs as a single uvicorn process against one PostgreSQL database. |
| **Module boundaries are code boundaries** | Each module lives in its own package under `src/researchos/` and owns its models, repositories, services, and routers. |
| **Acyclic module dependencies** | Modules may depend only on `core` and on modules lower in the dependency graph. No import cycles between feature modules. |
| **Shared kernel = `core` only** | `core` contains config, database engine/session, logging, exceptions, and base classes. Feature modules never depend on each other's internal implementations — only on stable interfaces exposed through `core` or explicit module APIs. |
| **Database boundaries align with module boundaries** | Each module owns its own tables. Cross-module references use foreign keys but the owning module is the single source of truth for its schema. |
| **No hidden AI/ML stack** | No LLM, embedding, vector store (Qdrant), or agent framework is part of the monolith today. The planned Translation Engine enters through a clearly defined module boundary (`documents/translation/`) and keeps the original text, previous translations, formulas, numbers, references, and provenance immutable. |

## 3. Directory structure (current + planned)

```
src/researchos/
├── __init__.py          # Package marker; exposes create_app() and main()
├── main.py              # Application factory + uvicorn entry point
├── api/
│   ├── __init__.py
│   ├── deps.py          # FastAPI dependency providers (get_session, get_paper_service, ...)
│   └── errors.py        # Global exception handlers
├── core/
│   ├── __init__.py
│   ├── config.py        # Pydantic-settings BaseSettings
│   ├── database.py      # Async engine, sessionmaker, get_session dependency
│   └── logging.py       # Structured logging setup
├── health/
│   ├── __init__.py
│   └── router.py        # /health and /health/ready
├── papers/
│   ├── __init__.py
│   ├── dto.py           # InternalPaperDTO, PaperSearchResult
│   ├── models.py        # Paper ORM model
│   ├── repository.py    # PaperRepository
│   ├── router.py        # POST /papers/search, GET /papers, GET /papers/{id}
│   ├── schemas.py       # Pydantic API schemas
│   └── service.py       # PaperService (provider + repository coordination)
├── providers/
│   ├── __init__.py
│   ├── base.py          # PaperProvider abstraction
│   ├── schemas.py       # Provider-specific validation models
│   └── openalex.py      # OpenAlex API integration
└── documents/
    ├── __init__.py
    ├── models.py        # Document, ExtractionResult, StructuredExtraction ORM models
    ├── repository.py    # DocumentRepository, ExtractionResultRepository
    ├── router.py        # Document + extraction + structuring HTTP routes
    ├── schemas.py       # Pydantic API schemas
    ├── service.py       # DocumentService
    ├── extraction/      # PDF text extraction engine
    │   ├── __init__.py
    │   ├── base.py      # PdfExtractor protocol
    │   ├── dto.py       # ExtractedDocumentDTO
    │   ├── exceptions.py
    │   └── pypdf_extractor.py  # PypdfExtractor implementation
    ├── processing/      # Persistent PostgreSQL-backed processing worker
    │   ├── __init__.py
    │   ├── exceptions.py
    │   ├── service.py   # DocumentProcessingService
    │   └── worker.py    # DocumentProcessingWorker (atomic claim, leases, retries)
    ├── storage/         # Content-addressed file storage
    │   ├── __init__.py
    │   ├── base.py      # StorageAdapter protocol
    │   └── local.py     # LocalStorageAdapter (SHA-256, atomic writes)
    └── structuring/     # Structural segmentation (heuristic-segmenter v0.1.0)
        ├── __init__.py
        ├── base.py      # DocumentStructurer protocol
        ├── dto.py       # SourcePageDTO, SourceSpan, SectionDTO, ParagraphDTO, ...
        ├── exceptions.py
        ├── provenance.py
        ├── repository.py# StructuredExtractionRepository
        ├── serialization.py
        ├── service.py   # StructuringService
        └── heuristics/  # heuristic-segmenter implementation
            ├── __init__.py
            ├── heading_detector.py
            ├── paragraph_splitter.py
            ├── section_classifier.py
            └── segmenter.py

**Planned (not implemented):**

```
└── documents/
    └── translation/     # EN→RU Translation Engine (target module)
        ├── __init__.py
        ├── base.py      # TranslationProvider abstraction
        ├── dto.py       # TranslationSegmentDTO, TranslationRunDTO
        ├── exceptions.py
        ├── repository.py# TranslationRun / TranslatedSegment repositories
        ├── service.py   # TranslationService (coordination + integrity checks)
        └── router.py    # Planned translation API routes
```

## 4. Module catalog (implemented)

| Module | Responsibilities | Depends on | Owned tables | Status |
|--------|------------------|------------|--------------|--------|
| `core` | Application configuration, async database engine/session, base SQLAlchemy model, logging, shared exceptions. | None (stdlib + third-party only) | `alembic_version` (shared), core mixin tables | Implemented |
| `health` | Liveness and readiness endpoints. | `core` | None | Implemented |
| `papers` | Provider-independent paper model, DTOs, repository, service, REST API for search and library management. | `core` | `papers` | Implemented |
| `providers` | External scholarly provider interfaces and implementations (OpenAlex). Returns provider-independent DTOs; never accesses the DB. | `core`, `papers` | None | Implemented (OpenAlex) |
| `documents` | Document metadata, storage references, processing lifecycle, extraction, structuring. | `core`, `papers` | `documents`, `extraction_results`, `structured_extractions` | Implemented (foundation) |
| `documents.extraction` | PDF text extraction engine (`PdfExtractor` protocol + `PypdfExtractor`). No DB, no HTTP, no FastAPI. | `core` | None | Implemented |
| `documents.processing` | Persistent PostgreSQL-backed processing worker + service (atomic claim, leases, retries, crash recovery). | `core`, `documents` | None (uses `documents` table) | Implemented |
| `documents.storage` | Content-addressed storage abstraction (`StorageAdapter`) + local filesystem implementation. | `core` | None | Implemented |
| `documents.structuring` | Structural segmentation contract (`DocumentStructurer`), DTOs, provenance, `StructuringService`, heuristic-segmenter v0.1.0. | `core`, `documents` | `structured_extractions` | Implemented |
| `api` | FastAPI app composition, router registration, OpenAPI, global exception handling, middleware, dependency providers. | All feature modules | None | Implemented |

## 5. Dependency graph

```
core
├── health        (depends on core)
├── papers        (depends on core)
├── providers     (depends on core, papers)
├── documents     (depends on core, papers)
│   ├── extraction (depends on core)
│   ├── processing (depends on core, documents)
│   ├── storage    (depends on core)
│   └── structuring (depends on core, documents)
└── api           (depends on core, health, papers, providers, documents)
```

`core` is at the bottom; `api` is at the top. Feature modules do not import
each other's `service` or `repository` internals directly — they communicate
through router-to-service calls within the same module or through the `api`
composition layer. `providers` must never access the database directly.

**Planned dependency addition:**

```
documents
└── translation   (planned; depends on core, documents)
```

## 6. Layering within each module

Each feature module follows the same internal layering:

1. **API layer** (`router.py`) — FastAPI route definitions, HTTP request/response validation via Pydantic schemas. No business logic.
2. **Service layer** (`service.py`) — Business rules, validation, orchestration between repositories. Receives an async SQLAlchemy session.
3. **Repository layer** (`repository.py`) — SQLAlchemy queries only. No HTTP context.
4. **Model layer** (`models.py`) — SQLAlchemy declarative tables.
5. **Schema layer** (`schemas.py`) — Pydantic models for API contracts.

## 7. Planned Translation Engine (EN→RU)

This is a **target design, not implemented code**. It is documented here so
that future work can be added without restructuring the monolith.

| Component | Purpose |
|-----------|---------|
| `documents/translation/base.py` | `TranslationProvider` abstraction — replaceable provider interface (provider A ↔ provider B). |
| `documents/translation/dto.py` | `TranslationSegmentDTO`, `TranslationRunDTO` — provider-independent translation contract. |
| `documents/translation/service.py` | `TranslationService` — coordinates provider + repository, enforces immutability of original + previous translations, runs completeness/integrity checks. |
| `documents/translation/repository.py` | Repositories for `TranslationRun` and `TranslatedSegment` rows. |
| `documents/translation/router.py` | Planned translation API routes (planned only). |

**Translation contract (planned):**

- Input: a concrete `StructuredExtraction` (existing `documents.structuring` artifact).
- Source text and every previous translation are immutable and versioned.
- Language pair: EN → RU.
- Context: section heading + section label from the structuring artifact.
- Glossary support (planned).
- Preserved: document structure, formulas, numbers, citations/references, provenance offsets.
- Persistence: `TranslationRun` + `TranslatedSegment` in PostgreSQL (separate tables, documents module does not own them).
- Worker: separate PostgreSQL-backed worker process (same pattern as `documents.processing.worker`), no message broker.
- Model and provider are replaceable; no LLM SDK is hardcoded.

## 8. What is explicitly out of scope

- Microservices, service mesh, inter-service RPC, event bus across processes.
- AI agents, agent orchestration frameworks, LLM providers.
- RAG pipelines, embedding models, vector databases (Qdrant, etc.).
- Background worker processes beyond the existing `documents.processing.worker` and the planned translation worker.
- Direct filesystem coupling outside the `StorageAdapter` abstraction.
