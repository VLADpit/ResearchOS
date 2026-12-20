import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .api.deps import get_session  # noqa: F401  (ensures deps module is imported)
from .api.errors import register_exception_handlers
from .core.auth import TOKEN_HEADER, ApiTokenAuthMiddleware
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
from .documents.translation.crypto import ensure_master_key_provisioned
from .documents.translation.providers import (
    resolve_provider,
    shutdown_local_translation_server,
)
from .documents.translation.router import translation_router
from .documents.translation.settings_router import translation_settings_router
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
    # First-run master-key provisioning (Windows desktop): creates the
    # DPAPI-protected settings key once so the first provider API key can be
    # saved without any manual step. Create-only and env-var-precedent;
    # non-Windows keeps the environment-only path (no-op there).
    ensure_master_key_provisioned()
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
    # Desktop supervisor graceful-shutdown watcher: when a shutdown signal
    # file is configured, poll for its appearance and ask the running uvicorn
    # server (attached to app.state.uvicorn_server by ``main()``) to exit.
    # This runs the normal lifespan shutdown path (workers drain, engine is
    # disposed) instead of killing the process. Inert unless configured.
    shutdown_watcher: asyncio.Task[None] | None = None
    if settings.shutdown_file is not None:
        shutdown_path = settings.shutdown_file

        async def watch_shutdown_file() -> None:
            while True:
                await asyncio.sleep(0.5)
                if shutdown_path.exists():
                    server = getattr(app.state, "uvicorn_server", None)
                    if server is not None:
                        server.should_exit = True
                        return

        shutdown_watcher = asyncio.create_task(watch_shutdown_file())
    try:
        await init_db()
        yield
    finally:
        if shutdown_watcher is not None:
            shutdown_watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await shutdown_watcher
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
                        try:
                            # Stop the local model server this process spawned
                            # (no-op when it was never started).
                            await shutdown_local_translation_server()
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

    # Desktop supervisor security gates (Task 07.5-E1), both default-off:
    # the token middleware protects /api/ with a per-run bearer token, and
    # an explicit extra CORS origin lets the packaged Tauri WebView reach the
    # loopback backend. Middleware order: CORS is added last so it is the
    # outermost layer and can answer preflight requests before auth.
    if settings.api_token is not None:
        app.add_middleware(ApiTokenAuthMiddleware, token=settings.api_token)
    if settings.cors_origin is not None:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=[settings.cors_origin],
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Content-Type", TOKEN_HEADER],
        )

    api_v1 = APIRouter(prefix="/api/v1")
    # The workspace router is included before the papers router so its
    # static `/papers/library-states` route is matched before the papers
    # `/{paper_id}` route (FastAPI resolves routes in registration order).
    api_v1.include_router(workspace_router, prefix="/papers", tags=["workspace"])
    api_v1.include_router(papers_router, prefix="/papers", tags=["papers"])
    api_v1.include_router(papers_documents_router, prefix="/papers", tags=["documents"])
    api_v1.include_router(openaccess_router, prefix="/papers", tags=["open-access"])
    api_v1.include_router(documents_router, prefix="/documents", tags=["documents"])
    api_v1.include_router(translation_router, prefix="/documents", tags=["translation"])
    api_v1.include_router(
        translation_settings_router, prefix="/documents", tags=["translation-settings"]
    )
    api_v1.include_router(visual_router, prefix="/documents", tags=["visual-assets"])
    app.include_router(api_v1)

    # Health endpoints stay outside API versioning by design.
    app.include_router(health_router, prefix="/health", tags=["health"])

    return app


def main() -> None:
    """Entry point for the `researchos` console script."""
    settings = get_settings()
    if settings.debug:
        # Development mode keeps the historical reload behaviour.
        uvicorn.run(
            "researchos.main:create_app",
            factory=True,
            host=settings.ros_host,
            port=settings.ros_port,
            reload=True,
        )
        return
    # Non-debug mode runs the server in-process so the desktop supervisor can
    # attach the server handle to app state and trigger graceful shutdown via
    # the ROS_SHUTDOWN_FILE signal (Task 07.5-E1).
    app = create_app()
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=settings.ros_host,
            port=settings.ros_port,
        )
    )
    app.state.uvicorn_server = server
    server.run()


if __name__ == "__main__":
    main()
