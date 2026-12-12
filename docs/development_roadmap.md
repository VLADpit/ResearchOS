# ResearchOS Development Roadmap

> **Status:** Design document (Sprint 0 planning). Nothing described here is
> implemented beyond the current `src/researchos/__init__.py` stub.
> **Constraint:** Modular monolith only. No AI agents, RAG, embeddings, LLM
> integrations, Qdrant, or microservices at any stage of this roadmap.

## 1. Roadmap principles

- **One deployable unit:** All sprints deliver a single FastAPI application
  against one PostgreSQL database.
- **Module-first:** Each feature is built as a self-contained module
  (`core`, `users`, `projects`, `documents`, `tasks`) with clear boundaries.
- **No hidden AI stack:** LLM, embedding, vector-store, and agent capabilities
  are not part of any sprint unless explicitly added as an extension-boundary
  stub (see `docs/agent_architecture.md`).
- **Quality gates:** Every sprint must be green on `ruff check`, `ruff format
  --check`, `mypy`, `pytest`, and `alembic upgrade head` before merging.

## 2. Sprint 0 — Foundation (current)

**Goal:** Establish the project skeleton, tooling, and database foundation with
no feature logic.

| Deliverable | Description |
|-------------|-------------|
| `.gitignore` | Python, venv, `__pycache__`, `.env`, editor/OS artifacts |
| `README.md` | Purpose, setup (`uv sync`, `uv run researchos`), test/lint commands |
| `AGENTS.md` | Project constraints, coding standards, command reference |
| `docs/` | This architecture documentation set |
| `core/config.py` | `pydantic-settings` `BaseSettings` (DATABASE_URL, APP_ENV, etc.) |
| `core/database.py` | Async SQLAlchemy engine, `async_sessionmaker`, `get_session` dependency |
| `core/base.py` | Declarative base + `created_at`/`updated_at` mixins |
| `core/exceptions.py` | Domain/application exception hierarchy |
| Alembic setup | `alembic.ini`, `alembic/env.py` (async), migration directory |
| `users/models.py` + migration | `users` table |
| `tests/` skeleton | `conftest.py`, asyncio test mode, empty test suite |
| Tool config | `[tool.ruff]`, `[tool.mypy]`, `[tool.pytest.ini_options]` in pyproject.toml |
| Verification | `ruff check && ruff format --check && mypy && pytest && alembic upgrade head` all green |

**Definition of done:** Clean install via `uv sync --locked`, app imports and
`uv run researchos` runs, migrations apply, lint/type/test suite passes.

## 3. Sprint 1 — Identity and projects

**Goal:** Users can register and own research projects.

| Module | Deliverables |
|--------|--------------|
| `users` | `schemas.py`, `repository.py`, `service.py`, `router.py` (CRUD), migrations |
| `projects` | `projects` and `project_members` tables, CRUD routers, service layer |
| `api` | Router composition for `/api/v1/users`, `/api/v1/projects`, health endpoints |
| `tests` | Tests for users and projects modules (service + repository level) |
| `docs` | Update `docs/api_design.md` with concrete schemas |

**Definition of done:** Full CRUD for users and projects via HTTP, migrations
apply cleanly, test coverage for new modules, lint/type/tests green.

## 4. Sprint 2 — Documents and task records

**Goal:** Document metadata storage and asynchronous task tracking.

| Module | Deliverables |
|--------|--------------|
| `documents` | `documents` table (metadata + storage path reference), CRUD routers |
| `tasks` | `tasks` table (status, payload, result ref), routers to create and poll tasks |
| `tests` | Tests for documents and tasks modules |
| `docs` | Update database design and API design docs |

**Constraint reminder:** `documents` stores references only. No embeddings, no
RAG, no vector columns. `tasks` stores records only; no worker/scheduler.

## 5. Sprint 3 — Hardening and observability

**Goal:** Production-readiness within the monolith.

| Area | Deliverables |
|------|--------------|
| `core` | Structured logging, request ID middleware, global exception handlers |
| `api` | OpenAPI documentation review, pagination standards |
| `tests` | Integration tests with test database, CI pipeline configuration |
| `docs` | Operational runbook, environment variable reference |

## 6. Future extension points (sprints 4+, not planned)

These are **boundaries only**. No implementation is committed by this roadmap.

| Future area | Extension boundary | Status |
|-------------|-------------------|--------|
| Authentication | `extensions/auth`, `/api/v1/auth/*` | Stub directory only |
| File storage | `extensions/storage`, document upload/download | Stub directory only |
| Notifications | `extensions/notifications` | Stub directory only |
| Scheduler / workers | `extensions/scheduler`, reads `tasks` table | Stub directory only |
| Agent capabilities | `extensions/agent` | Stub directory only; **no LLM/RAG/Qdrant** |

## 7. What is explicitly out of scope for all sprints

- Microservices or inter-service communication.
- AI agents, agent orchestration frameworks.
- LLM providers or SDKs.
- Embedding models or generation pipelines.
- RAG document retrieval.
- Qdrant or any vector database.
- Background worker processes beyond task-record storage (Sprint 2).

## 8. Cadence and quality gates

- Each sprint ends with a green CI-style check on Windows + Python 3.12:
  `uv sync --locked` → `ruff check` → `ruff format --check` → `mypy` →
  `pytest` → `alembic upgrade head`.
- No sprint merges with failing lint, type, test, or migration checks.
