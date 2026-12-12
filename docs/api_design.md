# ResearchOS API Design

> **Status:** Design document (Sprint 0). Nothing described here is implemented.
> **Constraint:** No AI agents, RAG, embeddings, LLM integrations, Qdrant, or
> microservices. API design covers FastAPI HTTP routes only.

## 1. Overview

The ResearchOS API is a single FastAPI application served by uvicorn (one
process). It follows a modular monolith structure: each feature module
registers its own FastAPI router, and the `api` layer composes them into one
application instance.

All API contracts use Pydantic v2 models for request validation and response
serialization. All database access is async (SQLAlchemy 2.0 + asyncpg).

## 2. Application composition

```
src/researchos/main.py
  └── create_app() -> FastAPI
        ├── core.exception_handlers
        ├── core.middleware (request ID, error handling)
        ├── api/v1/router (version prefix /api/v1)
        │   ├── users/router
        │   ├── projects/router
        │   ├── documents/router
        │   └── tasks/router
        └── lifespan (engine init / dispose)
```

- **App factory:** `create_app()` in `src/researchos/main.py` builds and returns
  the FastAPI instance. This keeps the application testable without importing
  side effects at module load.
- **Entry point:** `src/researchos/__init__.py` `main()` calls `uvicorn.run(
  create_app(), ...)` or delegates to the `researchos` console script.
- **Lifespan:** On startup, the async engine is created; on shutdown, the
  engine is disposed (connection pool closed).

## 3. URL versioning and route structure

All routes are versioned under `/api/v1`:

| Module | Base path | Example routes |
|--------|-----------|----------------|
| `users` | `/api/v1/users` | `GET /users`, `POST /users`, `GET /users/{id}` |
| `projects` | `/api/v1/projects` | `GET /projects`, `POST /projects`, `GET /projects/{id}`, `PATCH /projects/{id}`, `DELETE /projects/{id}` |
| `project_members` | `/api/v1/projects/{id}/members` | `GET`, `POST`, `DELETE` membership |
| `documents` | `/api/v1/documents` | `GET /documents`, `POST /documents`, `GET /documents/{id}` |
| `tasks` | `/api/v1/tasks` | `GET /tasks`, `POST /tasks`, `GET /tasks/{id}` (poll status) |
| `health` | `/health` | `GET /health` (liveness), `GET /health/ready` (readiness) |
| `root` | `/` | `GET /` (service identity) |

Future versions (`/api/v2`) would be added by duplicating the router
composition, not by mutating `v1` routes.

## 4. Request/response pattern

Every feature-module endpoint follows:

1. **Router** receives HTTP request, extracts path/query/body.
2. **Pydantic input schema** validates the request body (422 on invalid).
3. **Dependency injection** provides the async DB session (`get_session`) and any module-scoped dependencies.
4. **Service** executes business logic using repositories.
5. **Pydantic output schema** serializes the response.
6. **FastAPI** returns the response with appropriate status code.

Example (planned, not implemented):

```python
# projects/router.py (illustrative only)
@router.post("/", response_model=ProjectRead, status_code=201)
async def create_project(
    project_in: ProjectCreate,
    session: AsyncSession = Depends(get_session),
):
    project = await ProjectService(session).create(project_in)
    await session.commit()
    return project
```

## 5. Pydantic schema organization

Each module has `schemas.py` with:

- `*Create` — input for POST
- `*Update` — input for PATCH/PUT (partial)
- `*Read` — output for GET responses
- `*List` — paginated list wrapper (`items`, `total`, `skip`, `limit`)

Schemas do not expose SQLAlchemy models directly; they convert ORM instances
via `model_validate` or `from_attributes`.

## 6. Error handling

- Global exception handlers in `api/middleware.py` / `core/exceptions.py` map
  domain exceptions to HTTP status codes.
- Standard FastAPI validation errors (422) for malformed Pydantic input.
- Custom error response shape (planned):

```json
{
  "error": "not_found",
  "message": "Project with id ... does not exist",
  "request_id": "..."
}
```

- Unhandled exceptions return 500 without leaking internals.

## 7. Dependencies

`api/deps.py` (or per-module) provides:

- `get_session()` — yields `AsyncSession` from `core.database`.
- Future: `get_current_user()` — authentication boundary (`extensions/auth`), not implemented in Sprint 0.

Dependencies are declared with FastAPI `Depends` and are scoped per request.

## 8. Middleware (planned)

| Middleware | Purpose |
|------------|---------|
| Request ID | Injects/propagates a request ID header for tracing logs |
| Error handler | Converts domain exceptions to HTTP responses |
| CORS | Configurable CORS for frontend consumption (future) |
| Timing / access log | Structured log line per request |

No authentication middleware in Sprint 0.

## 9. OpenAPI / docs

- FastAPI auto-generates OpenAPI at `/openapi.json`.
- Interactive docs at `/docs` (Swagger UI) and `/redoc`.
- Schema titles/descriptions set in `create_app()` for clarity.

## 10. What is NOT part of the API

- No endpoints for LLM completion, embedding generation, or vector search.
- No RAG query endpoints.
- No Qdrant management endpoints.
- No WebSocket agent channels.
- No gRPC or inter-service API (monolith uses HTTP/JSON only).

## 11. Future extension points

- `extensions/auth` — authentication dependency (`get_current_user`) and auth routes (`/api/v1/auth/*`).
- `extensions/storage` — document upload/download endpoints backed by an abstraction, not direct filesystem coupling.
- `extensions/notifications` — webhook/email notification triggers.
- `extensions/scheduler` — task scheduling endpoints that write to `tasks`.
