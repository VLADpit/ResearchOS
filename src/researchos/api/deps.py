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

from researchos.documents.service import DocumentService
from researchos.documents.storage.base import StorageAdapter
from researchos.documents.structuring import HeuristicSegmenter, StructuringService
from researchos.papers.service import PaperService
from researchos.providers.base import PaperProvider

from ..core.database import get_session

__all__ = [
    "get_document_service",
    "get_paper_service",
    "get_provider",
    "get_session",
    "get_storage",
    "get_structuring_service",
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


async def get_structuring_service(
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> AsyncIterator[StructuringService]:
    """Build a :class:`StructuringService` bound to the request session.

    The heuristic segmenter is stateless and deterministic, so one instance
    per request is cheap and needs no application-scoped lifecycle (unlike
    the provider and storage adapter, which own external resources).
    """
    yield StructuringService(session, HeuristicSegmenter())
