import pytest


@pytest.mark.asyncio
async def test_health_endpoint(client) -> None:
    """GET /health returns healthy status without database access."""
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "healthy"}


@pytest.mark.asyncio
async def test_readiness_endpoint(client, mock_session) -> None:
    """GET /health/ready returns ready when database is reachable.

    Uses the mocked session from conftest so no live PostgreSQL is required.
    """
    response = await client.get("/health/ready")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ready"
    assert data["database"] == "connected"
