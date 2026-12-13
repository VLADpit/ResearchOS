"""Smoke tests validating the PostgreSQL test infrastructure (Task 03.0.1).

These tests exercise the fixtures themselves: connectivity, Alembic-managed
schema, and TRUNCATE-based isolation between tests. They do not implement
or test any repository or service logic.
"""

import json

from sqlalchemy import select, text

from researchos.papers.models import Paper


async def test_pg_session_starts_with_empty_papers_table(pg_session) -> None:
    """The fixture must truncate the table so state never leaks between tests."""
    result = await pg_session.execute(select(Paper.id))
    assert result.all() == []


async def test_pg_session_can_insert_and_read_jsonb_rows(pg_session) -> None:
    """The migrated schema supports JSONB persistence via asyncpg.

    asyncpg requires JSONB parameters to be passed as serialized JSON text.
    """
    await pg_session.execute(
        text(
            "INSERT INTO papers (source, external_id, title, authors, raw_metadata) "
            "VALUES ('smoke', 'W1', 'Smoke Paper', :authors, :raw)"
        ),
        params={
            "authors": json.dumps([{"name": "Alice", "external_id": "A1"}]),
            "raw": json.dumps({"unknown_field": {"nested": [1, 2]}}),
        },
    )
    await pg_session.commit()

    paper = (await pg_session.execute(select(Paper))).scalar_one()
    assert paper.source == "smoke"
    assert paper.external_id == "W1"
    assert paper.authors == [{"name": "Alice", "external_id": "A1"}]
    assert paper.raw_metadata == {"unknown_field": {"nested": [1, 2]}}
