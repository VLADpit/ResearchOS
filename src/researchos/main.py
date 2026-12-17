from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import APIRouter, FastAPI

from .api.deps import get_session  # noqa: F401  (ensures deps module is imported)
from .api.errors import register_exception_handlers
from .core.config import get_settings
from .core.database import async_session_maker, dispose_db, init_db
from .core.logging import setup_logging
from .documents.extraction import PypdfExtractor
from .documents.openaccess.router import openaccess_router
from .documents.processing.worker import DocumentProcessingWorker
from .documents.router import documents_router, papers_documents_router
from .documents.storage import LocalStorageAdapter
from .documents.structuring import HeuristicSegmenter
from .documents.translation import TranslationWorker
from .documents.translation.providers import resolve_provider
from .documents.translation.router import translation_router
from .documents.visuals.router import visual_router
from .documents.visuals.worker import VisualExtractionWorker
from .health.router import router as health_router
from .papers.router import router as papers_router
from .providers.openalex import OpenAlexProvider
from .workspace.router import router as workspace_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # One application-scoped provider (and its HTTP client) for all requests;
    # cleanup runs even if startup or shutdown raises.
    settings = get_settings()
    provider = OpenAlexProvider()
    app.state.provider = provider
    # Application-scoped storage adapter; constructing it provisions the
    # configured storage root directory (never created at import time).
    app.state.storage = LocalStorageAdapter(settings.storage_root)
    # Optional persistent processing worker: exactly one loop per application
    # instance, started only when explicitly enabled and always stopped
    # before the engine is disposed.
    worker: DocumentProcessingWorker | None = None
    if settings.worker_enabled:
        worker = DocumentProcessingWorker(
            session_factory=async_session_maker,
            storage=app.state.storage,
            extractor=PypdfExtractor(),
            # Automatic structuring stage: every successful extraction is
            # followed by heuristic segmentation within the same attempt.
            structurer=HeuristicSegmenter(),
            poll_interval_seconds=settings.worker_poll_interval_seconds,
            max_concurrency=settings.worker_max_concurrency,
            lease_duration_seconds=settings.worker_lease_duration_seconds,
            max_attempts=settings.worker_max_attempts,
            drain_timeout_seconds=settings.worker_drain_timeout_seconds,
        )
        await worker.start()
        app.state.processing_worker = worker
    # Optional persistent translation worker: exactly one sequential loop
    # per application instance, started only when explicitly enabled and
    # always stopped before the engine is disposed.
    translation_worker: TranslationWorker | None = None
    if settings.translation_worker_enabled:
        translation_worker = TranslationWorker(
            session_factory=async_session_maker,
            provider_factory=resolve_provider,
            poll_interval_seconds=settings.translation_worker_poll_interval_seconds,
            lease_duration_seconds=settings.translation_worker_lease_duration_seconds,
            heartbeat_interval_seconds=settings.translation_worker_heartbeat_interval_seconds,
            max_attempts=settings.translation_worker_max_attempts,
            drain_timeout_seconds=settings.translation_worker_drain_timeout_seconds,
        )
        await translation_worker.start()
        app.state.translation_worker = translation_worker
    # Optional persistent visual extraction worker: exactly one loop per
    # application instance, started only when explicitly enabled and always
    # stopped before the engine is disposed.
    visual_worker: VisualExtractionWorker | None = None
    if settings.visual_worker_enabled:
        visual_worker = VisualExtractionWorker(
            session_factory=async_session_maker,
            storage=app.state.storage,
            poll_interval_seconds=settings.visual_worker_poll_interval_seconds,
            max_concurrency=settings.visual_worker_max_concurrency,
            lease_duration_seconds=settings.visual_worker_lease_duration_seconds,
            heartbeat_interval_seconds=settings.visual_worker_heartbeat_interval_seconds,
            max_attempts=settings.visual_worker_max_attempts,
            drain_timeout_seconds=settings.visual_worker_drain_timeout_seconds,
        )
        await visual_worker.start()
        app.state.visual_worker = visual_worker
    try:
        await init_db()
        yield
    finally:
        try:
            if worker is not None:
                # Stop polling and drain active attempts before resources go.
                await worker.stop()
        finally:
            try:
                if translation_worker is not None:
                    await translation_worker.stop()
            finally:
                try:
                    if visual_worker is not None:
                        await visual_worker.stop()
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
    api_v1.include_router(openaccess_router, prefix="/papers", tags=["open-access"])
    api_v1.include_router(documents_router, prefix="/documents", tags=["documents"])
    api_v1.include_router(translation_router, prefix="/documents", tags=["translation"])
    api_v1.include_router(visual_router, prefix="/documents", tags=["visual-assets"])
    api_v1.include_router(workspace_router, prefix="/papers", tags=["workspace"])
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
