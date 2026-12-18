# ResearchOS API Design

> **Status:** Sections 1–10 describe the **implemented** API (Sprint 1 Paper
> Discovery + Sprint 2 Document Processing & Structuring). Sections 11–12
> describe the **planned** translation API — nothing there exists in code.
> **Constraint:** No AI agents, RAG, embeddings, Qdrant, or microservices. API
> design covers FastAPI HTTP routes only.

## 1. Overview

The ResearchOS API is a single FastAPI application served by uvicorn (one
process). It follows a modular monolith structure: each feature module
registers its own FastAPI router, and the app layer composes them into one
application instance (`create_app()` in `src/researchos/main.py`).

All API contracts use Pydantic v2 models for request validation and response
serialization. All database access is async (SQLAlchemy 2.0 + asyncpg).

## 2. Application composition

```
src/researchos/main.py
  └── create_app() -> FastAPI
        ├── global exception handlers (api/errors.py)
        ├── lifespan (engine init / dispose, processing worker start when enabled)
        ├── health/router.py    (/health, /health/ready)
        └── routers under /api/v1:
            ├── papers/router.py   (search + local library)
            └── documents/router.py (upload, extractions, structuring)
```

- **App factory:** `create_app()` builds and returns the FastAPI instance.
- **Lifespan:** On startup, the async engine is created (and the PostgreSQL-
  backed processing worker starts if `WORKER_ENABLED=true`); on shutdown, the
  engine is disposed.

## 3. Implemented endpoints (versioned under `/api/v1`)

| Module | Method & path | Purpose |
|--------|---------------|---------|
| papers | `POST /api/v1/papers/search` | Search external source (OpenAlex) and persist results |
| papers | `GET /api/v1/papers?page=&per_page=&q=&is_favorite=&read_status=&sort=` | List locally stored papers with server-side search/filters/sorting (filters and `total` computed in PostgreSQL before pagination) |
| papers | `GET /api/v1/papers/{paper_id}` | Retrieve one paper |
| workspace | `GET /api/v1/papers/library-states?paper_ids=` | Batch library states of several papers (defaults for missing rows; unknown IDs omitted) |
| documents | `POST /api/v1/papers/{paper_id}/documents` | Upload PDF (multipart) for a paper |
| documents | `GET /api/v1/papers/{paper_id}/documents` | List documents of a paper |
| documents | `GET /api/v1/documents/{document_id}` | Retrieve one document (client-facing status) |
| documents | `GET /api/v1/documents/{document_id}/extraction` | Latest successful extraction (`available: false` when none) |
| documents | `GET /api/v1/documents/{document_id}/extractions` | Extraction run history (newest first) |
| documents | `GET /api/v1/documents/{document_id}/extractions/{extraction_id}` | One specific extraction result |
| documents | `POST /api/v1/documents/{document_id}/extractions/{extraction_id}/structure` | Run structural segmentation over one extraction (idempotent) |
| documents | `GET /api/v1/documents/{document_id}/structured-extractions` | Paginated list of structuring artifact summaries |
| documents | `GET /api/v1/documents/{document_id}/structured-extractions/latest` | Latest artifact or `{"available": false}` |
| documents | `GET /api/v1/documents/{document_id}/structured-extractions/{structured_extraction_id}` | Full artifact payload |
| health | `GET /health`, `GET /health/ready` | Liveness / readiness |

There are no `users`, `projects`, or `tasks` endpoints — those never existed.

**Planned (not implemented):** translation routes — see §11.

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

Example (simplified from the implemented documents module):

```python
# documents/router.py (pattern illustration)
@router.get("/{document_id}/extraction", response_model=ExtractionLatestResponse)
async def get_latest_extraction(
    document_id: int,
    session: AsyncSession = Depends(get_session),
):
    return await ExtractionQueryService(session).get_latest(document_id)
```

Route handlers stay thin: validation happens in Pydantic schemas, business
logic and transaction coordination live in services.

## 5. Pydantic schema organization

Each module has `schemas.py` with request and response models (e.g.
`PaperSearchRequest`, `DocumentRead`, `ExtractionResultResponse`). List and
search responses use the pagination envelope `{items, total, page, per_page}`.

Schemas do not expose SQLAlchemy models directly; they convert ORM instances
via `model_validate` or `from_attributes`. Provider-specific response models
and `raw_metadata`/storage keys/processing tokens are never exposed.

## 6. Error handling

- Global exception handlers in `src/researchos/api/errors.py` map domain
  exceptions to HTTP status codes.
- Standard FastAPI validation errors (422) for malformed Pydantic input.
- Error bodies use a fixed, safe `detail` message format; internal exception
  details, upstream bodies, credentials, storage paths, and lease data are
  never returned.
- Unhandled exceptions return 500 without leaking internals.

## 7. Dependencies

`src/researchos/api/deps.py` provides shared dependency providers (e.g.
`get_session()` yielding an `AsyncSession`); module routers may define their
own service-level dependencies. No authentication boundary exists yet.

Dependencies are declared with FastAPI `Depends` and are scoped per request.

## 8. Middleware and lifespan

The application registers global exception handlers and structured logging at
app level; the lifespan manages the engine lifecycle and starts the processing
worker when `WORKER_ENABLED=true`. No CORS or authentication middleware is
configured today.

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
- **No translation endpoints** — the EN→RU Translation API is a **planned extension**. See §11 for the planned design.

## 11. Planned translation API (not implemented)

Storage endpoints are already implemented inside the `documents` module
(see §3), so no separate storage extension point exists. The next planned API
surface is the EN→RU Translation Engine:

- Module boundary: `documents/translation/`.
- Planned route: `POST /api/v1/documents/{document_id}/structured-extractions/{extraction_id}/translate`
- Request: `TranslationRequest` (source artifact reference, language pair `en→ru`, options such as glossary selection)
- Response: `TranslationRunRead` (run id, status, progress, segment counts) plus run-status and translated-segment retrieval endpoints (final contract to be approved before implementation).
- Service: `TranslationService` loads the concrete `StructuredExtraction`, iterates sections with heading+label context, delegates to a replaceable `TranslationProvider`, preserves structure, formulas, numbers, references, and provenance; original text and previous translations remain immutable/versioned. A separate PostgreSQL-backed worker executes runs; completeness/integrity checks gate completion.

Future non-translation extensions (auth, notifications, etc.) are not scoped by any current document and require explicit milestone approval.

## 12. Pydantic schema notes for the planned translation API

Planned schemas follow the same conventions as the implemented modules: input
models validated on POST, response models derived from ORM instances via
`model_validate`/`from_attributes`, pagination envelope `{items, total, page,
per_page}` where lists apply. Exact field names will be finalized when the
milestone is approved; this section describes intent only.
