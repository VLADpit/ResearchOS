# ResearchOS

ResearchOS is a modular monolith application built with FastAPI, SQLAlchemy 2.0
(async), asyncpg, and Alembic, targeting Python 3.12+.

## Architecture

ResearchOS follows a **modular monolith** pattern: a single deployable unit
with explicit module boundaries. The current Sprint 0 foundation includes:

- `core/` — configuration, async database engine/session, structured logging
- `health/` — health and readiness endpoints
- `api/` — FastAPI dependency providers
- `alembic/` — database migration configuration

No AI agents, RAG, embeddings, LLM integrations, Qdrant, or microservices are
part of this project.

## Prerequisites

- Python 3.12+
- [uv](https://github.com/astral-sh/uv) (recommended)
- PostgreSQL (for the database-backed readiness check)

## Local Development

### 1. Clone and enter the directory

```sh
cd ResearchOS
```

### 2. Synchronize dependencies

```sh
uv sync
```

This installs production and development dependencies from `uv.lock`.

### 3. Configure environment

Create a `.env` file and adjust values:

At minimum, set `DATABASE_URL` to point to a PostgreSQL instance:

```ini
DATABASE_URL=postgresql+asyncpg://user:password@localhost:5432/researchos
APP_ENV=development
DEBUG=true
```

### 4. Run the application

```sh
uv run researchos
```

Or run via uvicorn directly:

```sh
uv run uvicorn researchos.main:create_app --factory --reload
```

The API is available at `http://localhost:8000`.

### 5. Run the linter, type checker, and tests

```sh
# Lint
uv run ruff check
uv run ruff format --check

# Type check
uv run mypy

# Tests
uv run pytest
```

### 6. Database migrations

Create a new migration:

```sh
uv run alembic revision --autogenerate -m "description"
```

Apply migrations:

```sh
uv run alembic upgrade head
```

## Docker

### Using docker-compose

```sh
docker-compose up --build
```

This starts the ResearchOS API and a PostgreSQL database. The API is available
at `http://localhost:8000`.

### Using Docker directly

```sh
docker build -t researchos .
docker run -p 8000:8000 -e DATABASE_URL=postgresql+asyncpg://... researchos
```

## CI

GitHub Actions runs on every push and pull request:
- `ruff check` — linting
- `ruff format --check` — formatting
- `mypy` — static type checking
- `pytest` — unit and integration tests
- `alembic upgrade head` — migration validation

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
├── alembic/               # Database migration configuration
├── tests/                 # Unit and integration tests
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
├── uv.lock
└── README.md
```

## License

Private — all rights reserved.
# ResearchOS

ResearchOS is a modular monolith application built with FastAPI, SQLAlchemy 2.0
(async), asyncpg, and Alembic, targeting Python 3.12+.

## Architecture

ResearchOS follows a **modular monolith** pattern: a single deployable unit
with explicit module boundaries. The current Sprint 0 foundation includes:

- `core/` � configuration, async database engine/session, structured logging
- `health/` � health and readiness endpoints
- `api/` � FastAPI dependency providers
- `alembic/` � database migration configuration

No AI agents, RAG, embeddings, LLM integrations, Qdrant, or microservices are
part of this project.

## Prerequisites

- Python 3.12+
- [uv](https://github.com/astral-sh/uv) (recommended)
- PostgreSQL (for the database-backed readiness check)

## Local Development

### 1. Clone and enter the directory

```sh
cd ResearchOS
```

### 2. Synchronize dependencies

```sh
uv sync
```

This installs production and development dependencies from `uv.lock`.

### 3. Configure environment

Create a `.env` file and adjust values:

At minimum, set `DATABASE_URL` to point to a PostgreSQL instance:

```ini
DATABASE_URL=postgresql+asyncpg://user:password@localhost:5432/researchos
APP_ENV=development
DEBUG=true
```

### 4. Run the application

```sh
uv run researchos
```

Or run via uvicorn directly:

```sh
uv run uvicorn researchos.main:create_app --factory --reload
```

The API is available at `http://localhost:8000`.

### 5. Run the linter, type checker, and tests

```sh
# Lint
uv run ruff check
uv run ruff format --check

# Type check
uv run mypy

# Tests
uv run pytest
```

### 6. Database migrations

Create a new migration:

```sh
uv run alembic revision --autogenerate -m "description"
```

Apply migrations:

```sh
uv run alembic upgrade head
```

## Docker

### Using docker-compose

```sh
docker-compose up --build
```

This starts the ResearchOS API and a PostgreSQL database. The API is available
at `http://localhost:8000`.

### Using Docker directly

```sh
docker build -t researchos .
docker run -p 8000:8000 -e DATABASE_URL=postgresql+asyncpg://... researchos
```

## CI

GitHub Actions runs on every push and pull request:
- `ruff check` � linting
- `ruff format --check` � formatting
- `mypy` � static type checking
- `pytest` � unit and integration tests
- `alembic upgrade head` � migration validation

## Project Structure

```
ResearchOS/
+-- src/researchos/
�   +-- __init__.py        # Package exports
�   +-- main.py            # Application factory + console entry point
�   +-- core/
�   �   +-- config.py      # Pydantic-settings configuration
�   �   +-- database.py    # Async SQLAlchemy engine + session
�   �   L-- logging.py     # Structured JSON logging
�   +-- api/
�   �   L-- deps.py        # FastAPI dependency providers
�   L-- health/
�       L-- router.py      # /health and /health/ready endpoints
+-- alembic/               # Database migration configuration
+-- tests/                 # Unit and integration tests
+-- Dockerfile
+-- docker-compose.yml
+-- pyproject.toml
+-- uv.lock
L-- README.md
```

## License

Private � all rights reserved.
