"""PostgreSQL integration test fixtures for the papers module.

Integration tests require an explicitly configured ``TEST_DATABASE_URL``
pointing to a database dedicated to tests. The test database is never
inferred from ``DATABASE_URL``: when ``TEST_DATABASE_URL`` is unset,
PostgreSQL integration tests are skipped. The URL is validated before any
destructive setup to prevent accidental use of the development database.

The schema is prepared with Alembic migrations (run as a subprocess against
the test URL), and each test receives a session on a truncated ``papers``
table (TRUNCATE isolation between tests).
"""

import os
import subprocess
import sys
from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

PROJECT_ROOT = Path(__file__).resolve().parents[2]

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

    Truncates the papers table before each test so every test starts from
    an empty, deterministic state.
    """
    engine = create_async_engine(migrated_test_database, poolclass=NullPool)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with session_factory() as session:
        await session.execute(text("TRUNCATE TABLE papers RESTART IDENTITY"))
        await session.commit()
        yield session
        await session.rollback()
    await engine.dispose()
