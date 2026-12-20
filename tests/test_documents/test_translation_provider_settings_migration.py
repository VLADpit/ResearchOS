"""Migration 0011/0012 integration tests against the dedicated test database.

Verifies the migration lifecycle of the provider settings tables on the
validated PostgreSQL test database (``TEST_DATABASE_URL`` pattern, no SQLite
fallback):

- ``alembic upgrade head`` creates ``translation_provider_settings`` with the
  unique provider constraint and the timeout CHECK, and adds no foreign keys;
- migration ``0012_active_provider`` (head) adds the persisted active-provider
  choice: the ``is_active`` column plus the single-active partial unique index;
- ``alembic downgrade -1`` (0012 is head) removes only the ``is_active``
  column and its index; ``downgrade -2`` additionally removes the table;
- a re-upgrade restores the schema.

Alembic runs as an isolated subprocess pointed at the test database, exactly
like the ``migrated_test_database`` fixture in ``tests/conftest.py``.
"""

import os
import subprocess
import sys
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

PROJECT_ROOT = Path(__file__).resolve().parents[2]

_SETTINGS_TABLE = "translation_provider_settings"
_ACTIVE_INDEX = "uq_translation_provider_settings_single_active"


def _run_alembic(database_url: str, *args: str) -> str:
    """Run an Alembic command against the test database in isolated mode."""
    env = {**os.environ, "DATABASE_URL": database_url}
    result = subprocess.run(
        [sys.executable, "-I", "-m", "alembic", *args],
        cwd=PROJECT_ROOT,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


async def _settings_state(database_url: str) -> tuple[set[str], set[str]]:
    """Return (existing settings-related tables, constraint names)."""
    engine = create_async_engine(database_url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            tables = {
                str(row)
                for row in (
                    await connection.execute(
                        text(
                            "SELECT table_name FROM information_schema.tables "
                            "WHERE table_schema = 'public' "
                            "AND table_name = 'translation_provider_settings'"
                        )
                    )
                ).scalars()
            }
            constraints = {
                str(row)
                for row in (
                    await connection.execute(
                        text(
                            "SELECT conname FROM pg_constraint "
                            "WHERE conrelid = to_regclass('translation_provider_settings')"
                        )
                    )
                ).scalars()
            }
    finally:
        await engine.dispose()
    return tables, constraints


async def _settings_columns(database_url: str) -> set[str]:
    """Return the column names of the settings table (empty when absent)."""
    engine = create_async_engine(database_url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            return {
                str(row)
                for row in (
                    await connection.execute(
                        text(
                            "SELECT column_name FROM information_schema.columns "
                            "WHERE table_schema = 'public' "
                            "AND table_name = 'translation_provider_settings'"
                        )
                    )
                ).scalars()
            }
    finally:
        await engine.dispose()


async def _active_index_names(database_url: str) -> set[str]:
    """Return the index names defined on the settings table."""
    engine = create_async_engine(database_url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            return {
                str(row)
                for row in (
                    await connection.execute(
                        text(
                            "SELECT indexname FROM pg_indexes "
                            "WHERE tablename = 'translation_provider_settings'"
                        )
                    )
                ).scalars()
            }
    finally:
        await engine.dispose()


class TestProviderSettingsMigration:
    async def test_upgrade_head_creates_settings_table(
        self, test_database_url: str, migrated_test_database: str
    ) -> None:
        """The session-migrated database is at head and carries the contract."""
        current = _run_alembic(test_database_url, "current")
        assert "0012_active_provider" in current
        assert "(head)" in current

        tables, constraints = await _settings_state(test_database_url)
        assert _SETTINGS_TABLE in tables
        assert {
            "pk_translation_provider_settings",
            "uq_translation_provider_settings_provider_name",
            "ck_translation_provider_settings_timeout_positive",
        } <= constraints
        # Purely additive: the migrations introduce no foreign keys.
        assert not any(name.startswith("fk_") for name in constraints)

    async def test_head_migration_adds_active_provider_contract(
        self, test_database_url: str, migrated_test_database: str
    ) -> None:
        """0012 adds the ``is_active`` column and the single-active index."""
        columns = await _settings_columns(test_database_url)
        assert "is_active" in columns
        indexes = await _active_index_names(test_database_url)
        assert _ACTIVE_INDEX in indexes

    async def test_downgrade_one_removes_only_the_active_column(
        self, test_database_url: str, migrated_test_database: str
    ) -> None:
        """0012 is head: ``downgrade -1`` drops the column and its index but
        keeps the settings table (0011's contract) intact."""
        _run_alembic(test_database_url, "downgrade", "-1")
        try:
            current = _run_alembic(test_database_url, "current")
            assert "0012_active_provider" not in current
            assert "0011_provider_settings" in current
            columns = await _settings_columns(test_database_url)
            assert "is_active" not in columns
            assert "provider_name" in columns
            indexes = await _active_index_names(test_database_url)
            assert _ACTIVE_INDEX not in indexes
            tables, _ = await _settings_state(test_database_url)
            assert _SETTINGS_TABLE in tables
        finally:
            # Always restore head so the rest of the suite keeps working.
            _run_alembic(test_database_url, "upgrade", "head")

        columns = await _settings_columns(test_database_url)
        assert "is_active" in columns
        current = _run_alembic(test_database_url, "current")
        assert "0012_active_provider" in current
        assert "(head)" in current

    async def test_downgrade_two_drops_table_and_reupgrade_restores(
        self, test_database_url: str, migrated_test_database: str
    ) -> None:
        """``downgrade -2`` (0012 + 0011) removes the settings table again."""
        _run_alembic(test_database_url, "downgrade", "-2")
        try:
            tables, constraints = await _settings_state(test_database_url)
            assert _SETTINGS_TABLE not in tables
            assert not constraints
            current = _run_alembic(test_database_url, "current")
            assert "0011_provider_settings" not in current
            assert "0010_visual_assets" in current
        finally:
            # Always restore head so the rest of the suite keeps working.
            _run_alembic(test_database_url, "upgrade", "head")

        tables, _ = await _settings_state(test_database_url)
        assert _SETTINGS_TABLE in tables
        current = _run_alembic(test_database_url, "current")
        assert "0012_active_provider" in current
        assert "(head)" in current
