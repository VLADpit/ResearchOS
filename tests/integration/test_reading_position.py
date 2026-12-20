"""PostgreSQL integration tests for the reading-position feature (Task 07.3-T2).

Requires the dedicated ``TEST_DATABASE_URL`` infrastructure from
``tests/conftest.py`` (skipped when unset). Persistence goes through the real
``ReadingPositionRepository`` and ``ReadingPositionService`` transaction
logic against the migrated test database.
"""

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from researchos.api.deps import get_reading_position_service
from researchos.documents.models import Document, ExtractionResult, StructuredExtraction
from researchos.main import create_app
from researchos.papers.models import Paper
from researchos.workspace.service import ReadingPositionService

# Repository root (two levels up from tests/integration/): alembic reads its
# config from the working directory, so the subprocess must run there.
PROJECT_ROOT = Path(__file__).resolve().parents[2]

POSITION_URL = "/api/v1/papers/1/reading-position"

VALID_BODY = {
    "document_id": 11,
    "structured_extraction_id": 21,
    "section_id": "sec-1",
    "paragraph_index": 1,
}


@pytest.fixture
async def pg_client(pg_session: AsyncSession):
    """API client wired to a real service on the migrated test database."""
    service = ReadingPositionService(pg_session)
    app = create_app()

    async def override_get_reading_position_service():
        yield service

    app.dependency_overrides[get_reading_position_service] = override_get_reading_position_service
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, service


async def _seed(session: AsyncSession) -> None:
    """Insert one full paper -> document -> extraction -> artifact chain.

    Each level is flushed before the next one: no ORM ``relationship()``
    exists between these models, so the unit of work cannot infer the
    foreign-key ordering on its own.
    """
    session.add(
        Paper(
            id=1,
            source="openalex",
            external_id="W1",
            title="Example paper",
            doi=None,
            publication_year=None,
            publication_date=None,
            abstract=None,
            authors=[],
            raw_metadata={},
        )
    )
    await session.flush()
    session.add(
        Document(
            id=11,
            paper_id=1,
            original_filename="paper.pdf",
            mime_type="application/pdf",
            file_size_bytes=1024,
            sha256_checksum="ab" * 32,
            storage_key="sha256/ab/abcd.pdf",
            status="completed",
            attempts=1,
        )
    )
    await session.flush()
    session.add(
        ExtractionResult(
            id=31,
            document_id=11,
            parser_name="pypdf",
            parser_version="1.0.0",
            page_count=1,
            extracted_metadata={},
            pages=[{"page_number": 1, "text": "body text"}],
            warnings=[],
        )
    )
    await session.flush()
    session.add(
        StructuredExtraction(
            id=21,
            source_extraction_id=31,
            structurer_name="heuristic-segmenter",
            structurer_version="0.1.0",
            input_sha256="cd" * 32,
            structured_data={
                "schema_version": 1,
                "sections": [
                    {"section_id": "sec-1", "paragraphs": [{"index": 0}, {"index": 1}]},
                ],
            },
            warnings=[],
        )
    )
    await session.commit()


async def _count(session: AsyncSession) -> int:
    return await session.scalar(text("SELECT count(*) FROM reading_position")) or 0


class TestReadingPositionPersistence:
    async def test_put_then_get_round_trip(self, pg_client) -> None:
        client, service = pg_client
        await _seed(service._session)

        put = await client.put(POSITION_URL, json=VALID_BODY)
        assert put.status_code == 200
        assert put.json()["paper_id"] == 1
        assert put.json()["document_id"] == 11
        assert put.json()["structured_extraction_id"] == 21
        assert put.json()["section_id"] == "sec-1"
        assert put.json()["paragraph_index"] == 1

        get = await client.get(POSITION_URL)
        assert get.status_code == 200
        assert get.json()["paragraph_index"] == 1
        assert await _count(service._session) == 1

    async def test_put_replaces_the_single_row(self, pg_client) -> None:
        client, service = pg_client
        await _seed(service._session)

        first = await client.put(POSITION_URL, json=VALID_BODY)
        second = await client.put(POSITION_URL, json={**VALID_BODY, "paragraph_index": 0})

        assert first.status_code == 200
        assert second.status_code == 200
        assert second.json()["paragraph_index"] == 0
        assert await _count(service._session) == 1

    async def test_unknown_section_is_rejected_and_stores_nothing(self, pg_client) -> None:
        client, service = pg_client
        await _seed(service._session)

        response = await client.put(POSITION_URL, json={**VALID_BODY, "section_id": "sec-missing"})

        assert response.status_code == 422
        assert await _count(service._session) == 0

    async def test_stale_position_survives_a_new_artifact(self, pg_client) -> None:
        # A position pinned to artifact 21 stays untouched when a newer
        # artifact (22) exists: the API returns it as stored; restoring it
        # into the newer version is the reader's decision.
        client, service = pg_client
        await _seed(service._session)
        service._session.add(
            StructuredExtraction(
                id=22,
                source_extraction_id=31,
                structurer_name="heuristic-segmenter",
                structurer_version="0.2.0",
                input_sha256="ef" * 32,
                structured_data={"schema_version": 1, "sections": []},
                warnings=[],
            )
        )
        await service._session.commit()

        await client.put(POSITION_URL, json=VALID_BODY)
        get = await client.get(POSITION_URL)

        assert get.status_code == 200
        assert get.json()["structured_extraction_id"] == 21


