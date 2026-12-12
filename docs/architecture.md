# ResearchOS Architecture

> **Status:** Design document (Sprint 0). Nothing described here is implemented.
> **Constraint:** Modular monolith only. No AI agents, RAG, embeddings, LLM
> integrations, Qdrant, or microservices are implemented or introduced by this
> document. Future extension points are documented as boundaries only.

## 1. Overview

ResearchOS is a single deployable Python application (a **modular monolith**)
built on FastAPI, SQLAlchemy 2.0 (async), asyncpg, and Alembic, targeting
Python 3.12+ on Windows.

A modular monolith was chosen for Sprint 0 because it:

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
| **No hidden AI/ML stack** | No LLM, embedding, vector store (Qdrant), or agent framework is part of the monolith. Any future agent capability must enter through a clearly defined extension boundary (see `docs/agent_architecture.md`). |

## 3. Directory structure (planned)

```
src/researchos/
├── __init__.py          # Package marker; exposes create_app()
├── main.py              # Application factory + uvicorn entry point
├── config.py            # Pydantic-settings BaseSettings
├── core/
│   ├── __init__.py
│   ├── database.py      # Async engine, sessionmaker, get_session dependency
│   ├── exceptions.py    # Domain / application exceptions
│   ├── logging.py       # Structured logging setup
│   └── base.py          # SQLAlchemy declarative base + mixins
├── users/               # Identity & access (future auth boundary)
│   ├── __init__.py
│   ├── models.py
│   ├── schemas.py       # Pydantic request/response schemas
│   ├── repository.py    # SQLAlchemy repository
│   ├── service.py       # Business logic
│   └── router.py        # FastAPI router
├── projects/            # Research projects / workspaces
│   ├── __init__.py
│   ├── models.py
│   ├── schemas.py
│   ├── repository.py
│   ├── service.py
│   └── router.py
├── documents/           # Document metadata & storage references (no RAG/embeddings)
│   ├── __init__.py
│   ├── models.py
│   ├── schemas.py
│   ├── repository.py
│   ├── service.py
│   └── router.py
├── tasks/               # Background task tracking (no worker implementation yet)
│   ├── __init__.py
│   ├── models.py
│   ├── schemas.py
│   ├── repository.py
│   ├── service.py
│   └── router.py
├── api/
│   ├── __init__.py
│   ├── deps.py          # FastAPI dependency providers (get_session, etc.)
│   └── middleware.py    # Request ID, error handling middleware
└── extensions/          # Future extension points (stubs only, no implementation)
    └── __init__.py

## 4. Module catalog

| Module | Responsibilities | Depends on | Owned tables |
|--------|------------------|------------|--------------|
| `core` | Application configuration, async database engine/session, base SQLAlchemy model, logging, shared exceptions. | None (stdlib + third-party only) | `alembic_version` (shared), core mixin tables |
| `users` | User registration, profile management, identity lookup. Future auth boundary (password hashing, sessions, OAuth) lives here. | `core` | `users` |
| `projects` | Research project CRUD, workspace membership, project settings. | `core`, `users` | `projects`, `project_members` |
| `documents` | Document metadata, storage location references, document lifecycle. **No embeddings, no RAG, no vector indexing.** | `core`, `projects` | `documents` |
| `tasks` | Background task records, status transitions, result references. **No worker or scheduler implementation.** | `core` | `tasks` |
| `api` | FastAPI app composition, router registration, OpenAPI, global exception handling, middleware. | All feature modules | None |

## 5. Dependency graph

```
core
├── users       (depends on core)
├── projects    (depends on core, users)
├── documents   (depends on core, projects)
├── tasks       (depends on core)
└── api         (depends on core, users, projects, documents, tasks)
```

`core` is at the bottom; `api` is at the top. Feature modules do not import each other's `service` or `repository` internals directly — they communicate through router-to-service calls within the same module or through the `api` composition layer.

## 6. Layering within each module

Each feature module follows the same internal layering:

1. **API layer** (`router.py`) — FastAPI route definitions, HTTP request/response validation via Pydantic schemas. No business logic.
2. **Service layer** (`service.py`) — Business rules, validation, orchestration between repositories. Receives an async SQLAlchemy session.
3. **Repository layer** (`repository.py`) — SQLAlchemy queries only. No HTTP context.
4. **Model layer** (`models.py`) — SQLAlchemy declarative tables.
5. **Schema layer** (`schemas.py`) — Pydantic models for API contracts.

## 7. Future extension points (boundaries only)

These are **planned but not implemented**. They exist as package directories/interface stubs so future work can be added without restructuring the monolith:

- `extensions/auth` — pluggable authentication backend boundary.
- `extensions/storage` — file/object storage abstraction boundary (documents module stores references only today).
- `extensions/agent` — future agent orchestration boundary. See `docs/agent_architecture.md`. **No LLM/RAG/Qdrant dependency is added.**
- `extensions/notifications` — future email/webhook notification boundary.
- `extensions/scheduler` — future background job scheduler boundary (tasks module stores records today; no runner).

## 8. What is explicitly out of scope for this architecture

- Microservices, service mesh, inter-service RPC, event bus across processes.
- AI agents, agent orchestration frameworks, LLM providers.
- RAG pipelines, embedding models, vector databases (Qdrant, etc.).
- Background worker processes or task schedulers beyond task record storage.
```
