"""PostgreSQL integration tests for the library-state API.

Requires the dedicated ``TEST_DATABASE_URL`` infrastructure from
``tests/conftest.py`` (skipped when unset). Persistence goes through the real
``PaperLibraryStateRepository`` and ``PaperLibraryStateService`` transaction
logic against the migrated test database. No provider calls are involved.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.api.deps import get_workspace_service
from researchos.main import create_app
from researchos.papers.models import Paper
from researchos.workspace.models import PaperLibraryState
from researchos.workspace.repository import PaperLibraryStateRepository
from researchos.workspace.service import PaperLibraryStateService

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _alembic(database_url: str, *args: str) -> None:
    env = {**os.environ, "DATABASE_URL": database_url}
    subprocess.run(
        [sys.executable, "-I", "-m", "alembic", *args],
        cwd=PROJECT_ROOT,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )


@pytest.fixture
async def pg_client(
    pg_session: AsyncSession,
):
    """API client wired to a real service on the migrated test database."""
    service = PaperLibraryStateService(pg_session)
    app = create_app()

    async def override_get_workspace_service():
        yield service

    app.dependency_overrides[get_workspace_service] = override_get_workspace_service
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, service


async def _insert_paper(session: AsyncSession, paper_id: int = 1) -> None:
    session.add(
        Paper(
            id=paper_id,
            source="openalex",
            external_id=f"W{paper_id}",
            title="Example paper",
            doi=None,
            publication_year=None,
            publication_date=None,
            abstract=None,
            authors=[],
            raw_metadata={},
        )
    )
    await session.commit()


class TestGetEndpoint:
    async def test_returns_defaults_without_creating_a_row(self, pg_client) -> None:
        client, service = pg_client
        await _insert_paper(service._session)

        response = await client.get("/api/v1/papers/1/library-state")

        assert response.status_code == 200
        assert response.json() == {
            "paper_id": 1,
            "is_favorite": False,
            "read_status": "unread",
        }
        count = await service._session.scalar(text("SELECT count(*) FROM paper_library_state"))
        assert count == 0

    async def test_returns_404_for_unknown_paper(self, pg_client) -> None:
        client, _ = pg_client
        response = await client.get("/api/v1/papers/999999/library-state")
        assert response.status_code == 404
        assert response.json()["detail"] == "Paper not found."


class TestPatchEndpoint:
    async def test_patch_creates_row_on_first_change(self, pg_client) -> None:
        client, service = pg_client
        await _insert_paper(service._session)

        response = await client.patch("/api/v1/papers/1/library-state", json={"is_favorite": True})

        assert response.status_code == 200
        assert response.json() == {
            "paper_id": 1,
            "is_favorite": True,
            "read_status": "unread",
        }
        row = await service._session.get(PaperLibraryState, 1)
        assert row is not None
        assert row.is_favorite is True
        assert row.read_status == "unread"

    @pytest.mark.parametrize("read_status", ["unread", "in_progress", "read"])
    async def test_patch_accepts_every_valid_read_status(self, pg_client, read_status: str) -> None:
        client, service = pg_client
        await _insert_paper(service._session)

        response = await client.patch(
            "/api/v1/papers/1/library-state",
            json={"read_status": read_status},
        )

        assert response.status_code == 200
        assert response.json()["read_status"] == read_status
        row = await service._session.get(PaperLibraryState, 1)
        assert row.read_status == read_status

    async def test_partial_patch_preserves_other_fields(self, pg_client) -> None:
        client, service = pg_client
        await _insert_paper(service._session)
        await client.patch("/api/v1/papers/1/library-state", json={"is_favorite": True})

        response = await client.patch(
            "/api/v1/papers/1/library-state", json={"read_status": "read"}
        )

        assert response.status_code == 200
        assert response.json() == {
            "paper_id": 1,
            "is_favorite": True,
            "read_status": "read",
        }
        row = await service._session.get(PaperLibraryState, 1)
        assert row.is_favorite is True
        assert row.read_status == "read"

    async def test_empty_patch_is_rejected(self, pg_client) -> None:
        client, service = pg_client
        await _insert_paper(service._session)

        response = await client.patch("/api/v1/papers/1/library-state", json={})
        assert response.status_code == 422

    async def test_repeated_patch_is_idempotent(self, pg_client) -> None:
        client, service = pg_client
        await _insert_paper(service._session)

        first = await client.patch(
            "/api/v1/papers/1/library-state",
            json={"is_favorite": True, "read_status": "read"},
        )
        second = await client.patch(
            "/api/v1/papers/1/library-state",
            json={"is_favorite": True, "read_status": "read"},
        )

        assert first.status_code == 200
        assert second.status_code == 200
        assert first.json() == second.json()
        count = await service._session.scalar(text("SELECT count(*) FROM paper_library_state"))
        assert count == 1


class TestConstraints:
    async def test_foreign_key_rejects_unknown_paper(self, pg_client) -> None:
        _, service = pg_client
        repository = PaperLibraryStateRepository(service._session)
        await repository.create_state(999999, is_favorite=True)
        # asyncpg surfaces the violation at execute time; the commit is
        # included so the test also passes if the driver defers it.
        with pytest.raises(IntegrityError):
            await service._session.flush()
            await service._session.commit()
        await service._session.rollback()

    async def test_check_rejects_invalid_read_status(self, pg_client) -> None:
        _, service = pg_client
        await _insert_paper(service._session)
        with pytest.raises(IntegrityError):
            await service._session.execute(
                text("INSERT INTO paper_library_state (paper_id, read_status) VALUES (1, 'bogus')")
            )
            await service._session.commit()
        await service._session.rollback()


def test_migration_can_downgrade_and_upgrade_head(
    migrated_test_database: str,
) -> None:
    """The new revision is fully reversible and returns to head cleanly.

    The downgrade/upgrade window is restored in ``finally`` so other tests
    in the session keep running against the head schema.
    """
    try:
        _alembic(migrated_test_database, "downgrade", "0007_progress_origin")
        current = _alembic_output(migrated_test_database, "current")
        assert "0007_progress_origin" in current.splitlines()[0]
    finally:
        _alembic(migrated_test_database, "upgrade", "head")
    current = _alembic_output(migrated_test_database, "current")
    # Head includes the 0012 active-provider revision added in Task T4.2-B on
    # top of the 0011 provider-settings, 0010 visual-extraction and 0009
    # reading-position revisions.
    assert "0012_active_provider" in current.splitlines()[0]


def _alembic_output(database_url: str, *args: str) -> str:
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
