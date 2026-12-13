# ResearchOS

ResearchOS is an evidence-grounded AI-assisted scientific research platform.
Sprint 0 delivers the engineering foundation: modular monolith, FastAPI,
SQLAlchemy 2.0 async, asyncpg, Alembic migrations, Docker, and CI.

## Architecture

ResearchOS follows a modular monolith pattern: a single deployable unit
with explicit module boundaries. The current Sprint 0 foundation includes:

- `core/` - configuration, async database engine/session, structured logging
- `health/` - health and readiness endpoints
- `api/` - FastAPI dependency providers
- `alembic/` - database migration configuration

No AI agents, RAG, embeddings, LLM integrations, Qdrant, or microservices are
part of this project.

## Prerequisites

- Python 3.12+
- [uv](https://github.com/astral-sh/uv) (recommended)
- PostgreSQL (for the database-backed readiness check)
- Docker Desktop (for containerized development)

## Local Development

### 1. Clone and enter the directory

```powershell
cd ResearchOS
```

### 2. Synchronize dependencies

```powershell
uv sync
```

This installs production and development dependencies from `uv.lock`.

### 3. Configure environment

Copy `.env.example` to `.env` and adjust values:

```powershell
Copy-Item .env.example .env
```

At minimum, set `DATABASE_URL` to point to a PostgreSQL instance:

```ini
DATABASE_URL=postgresql+asyncpg://user:password@localhost:5432/researchos
APP_ENV=development
DEBUG=true
```

### 4. Run the application

```powershell
uv run researchos
```

Or run via uvicorn directly:

```powershell
uv run uvicorn researchos.main:create_app --factory --reload
```

The API is available at `http://localhost:8000`.

### 5. Run the linter, type checker, and tests

```powershell
# Lint
uv run ruff check
uv run ruff format --check

# Type check
uv run mypy src

# Tests
uv run pytest
```

### 6. Database migrations

Create a new migration:

```powershell
uv run alembic revision --autogenerate -m "description"
```

Apply migrations:

```powershell
uv run alembic upgrade head
```

## Docker

### Using docker compose

```powershell
docker compose up --build
```

This starts the ResearchOS API and a PostgreSQL database. The API is available
at `http://localhost:8000`.

To stop and remove containers:

```powershell
docker compose down
```

### Using Docker directly

```powershell
docker build -t researchos .
docker run -p 8000:8000 -e DATABASE_URL=postgresql+asyncpg://... researchos
```

## CI

GitHub Actions runs on every push and pull request:
- `ruff check` - linting
- `ruff format --check` - formatting
- `mypy src` - static type checking
- `pytest` - unit and integration tests
- `alembic upgrade head` - migration validation (with PostgreSQL service)

## Project Structure

```
ResearchOS/
├── src/researchos/
│   ├── __init__.py        # Package exports
│   ├── main.py            # Application factory + console entry point
│   ├── core/
│   │   ├── config.py      # Pydantic-settings configuration
│   │   ├── database.py    # Async SQLAlchemy engine + session
│   │   └── logging.py     # Structured JSON logging
│   ├── api/
│   │   └── deps.py        # FastAPI dependency providers
│   └── health/
│       └── router.py      # /health and /health/ready endpoints
├── alembic/
│   ├── env.py             # Alembic environment configuration
│   ├── script.py.mako     # Migration template
│   └── versions/          # Migration files (tracked by Git)
├── tests/
│   ├── conftest.py        # Pytest fixtures and async configuration
│   ├── test_health.py     # Health and readiness endpoint tests
│   └── test_config.py     # Settings configuration tests
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
├── uv.lock
├── .env.example           # Environment variable template
├── .gitignore
├── AGENTS.md              # Agent engineering instructions
└── README.md
```

## License

Private - all rights reserved.
