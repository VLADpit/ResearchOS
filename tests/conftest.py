import asyncio
import os
from typing import AsyncGenerator
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

# Ensure DATABASE_URL is set before the app imports core.config
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost:5432/test")

from researchos.core.database import get_session  # noqa: E402
from researchos.main import create_app  # noqa: E402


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
