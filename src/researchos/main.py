from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI

from .api.deps import get_session  # noqa: F401  (ensures deps module is imported)
from .core.config import get_settings
from .core.database import dispose_db, init_db
from .core.logging import setup_logging
from .health.router import router as health_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    await init_db()
    yield
    await dispose_db()


def create_app() -> FastAPI:
    """Application factory: build and configure the FastAPI instance."""
    settings = get_settings()
    setup_logging(level="DEBUG" if settings.debug else "INFO")

    app = FastAPI(
        title=settings.app_name,
        debug=settings.debug,
        lifespan=lifespan,
    )

    app.include_router(health_router, prefix="/health", tags=["health"])

    return app


def main() -> None:
    """Entry point for the `researchos` console script."""
    settings = get_settings()
    uvicorn.run(
        "researchos.main:create_app",
        factory=True,
        host="0.0.0.0",
        port=8000,
        reload=settings.debug,
    )


if __name__ == "__main__":
    main()
