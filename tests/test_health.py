from unittest.mock import AsyncMock

import pytest
from sqlalchemy.exc import SQLAlchemyError


@pytest.mark.asyncio
async def test_health_endpoint(client) -> None:
    """GET /health returns healthy status without database access."""
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "healthy"}


@pytest.mark.asyncio
async def test_readiness_endpoint_ready(client, mock_session) -> None:
    """GET /health/ready returns ready when database is reachable."""
    response = await client.get("/health/ready")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ready"
    assert data["database"] == "connected"


@pytest.mark.asyncio
async def test_readiness_endpoint_not_ready(client, mock_session) -> None:
    """GET /health/ready returns 503 when database is unreachable."""
    mock_session.execute = AsyncMock(side_effect=SQLAlchemyError("connection failed"))

    response = await client.get("/health/ready")
    assert response.status_code == 503
    data = response.json()
    assert data["detail"]["status"] == "not ready"
    assert data["detail"]["database"] == "disconnected"
