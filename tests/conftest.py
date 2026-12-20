import asyncio
import os
import subprocess
import sys
from collections.abc import AsyncGenerator, Iterator
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

# Ensure DATABASE_URL is set before the app imports core.config
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost:5432/test")

from researchos.core.database import get_session  # noqa: E402
from researchos.main import create_app  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _isolate_local_env_file() -> Iterator[None]:
    """Keep the developer's local ``.env`` away from every test.

    ``Settings.model_config`` points ``env_file`` at the repository-root
    ``.env``, so a local development file (``DEBUG=true``,
    ``WORKER_ENABLED=true``, ...) would silently override the defaults and
    the explicit values the tests assert. The dotenv source is disabled for
    the whole test session and the settings cache is reset around it.
    Environment variables themselves are untouched: tests that need them
    set them via ``monkeypatch``/``os.environ`` as before, and the user's
    ``.env`` file is never modified or deleted.
    """
    from researchos.core.config import Settings, get_settings

    original_env_file = Settings.model_config.get("env_file")
    Settings.model_config["env_file"] = None
    get_settings.cache_clear()
    yield
    Settings.model_config["env_file"] = original_env_file
    get_settings.cache_clear()


@pytest.fixture(scope="session")
def event_loop() -> asyncio.AbstractEventLoop:
    """Create an event loop for the test session."""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture
def mock_session() -> AsyncMock:
    """Provide a mocked async SQLAlchemy session for tests."""
    session = AsyncMock(spec=AsyncSession)
    session.execute = AsyncMock()  # type: ignore[method-assign]
    return session


@pytest.fixture
async def client(mock_session: AsyncMock) -> AsyncGenerator[AsyncClient, None]:
    """Provide an httpx AsyncClient against the FastAPI app with DB dependency overridden."""

    async def override_get_session() -> AsyncGenerator[AsyncSession, None]:
        yield mock_session  # type: ignore[misc]

    app = create_app()
    app.dependency_overrides[get_session] = override_get_session

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac

    app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# PostgreSQL integration infrastructure (shared by all test packages).
# Moved from tests/test_papers/conftest.py so every test package can reuse
# the same migrated, TRUNCATE-isolated test database.
# ---------------------------------------------------------------------------

PROJECT_ROOT = Path(__file__).resolve().parents[1]

_REQUIRED_DRIVER = "postgresql+asyncpg"


def _validate_test_database_url(url: str) -> None:
    """Fail hard when the URL does not look like a dedicated test database.

    Guards against destructive test setup running against the development
    database or any non-test database.
    """
    parsed = make_url(url)
    if parsed.drivername != _REQUIRED_DRIVER:
        raise RuntimeError(
            f"TEST_DATABASE_URL must use the postgresql+asyncpg driver, got {parsed.drivername!r}"
        )
    database = parsed.database or ""
    dev_url = os.environ.get("DATABASE_URL")
    if dev_url and make_url(dev_url).database == database:
        raise RuntimeError(
            "TEST_DATABASE_URL must not point to the same database as "
            "DATABASE_URL; integration tests truncate tables."
        )
    if "test" not in database.lower():
        raise RuntimeError(
            "TEST_DATABASE_URL database name must contain 'test' to prevent "
            "accidental use of a non-test database."
        )


@pytest.fixture(scope="session")
def test_database_url() -> str:
    """Return the validated TEST_DATABASE_URL, skipping tests when unset."""
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set; skipping PostgreSQL integration tests")
    _validate_test_database_url(url)
    return url


@pytest.fixture(scope="session")
def migrated_test_database(test_database_url: str) -> str:
    """Apply Alembic migrations to the test database once per session.

    Alembic reads DATABASE_URL from the environment, so it is run as a
    subprocess with DATABASE_URL pointed at the validated test database.
    ``-I`` (isolated mode) keeps the repository-root ``alembic/`` script
    directory from shadowing the installed alembic package on sys.path.
    """
    env = {**os.environ, "DATABASE_URL": test_database_url}
    subprocess.run(
        [sys.executable, "-I", "-m", "alembic", "upgrade", "head"],
        cwd=PROJECT_ROOT,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    return test_database_url


@pytest.fixture
async def pg_session(migrated_test_database: str) -> AsyncGenerator[AsyncSession, None]:
    """Provide an AsyncSession on a clean, migrated test database.

    Truncates all domain tables before each test so every test starts from
    an empty, deterministic state. The multi-table TRUNCATE satisfies
    foreign-key dependencies without CASCADE.
    """
    engine = create_async_engine(migrated_test_database, poolclass=NullPool)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with session_factory() as session:
        await session.execute(
            text(
                "TRUNCATE TABLE reading_position, paper_library_state, "
                "translation_provider_settings, "
                "visual_assets, visual_extraction_runs, "
                "translated_segments, translation_runs, "
                "structured_extractions, extraction_results, "
                "documents, papers RESTART IDENTITY"
            )
        )
        await session.commit()
        yield session
        await session.rollback()
    await engine.dispose()
