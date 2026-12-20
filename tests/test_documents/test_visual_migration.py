"""Migration 0010 integration tests against the dedicated test database.

Verifies the full migration lifecycle of ``0010_create_visual_extraction_tables``
on the validated PostgreSQL test database (``TEST_DATABASE_URL`` pattern,
no SQLite fallback):

- ``alembic upgrade head`` creates both tables with all contract constraints
  and the partial unique dedupe index;
- ``alembic downgrade -1`` removes both tables and their indexes completely;
- a re-upgrade restores the schema, including from a fully-downgraded
  (clean) database.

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

_VISUAL_TABLES = {"visual_extraction_runs", "visual_assets"}
_VISUAL_INDEXES = {
    "ix_visual_extraction_runs_document_id",
    "uq_visual_runs_active_dedupe",
    "ix_visual_assets_run_id",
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


async def _visual_state(database_url: str) -> tuple[set[str], set[str]]:
    """Return (existing visual tables, existing visual indexes)."""
    tables = await _query_scalars(
        database_url,
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = 'public' AND table_name IN "
        "('visual_extraction_runs', 'visual_assets')",
    )
    indexes = await _query_scalars(
        database_url,
        "SELECT indexname FROM pg_indexes WHERE tablename IN "
        "('visual_extraction_runs', 'visual_assets')",
    )
    return tables, indexes


class TestVisualMigration:
    async def test_upgrade_head_creates_visual_schema(
        self, test_database_url: str, migrated_test_database: str
    ) -> None:
        """The session-migrated database is at head and carries the full contract."""
        current = _run_alembic(test_database_url, "current")
        assert "0012_active_provider" in current
        assert "(head)" in current

        tables, indexes = await _visual_state(test_database_url)
        assert _VISUAL_TABLES <= tables
        assert _VISUAL_INDEXES <= indexes

        # The dedupe index is a real partial unique index over the full key.
        indexdefs = await _query_scalars(
            test_database_url,
            "SELECT indexdef FROM pg_indexes WHERE indexname = 'uq_visual_runs_active_dedupe'",
        )
        assert len(indexdefs) == 1
        indexdef = indexdefs.pop()
        assert "UNIQUE INDEX" in indexdef
        assert "'pending'" in indexdef
        assert "'processing'" in indexdef
        for column in (
            "document_id",
            "source_extraction_id",
            "extractor_name",
            "extractor_version",
            "input_sha256",
            "engine_params_sha256",
        ):
            assert column in indexdef

        runs_constraints = await _query_scalars(
            test_database_url,
            "SELECT conname FROM pg_constraint WHERE conrelid = 'visual_extraction_runs'::regclass",
        )
        assert {
            "pk_visual_extraction_runs",
            "fk_visual_extraction_runs_document_id",
            "fk_visual_extraction_runs_source_extraction_id",
            "ck_visual_extraction_runs_engine_params_sha256_format",
            "ck_visual_extraction_runs_input_sha256_format",
            "ck_visual_extraction_runs_status_supported",
            "ck_visual_extraction_runs_attempts_nonnegative",
            "ck_visual_extraction_runs_page_count_nonnegative",
            "ck_visual_extraction_runs_asset_count_nonnegative",
            "ck_visual_extraction_runs_completed_at",
        } <= runs_constraints

        assets_constraints = await _query_scalars(
            test_database_url,
            "SELECT conname FROM pg_constraint WHERE conrelid = 'visual_assets'::regclass",
        )
        assert {
            "pk_visual_assets",
            "fk_visual_assets_run_id",
            "uq_visual_assets_placement",
            "ck_visual_assets_page_number_min",
            "ck_visual_assets_ordinal_nonnegative",
            "ck_visual_assets_method_supported",
            "ck_visual_assets_asset_type_supported",
            "ck_visual_assets_type_source_supported",
            "ck_visual_assets_type_confidence_range",
            "ck_visual_assets_content_sha256_format",
            "ck_visual_assets_file_size_positive",
            "ck_visual_assets_page_rotation_supported",
            "ck_visual_assets_caption_kind_supported",
            "ck_visual_assets_caption_position_supported",
            "ck_visual_assets_caption_number_positive",
            "ck_visual_assets_caption_confidence_range",
        } <= assets_constraints

    async def test_downgrade_drops_and_reupgrade_restores(
        self, test_database_url: str, migrated_test_database: str
    ) -> None:
        """Downgrading below 0010 removes both tables; ``upgrade head`` restores them.

        Migrations 0011 (provider settings) and 0012 (active provider) sit on
        top of 0010, so a single ``-1`` step no longer reaches the visual
        tables: the downgrade targets the 0009 revision explicitly.
        """
        _run_alembic(test_database_url, "downgrade", "0009_reading_position")
        try:
            tables, indexes = await _visual_state(test_database_url)
            assert not tables & _VISUAL_TABLES
            assert not indexes & _VISUAL_INDEXES
            current = _run_alembic(test_database_url, "current")
            assert "0010_visual_assets" not in current
        finally:
            # Always restore head so the rest of the suite keeps working.
            _run_alembic(test_database_url, "upgrade", "head")

        tables, indexes = await _visual_state(test_database_url)
        assert _VISUAL_TABLES <= tables
        assert _VISUAL_INDEXES <= indexes

    async def test_clean_database_full_chain_applies_0010(
        self, test_database_url: str, migrated_test_database: str
    ) -> None:
        """Migration 0010 applies cleanly on a fully-downgraded database."""
        _run_alembic(test_database_url, "downgrade", "base")
        try:
            tables, _ = await _visual_state(test_database_url)
            assert not tables & _VISUAL_TABLES
        finally:
            _run_alembic(test_database_url, "upgrade", "head")

        tables, indexes = await _visual_state(test_database_url)
        assert _VISUAL_TABLES <= tables
        assert _VISUAL_INDEXES <= indexes
        current = _run_alembic(test_database_url, "current")
        assert "0012_active_provider" in current
