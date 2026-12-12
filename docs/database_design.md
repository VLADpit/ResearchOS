# ResearchOS Database Design

> **Status:** Design document (Sprint 0). Nothing described here is implemented.
> **Constraint:** No AI agents, RAG, embeddings, LLM integrations, Qdrant, or
> microservices. Database design covers relational schema only.

## 1. Overview

ResearchOS uses a single PostgreSQL database accessed asynchronously via
SQLAlchemy 2.0 (`asyncpg` dialect) and Alembic for migrations. The database is
shared by the monolith (one process, one database).

Database design follows **module-boundary ownership**: each feature module owns
its tables, and no module mutates another module's tables directly.

## 2. Database boundaries

| Boundary | Rule |
|----------|------|
| **Module table ownership** | `users` owns `users`; `projects` owns `projects` and `project_members`; `documents` owns `documents`; `tasks` owns `tasks`. |
| **Cross-module references** | Foreign keys may point from one module's table to another's (e.g. `projects.owner_id → users.id`), but the referenced module is the source of truth for that table. |
| **No shared tables** | Feature modules do not create or share generic "blobs" or "metadata" tables across module lines without explicit ownership. |
| **Schema** | All tables live in the `public` schema. Module ownership is logical (naming + Alembic migration files), not enforced by PostgreSQL schemas. |
| **Migration tooling** | Alembic, one migration directory at `alembic/`, migrations created per feature module and applied sequentially to the single database. |

## 3. Naming conventions

| Object | Convention | Example |
|--------|------------|---------|
| Tables | `snake_case`, plural | `users`, `projects`, `project_members` |
| Primary keys | `id`, `UUID` or `BIGINT` | `id UUID PRIMARY KEY DEFAULT gen_random_uuid()` |
| Foreign keys | `<module>_<table>_<column>_fkey` | `projects_owner_id_fkey` |
| Indexes | `ix_<table>_<column>` | `ix_projects_owner_id` |
| Constraints | `uq_<table>_<column>` / `ck_<table>_<condition>` | `uq_users_email` |
| Alembic migrations | `<rev>_<slug>.py` | `0001_create_users_table.py` |

## 4. Planned tables (Sprint 0+)

### `core` (shared)

| Table | Purpose | Owned by |
|-------|---------|----------|
| `alembic_version` | Alembic version tracking | Alembic / core |

### `users`

| Table | Purpose | Key columns |
|-------|---------|-------------|
| `users` | User identity and profile | `id`, `email` (unique), `username` (unique), `is_active`, `created_at`, `updated_at` |

### `projects`

| Table | Purpose | Key columns |
|-------|---------|-------------|
| `projects` | Research projects / workspaces | `id`, `name`, `description`, `owner_id → users.id`, `created_at`, `updated_at` |
| `project_members` | Project membership | `id`, `project_id → projects.id`, `user_id → users.id`, `role`, `created_at` |

### `documents`

| Table | Purpose | Key columns |
|-------|---------|-------------|
| `documents` | Document metadata & storage references | `id`, `project_id → projects.id`, `filename`, `content_type`, `size_bytes`, `storage_path` (reference only), `created_at`, `updated_at` |

> Note: `documents` stores metadata and a storage path reference only. No embeddings, no RAG, no vector columns.

### `tasks`

| Table | Purpose | Key columns |
|-------|---------|-------------|
| `tasks` | Background task records | `id`, `task_type`, `status` (pending/in_progress/completed/failed), `payload` (JSON), `result_ref`, `error_message`, `created_at`, `updated_at`, `completed_at` |

> Note: `tasks` stores records only. No worker, scheduler, or queue consumer is implemented.

## 5. Common columns & mixins (core)

All feature-module tables inherit from a shared SQLAlchemy declarative base in `core`:

- `id` — primary key
- `created_at` — `TIMESTAMP`, server default `now()`
- `updated_at` — `TIMESTAMP`, server default `now()`, updated on change

Soft-delete (`deleted_at`) is an **extension point only**, not part of Sprint 0.

## 6. Async session management

- Engine: `create_async_engine("postgresql+asyncpg://...", pool_size=..., max_overflow=...)`
- Session factory: `async_sessionmaker(bind=engine, expire_on_commit=False)`
- Dependency: `get_session()` yields an `AsyncSession`, commits on success, rolls back on exception, closes on exit.
- All database access is async; no blocking sync SQLAlchemy calls in request handlers.

## 7. Migration strategy

- Alembic env configured for async SQLAlchemy (`asyncio` mode, `asyncpg` URL).
- Each feature module's initial tables are introduced in dedicated migration files.
- Migrations are linear and applied with `alembic upgrade head` at startup or via CI.
- No data migrations that require downtime are planned for Sprint 0.

## 8. Database boundaries for future extension

| Future area | Boundary (not implemented) |
|-------------|----------------------------|
| File storage | `documents.storage_path` references external storage; storage abstraction lives in `extensions/storage` |
| Auth credentials | `users` table may gain auth-related columns via `extensions/auth` boundary |
| Agent/task scheduling | `tasks` table may be read by a future scheduler in `extensions/scheduler` |
| Vectors/embeddings | **Explicitly excluded.** No vector columns, no extension (e.g. pgvector), no Qdrant integration. |

## 9. What is NOT in the database

- No embeddings or vector columns.
- No RAG document chunks or retrieval indexes.
- No agent state machines or LLM conversation logs.
- No Qdrant collections or external NoSQL stores.