class TestReadingPositionConstraints:
    async def test_foreign_key_protects_the_paper(self, pg_client) -> None:
        _, service = pg_client
        await _seed(service._session)
        await client_put(service, VALID_BODY)

        with pytest.raises(IntegrityError):
            await service._session.execute(text("DELETE FROM papers WHERE id = 1"))
            await service._session.commit()
        await service._session.rollback()

    async def test_foreign_key_protects_the_document(self, pg_client) -> None:
        _, service = pg_client
        await _seed(service._session)
        await client_put(service, VALID_BODY)

        with pytest.raises(IntegrityError):
            await service._session.execute(text("DELETE FROM documents WHERE id = 11"))
            await service._session.commit()
        await service._session.rollback()

    async def test_check_rejects_negative_paragraph_index(self, pg_client) -> None:
        _, service = pg_client
        await _seed(service._session)
        # asyncpg surfaces the CHECK violation at execute time; the commit is
        # included so the statement also fails if the driver defers it.
        with pytest.raises(IntegrityError):
            await service._session.execute(
                text(
                    "INSERT INTO reading_position "
                    "(paper_id, document_id, structured_extraction_id, section_id, paragraph_index) "
                    "VALUES (1, 11, 21, 'sec-1', -1)"
                )
            )
            await service._session.commit()
        await service._session.rollback()


async def client_put(service: ReadingPositionService, body: dict) -> None:
    """Persist one position through the real service (no HTTP involved)."""
    await service.save_position(
        1,
        document_id=body["document_id"],
        structured_extraction_id=body["structured_extraction_id"],
        section_id=body["section_id"],
        paragraph_index=body["paragraph_index"],
    )


class TestConcurrentSaves:
    async def test_concurrent_puts_keep_exactly_one_row(
        self, pg_session: AsyncSession, migrated_test_database: str
    ) -> None:
        """Two simultaneous saves for one paper converge to a single row."""
        await _seed(pg_session)

        engine = create_async_engine(migrated_test_database, poolclass=NullPool)
        factory = async_sessionmaker(engine, expire_on_commit=False)

        async def _save(paragraph_index: int) -> None:
            async with factory() as session:
                concurrent_service = ReadingPositionService(session)
                await concurrent_service.save_position(
                    1,
                    document_id=11,
                    structured_extraction_id=21,
                    section_id="sec-1",
                    paragraph_index=paragraph_index,
                )

        try:
            await asyncio.gather(_save(0), _save(1))
        finally:
            await engine.dispose()

        assert await _count(pg_session) == 1


def _alembic(database_url: str, *args: str) -> None:
    """Run one alembic command against the test database (fails hard on error)."""
    env = {**os.environ, "DATABASE_URL": database_url}
    subprocess.run(
        [sys.executable, "-I", "-m", "alembic", *args],
        cwd=PROJECT_ROOT,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )


def _alembic_output(database_url: str, *args: str) -> str:
    """Run one alembic command and return its stdout."""
    env = {**os.environ, "DATABASE_URL": database_url}
    result = subprocess.run(
        [sys.executable, "-I", "-m", "alembic", *args],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def test_reading_position_migration_is_reversible(migrated_test_database: str) -> None:
    """Revision 0009 is fully reversible and returns to head cleanly."""
    try:
        _alembic(migrated_test_database, "downgrade", "0008_library_state")
        current = _alembic_output(migrated_test_database, "current")
        assert "0008_library_state" in current.splitlines()[0]
    finally:
        _alembic(migrated_test_database, "upgrade", "head")
    current = _alembic_output(migrated_test_database, "current")
    # Head is the latest revision in the chain (0012 active-provider selection
    # sits on top of 0011 provider settings, 0010 visual tables and 0009
    # reading position); the upgrade must restore everything.
    assert "0012_active_provider" in current.splitlines()[0]
