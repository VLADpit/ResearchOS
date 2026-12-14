from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import APIRouter, FastAPI

from .api.deps import get_session  # noqa: F401  (ensures deps module is imported)
from .api.errors import register_exception_handlers
from .core.config import get_settings
from .core.database import dispose_db, init_db
from .core.logging import setup_logging
from .documents.router import documents_router, papers_documents_router
from .documents.storage import LocalStorageAdapter
from .health.router import router as health_router
from .papers.router import router as papers_router
from .providers.openalex import OpenAlexProvider


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # One application-scoped provider (and its HTTP client) for all requests;
    # cleanup runs even if startup or shutdown raises.
    provider = OpenAlexProvider()
    app.state.provider = provider
    # Application-scoped storage adapter; constructing it provisions the
    # configured storage root directory (never created at import time).
    app.state.storage = LocalStorageAdapter(get_settings().storage_root)
    try:
        await init_db()
        yield
    finally:
        try:
            await provider.aclose()
        finally:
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

    register_exception_handlers(app)

    api_v1 = APIRouter(prefix="/api/v1")
    api_v1.include_router(papers_router, prefix="/papers", tags=["papers"])
    api_v1.include_router(papers_documents_router, prefix="/papers", tags=["documents"])
    api_v1.include_router(documents_router, prefix="/documents", tags=["documents"])
    app.include_router(api_v1)

    # Health endpoints stay outside API versioning by design.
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
