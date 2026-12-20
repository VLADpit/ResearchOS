"""FastAPI dependency providers.

Dependency graph for paper requests:

    HTTP request -> get_session() -> PaperService(session, provider)
                 -> PaperRepository(session)

``get_session()`` yields exactly one session per request; no additional
session or transaction is created here, so the session handed to
``PaperService.search_papers()`` is free of an active transaction.
The provider is application-scoped (created in the lifespan, closed on
shutdown) and is never rebuilt per request.
"""

from collections.abc import AsyncIterator

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.documents.openaccess import OpenAccessService
from researchos.documents.service import DocumentService
from researchos.documents.storage.base import StorageAdapter
from researchos.documents.structuring import HeuristicSegmenter, StructuringService
from researchos.documents.translation.active_provider import (
    assert_active_provider,
    resolve_active_provider,
)
from researchos.documents.translation.service import TranslationService
from researchos.documents.translation.settings_service import ProviderSettingsService
from researchos.documents.visuals.query_service import VisualQueryService
from researchos.documents.visuals.region_service import RegionExtractionService
from researchos.documents.visuals.service import VisualExtractionService
from researchos.papers.service import PaperService
from researchos.providers.base import PaperProvider
from researchos.workspace.service import (
    PaperLibraryStateService,
    ReadingPositionService,
)

from ..core.database import get_session

__all__ = [
    "get_document_service",
    "get_openaccess_service",
    "get_paper_service",
    "get_provider",
    "get_provider_settings_service",
    "get_reading_position_service",
    "get_region_extraction_service",
    "get_session",
    "get_storage",
    "get_structuring_service",
    "get_translation_enqueue_service",
    "get_translation_service",
    "get_visual_extraction_service",
    "get_visual_query_service",
    "get_workspace_service",
]


def get_provider(request: Request) -> PaperProvider:
    """Return the application-scoped provider stored during lifespan."""
    provider = getattr(request.app.state, "provider", None)
    if not isinstance(provider, PaperProvider):
        raise RuntimeError(
            "Paper provider is not initialized; the application lifespan did not run"
        )
    return provider


def get_storage(request: Request) -> StorageAdapter:
    """Return the application-scoped storage adapter stored during lifespan.

    The adapter is stateless beyond its root directory, so one instance is
    shared safely across requests; creating it per request would needlessly
    re-resolve and re-provision the storage root.
    """
    storage = getattr(request.app.state, "storage", None)
    if not isinstance(storage, StorageAdapter):
        raise RuntimeError(
            "Storage adapter is not initialized; the application lifespan did not run"
        )
    return storage


async def get_paper_service(
    request: Request,
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> AsyncIterator[PaperService]:
    """Build a :class:`PaperService` bound to the request session."""
    provider = get_provider(request)
    yield PaperService(session, provider)


async def get_document_service(
    request: Request,
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> AsyncIterator[DocumentService]:
    """Build a :class:`DocumentService` bound to the request session."""
    storage = get_storage(request)
    yield DocumentService(session, storage)


async def get_openaccess_service(
    request: Request,
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> AsyncIterator[OpenAccessService]:
    """Build an :class:`OpenAccessService` bound to the request session.

    The service creates its own short-lived HTTP client per fetch (the
    downloader owns no long-lived resources), so no application-scoped
    lifecycle is needed here.
    """
    storage = get_storage(request)
    yield OpenAccessService(session, storage)


async def get_structuring_service(
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> AsyncIterator[StructuringService]:
    """Build a :class:`StructuringService` bound to the request session.

    The heuristic segmenter is stateless and deterministic, so one instance
    per request is cheap and needs no application-scoped lifecycle (unlike
    the provider and storage adapter, which own external resources).
    """
    yield StructuringService(session, HeuristicSegmenter())


def get_translation_service(
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> TranslationService:
    """Build a read-only :class:`TranslationService` bound to the request session.

    Used by the translation retrieval routes (run listing/status, segment
    retrieval): those operations never call a provider, so the service is
    built without one and works even when no translation provider is
    configured.
    """
    return TranslationService(session)


def get_provider_settings_service(
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ProviderSettingsService:
    """Build a :class:`ProviderSettingsService` bound to the request session.

    Serves the translation provider settings CRUD and test-connection routes
    (Task T4.2-A). The secret cipher, the SSRF resolver and the probe HTTP
    client are resolved inside the service (lazily for the cipher), so the
    dependency stays a plain session-bound construction.
    """
    return ProviderSettingsService(session)


async def get_translation_enqueue_service(
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> AsyncIterator[TranslationService]:
    """Build a :class:`TranslationService` with the persisted active provider.

    The provider is built from the DB-stored active provider settings
    (Task T4.2-B): the active choice lives in
    ``translation_provider_settings.is_active`` and is no longer derived from
    ``LOCAL_TRANSLATION_ENABLED``. Enqueue only snapshots the provider
    generation identity (§8.2.1) and never performs a provider HTTP call
    inside the request — the worker owns all provider traffic (including
    spawning the local llama-server on the first segment). A missing or
    invalid active configuration raises ``ProviderConfigurationError``
    **before** any run row is created (mapped to HTTP 503 by the centralized
    exception handlers), so a failed enqueue never leaves a hung pending run.

    The ``enqueue_guard`` closes the residual enqueue/delete race: the run is
    created inside a transaction that first locks and re-verifies the active
    settings row (``SELECT ... FOR UPDATE``), so a concurrent
    activate/delete of provider settings is serialized against the run
    creation and a pending run can never reference a deleted configuration.
    """
    provider = await resolve_active_provider(session)
    try:
        yield TranslationService(session, provider, enqueue_guard=assert_active_provider)
    finally:
        await provider.aclose()


async def get_workspace_service(
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> AsyncIterator[PaperLibraryStateService]:
    """Build a :class:`PaperLibraryStateService` bound to the request session."""
    yield PaperLibraryStateService(session)


async def get_reading_position_service(
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> AsyncIterator[ReadingPositionService]:
    """Build a :class:`ReadingPositionService` bound to the request session."""
    yield ReadingPositionService(session)


def get_visual_extraction_service(
    request: Request,
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> VisualExtractionService:
    """Build the V2 embedded-raster service bound to the request session.

    Used only for run enqueue: the service validates the scope and inserts/
    reuses a ``pending`` run inside its own short transaction. Extraction
    itself is executed by the persistent worker, never inside this request.
    """
    return VisualExtractionService(session, get_storage(request))


def get_region_extraction_service(
    request: Request,
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> RegionExtractionService:
    """Build the V3 region service bound to the request session (enqueue only).

    Same enqueue-only contract as :func:`get_visual_extraction_service`, for
    the separate ``pdfplumber-regions`` run kind.
    """
    return RegionExtractionService(session, get_storage(request))


def get_visual_query_service(
    request: Request,
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> VisualQueryService:
    """Build the read-only visual query service bound to the request session.

    Serves the run/asset retrieval and content routes; it performs no
    extraction and never mutates state.
    """
    return VisualQueryService(session, get_storage(request))
