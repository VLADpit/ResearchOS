# ResearchOS Development Roadmap

> **Status:** Living document. Sprints 0–2 are implemented in code, and the
> EN→RU Translation Engine milestone (§5) plus the later research workspace,
> visual assets, research reader and Windows desktop application milestones
> are implemented as well (see README "Current implementation status" and
> `docs/`); later roadmap items remain planned only. Planned items do not
> exist in code yet.
> **Constraint:** Modular monolith only. No AI agents, RAG, embeddings,
> Qdrant, or microservices at any stage of this roadmap. The EN→RU Translation
> Engine is the single sanctioned LLM-backed feature, entering through the
> `documents/translation/` module boundary behind a `TranslationProvider`
> abstraction.

## 1. Roadmap principles

- **One deployable unit:** All sprints deliver a single FastAPI application
  against one PostgreSQL database.
- **Module-first:** Each feature is built as a self-contained package under
  `src/researchos/` (`core`, `api`, `papers`, `providers`, `documents`,
  `health`) with clear boundaries and acyclic dependencies.
- **No hidden AI stack:** Beyond the planned Translation Engine, LLM,
  embedding, vector-store, and agent capabilities are excluded at every stage.
- **Quality gates:** Every sprint must be green on `ruff check`, `ruff format
  --check`, `mypy`, `pytest`, and `alembic upgrade head` before merging.

## 2. Sprint 0 — Engineering foundation (implemented)

Project skeleton, tooling, and database foundation: `src/` layout, FastAPI app
factory, Pydantic-settings configuration, async SQLAlchemy + Alembic, Docker
Compose with PostgreSQL, health/readiness endpoints, pytest/ruff/mypy setup,
GitHub Actions CI, structured logging and global exception handling.

## 3. Sprint 1 — Paper Discovery (implemented)

- Provider-independent `Paper` model and `InternalPaperDTO`.
- `PaperProvider` abstraction + OpenAlex integration with response validation,
  normalization, bounded retries, optional API key.
- `PaperRepository` with `(source, external_id)` deduplication and conflict-
  tolerant bulk persistence; `PaperService` coordination.
- REST API: `POST /api/v1/papers/search`, `GET /api/v1/papers`,
  `GET /api/v1/papers/{paper_id}`.
- Unit tests (mocked HTTP) + PostgreSQL integration tests.

## 4. Sprint 2 — Document Processing and Structuring (implemented, foundation)

| Area | Deliverables | Status |
|------|--------------|--------|
| Storage | Content-addressed `StorageAdapter` protocol + local implementation (SHA-256, atomic writes) | Implemented |
| Ingestion | `DocumentService` PDF upload (signature validation, 50 MiB cap, dedup per paper) | Implemented |
| Extraction | `PdfExtractor` protocol + `PypdfExtractor`; append-only `ExtractionResult` rows | Implemented |
| Worker | Persistent PostgreSQL-backed worker: atomic claim, ownership token, leases, crash recovery, bounded retries (disabled by default via `WORKER_ENABLED=false`) | Implemented |
| Retrievability | Extraction latest/history/single-result endpoints | Implemented |
| Structuring | `DocumentStructurer` contract + heuristic-segmenter v0.1.0; provenance spans; idempotent `StructuredExtraction` artifacts; list/latest/by-id endpoints | Implemented |
| Benchmark corpus | Segmentation benchmark corpus, manifest, evaluator schemas, gold draft annotations (adjudication pending) | Implemented (benchmark scope) |

## 5. Milestone: EN→RU Translation Engine (implemented)

> **Status update:** this milestone is implemented in `documents/translation/`
> (persistence migrations `0006`/`0011`/`0012`, service, worker, REST API,
> OpenAI-compatible provider, persisted active-provider selection with
> encrypted provider settings, local `llama-server` provider and the
> DPAPI-protected master-key store). The sequence below is preserved as the
> historical contract the implementation followed; see `README.md` and
> `docs/translation_design.md` for the current state.

Goal: translate a concrete `StructuredExtraction` artifact into Russian while
preserving structure, formulas, numbers, references, and provenance.

Sequence (each step gated on quality checks):

1. **Contract design** — `TranslationProvider` protocol, DTOs, glossary shape;
   approval of planned tables `TranslationRun` + `TranslatedSegment` and an
   Alembic migration.
2. **Persistence** — models + migration for translation run/segment tables
   (owned by the translation module), versioned and immutable: original text
   and previous translations are never mutated.
3. **Service** — `TranslationService`: input is one specific
   `StructuredExtraction`; per-section context (heading + label); completeness
   and integrity verification (every source segment accounted for).
4. **First provider** — one concrete replaceable EN→RU provider; no LLM SDK is
   hardcoded; the model and provider stay swappable behind the abstraction.
5. **Worker** — separate PostgreSQL-backed worker reusing the processing
   worker pattern (atomic claim, lease, bounded retries); no message broker.
6. **API** — planned route
   `POST /api/v1/documents/{document_id}/structured-extractions/{extraction_id}/translate`
   plus run-status and translated-segment retrieval (design in
   `docs/api_design.md` §11–12).

**Definition of done:** a completed run produces `TranslationRun` +
`TranslatedSegment` rows that pass completeness/integrity checks; originals and
earlier runs remain immutable; provider is replaced in tests by a fake.

## 6. Later extension points (unplanned)

These are boundaries only; no implementation is committed by this roadmap.

| Future area | Extension boundary | Constraint |
|-------------|--------------------|------------|
| Additional providers | `providers/` | Must return provider-independent DTOs; no direct DB access |
| Retrieval/evidence | new module | Must not bypass module boundaries; vector stores still excluded unless the milestone explicitly changes |
| Auth/users/projects | `users`, `projects` modules or `extensions/auth` | Routes versioned under `/api/v1` |
| Reports | new module | Must preserve traceability to sources |

## 7. What is explicitly out of scope at every stage

- Microservices, Kafka, Kubernetes, inter-service RPC.
- Autonomous or multi-agent workflows; LangChain/LangGraph.
- Embeddings, RAG, Qdrant or any vector database.
- PyTorch, Transformers, CUDA, model training.
- Frontend application. *(Superseded by a later approved milestone: the React
  research workspace in `frontend/` and the Tauri 2 desktop shell are
  implemented; this line records the original Sprint-era boundary.)*
- LLM usage beyond the planned Translation Engine.

## 8. Cadence and quality gates

- Each sprint ends with a green CI-style check on Windows + Python 3.12:
  `uv sync --locked` → `ruff check` → `ruff format --check` → `mypy` →
  `pytest` → `alembic upgrade head`.
- No sprint merges with failing lint, type, test, or migration checks.
