# ResearchOS Data Flow

> **Status:** Design document (Sprint 0). Nothing described here is implemented.
> **Constraint:** No AI agents, RAG, embeddings, LLM integrations, Qdrant, or
> microservices. Data flow documented covers HTTP request lifecycle, database
> access, and background task records only.

## 1. Overview

This document describes how data moves through ResearchOS, from an incoming
HTTP request to the database and back. The application is a synchronous-in-logic
but async-in-I/O FastAPI service: request handling is async, database access
uses SQLAlchemy 2.0 async session + asyncpg, and all business logic runs in the
same process (modular monolith).

## 2. Request lifecycle (HTTP)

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
│  Module router (e.g. projects/router.py)    │
│  - path + method match                      │
│  - Pydantic request schema validation       │
│  - dependency injection: get_session()      │
└─────────────────────────────────────────────┘
  │
  ▼
┌─────────────────────────────────────────────┐
│  Service layer (e.g. projects/service.py)   │
│  - business rules & validation              │
│  - orchestrates repository calls            │
│  - operates within one async session        │
└─────────────────────────────────────────────┘
  │
  ▼
┌─────────────────────────────────────────────┐
│  Repository layer (e.g. projects/repository)│
│  - SQLAlchemy 2.0 async queries             │
│  - selects / inserts / updates / deletes    │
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
PostgreSQL database
  │
  ◀───────────────────────────────────────────┘  (result sets, rows)
┌─────────────────────────────────────────────┐
│  Repository → Service → Router → Pydantic   │
│  response serialization → HTTP response     │
└─────────────────────────────────────────────┘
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

## 5. Background task data flow

The `tasks` module stores task records only. There is **no worker or scheduler** in Sprint 0.

```
External trigger (future) / API call
        │
        ▼
┌───────────────────────┐
│  tasks/service.py     │
│  - creates Task record│
│  - sets status=pending│
└───────────────────────┘
        │
        ▼
┌───────────────────────┐
│  tasks/repository.py  │
│  - INSERT into tasks  │
└───────────────────────┘
        │
        ▼
PostgreSQL `tasks` table
        │
        ▼
API returns task_id to client (status can be polled later)
```

Future workers/schedulers would read from the `tasks` table, but no such component is implemented or required.

## 6. Error flow

1. Repository raises SQLAlchemy/asyncpg error (e.g. constraint violation, connection loss).
2. Service catches domain-relevant errors and raises `core.exceptions` domain exceptions.
3. FastAPI global exception handler maps domain exceptions to HTTP status codes (400, 404, 409, 500, etc.).
4. Error response body is a Pydantic-serialized problem object; connection is returned to the pool; session is closed.

## 7. Data flow boundaries (what does NOT happen)

- No data is sent to an LLM, embedding model, or vector store.
- No inter-service HTTP calls (monolith is a single process).
- No message broker or event bus (future extension point only).
- No background worker pulls tasks in Sprint 0.

## 8. Async boundaries

All I/O boundaries are async:

- `uvicorn` → FastAPI (ASGI)
- FastAPI → SQLAlchemy async session
- SQLAlchemy → asyncpg → PostgreSQL

CPU-bound work (if any future) must be explicitly offloaded so the async event loop is not blocked. No such work exists in Sprint 0.
