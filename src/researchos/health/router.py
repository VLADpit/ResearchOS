from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.database import get_session

router = APIRouter()


@router.get("", response_model=dict[str, Any])
async def health() -> dict[str, Any]:
    """Liveness check — returns immediately without database access."""
    return {"status": "healthy"}


@router.get("/ready", response_model=dict[str, Any])
async def readiness(
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> dict[str, Any]:
    """Readiness check — verifies database connectivity."""
    await session.execute(text("SELECT 1"))
    return {"status": "ready", "database": "connected"}
