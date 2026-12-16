"""Migration 0006 integration tests against the dedicated test database.

Verifies the full migration lifecycle of ``0006_create_translation_tables``
on the validated PostgreSQL test database (``TEST_DATABASE_URL`` pattern,
no SQLite fallback):

- ``alembic upgrade head`` creates both tables with all contract constraints
  and the partial unique dedupe index;
- ``alembic downgrade -1`` removes both tables and their indexes completely;
- a re-upgrade restores the schema in a valid state, including from a
  fully-downgraded (clean) database.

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

_TRANSLATION_TABLES = {"translation_runs", "translated_segments"}
_TRANSLATION_INDEXES = {
    "ix_translation_runs_source_extraction_id",
    "uq_translation_runs_active_dedupe",
    "ix_translated_segments_run_id",
}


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


async def _query_scalars(database_url: str, sql: str) -> set[str]:
    """Return one column of raw rows from the test database."""
    engine = create_async_engine(database_url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            rows = (await connection.execute(text(sql))).scalars().all()
    finally:
        await engine.dispose()
    return {str(row) for row in rows}


async def _translation_state(database_url: str) -> tuple[set[str], set[str]]:
    """Return (existing translation tables, existing translation indexes)."""
    tables = await _query_scalars(
        database_url,
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = 'public' AND table_name IN "
        "('translation_runs', 'translated_segments')",
    )
    indexes = await _query_scalars(
        database_url,
        "SELECT indexname FROM pg_indexes WHERE tablename IN "
        "('translation_runs', 'translated_segments')",
    )
    return tables, indexes


class TestTranslationMigration:
    async def test_upgrade_head_creates_translation_schema(
        self, test_database_url: str, migrated_test_database: str
    ) -> None:
        """The session-migrated database is at head and carries the full contract."""
        current = _run_alembic(test_database_url, "current")
        assert "0009_reading_position" in current
        assert "(head)" in current

        tables, indexes = await _translation_state(test_database_url)
        assert _TRANSLATION_TABLES <= tables
        assert _TRANSLATION_INDEXES <= indexes

        # The dedupe index is a real partial unique index over the full key.
        indexdefs = await _query_scalars(
            test_database_url,
            "SELECT indexdef FROM pg_indexes WHERE indexname = 'uq_translation_runs_active_dedupe'",
        )
        assert len(indexdefs) == 1
        indexdef = indexdefs.pop()
        assert "UNIQUE INDEX" in indexdef
        assert "'pending'" in indexdef
        assert "'processing'" in indexdef
        for column in (
            "source_extraction_id",
            "provider_name",
            "provider_version",
            "model_name",
            "input_sha256",
            "glossary_sha256",
            "provider_params_sha256",
        ):
            assert column in indexdef

        # Every contract constraint exists in the real catalog.
        runs_constraints = await _query_scalars(
            test_database_url,
            "SELECT conname FROM pg_constraint WHERE conrelid = 'translation_runs'::regclass",
        )
        assert {
            "pk_translation_runs",
            "fk_translation_runs_source_extraction_id",
            "ck_translation_runs_input_sha256_format",
            "ck_translation_runs_glossary_sha256_format",
            "ck_translation_runs_provider_params_sha256_format",
            "ck_translation_runs_status_supported",
            "ck_translation_runs_attempts_nonnegative",
            "ck_translation_runs_segment_count_nonnegative",
            "ck_translation_runs_translated_count_nonnegative",
        } <= runs_constraints

        segments_constraints = await _query_scalars(
            test_database_url,
            "SELECT conname FROM pg_constraint WHERE conrelid = 'translated_segments'::regclass",
        )
        assert {
            "pk_translated_segments",
            "fk_translated_segments_run_id",
            "ck_translated_segments_paragraph_id_format",
            "ck_translated_segments_kind_supported",
            "ck_translated_segments_paragraph_index_min",
            "ck_translated_segments_section_position_nonnegative",
            "ck_translated_segments_kind_index",
            "uq_translated_segments_position",
            "uq_translated_segments_paragraph_id",
        } <= segments_constraints

    async def test_downgrade_drops_and_reupgrade_restores(
        self, test_database_url: str, migrated_test_database: str
    ) -> None:
        """Downgrading below 0006 removes everything; ``upgrade head`` restores it.

        Migration 0007 (processing stage/origin columns) sits on top of 0006,
        so a single ``-1`` step no longer reaches the translation tables: the
        downgrade targets the 0005 revision explicitly.
        """
        _run_alembic(test_database_url, "downgrade", "0005_structured")
        try:
            tables, indexes = await _translation_state(test_database_url)
            assert not tables & _TRANSLATION_TABLES
            assert not indexes & _TRANSLATION_INDEXES
            current = _run_alembic(test_database_url, "current")
            assert "0006_translation" not in current
        finally:
            # Always restore head so the rest of the suite keeps working.
            _run_alembic(test_database_url, "upgrade", "head")

        tables, indexes = await _translation_state(test_database_url)
        assert _TRANSLATION_TABLES <= tables
        assert _TRANSLATION_INDEXES <= indexes
        current = _run_alembic(test_database_url, "current")
        assert "0009_reading_position" in current

    async def test_clean_database_full_chain_applies_0006(
        self, test_database_url: str, migrated_test_database: str
    ) -> None:
        """Migration 0006 applies cleanly on a fully-downgraded database."""
        _run_alembic(test_database_url, "downgrade", "base")
        try:
            tables, _ = await _translation_state(test_database_url)
            assert not tables & _TRANSLATION_TABLES
        finally:
            _run_alembic(test_database_url, "upgrade", "head")

        tables, indexes = await _translation_state(test_database_url)
        assert _TRANSLATION_TABLES <= tables
        assert _TRANSLATION_INDEXES <= indexes
