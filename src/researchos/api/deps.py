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

from researchos.papers.service import PaperService
from researchos.providers.base import PaperProvider

from ..core.database import get_session

__all__ = ["get_paper_service", "get_provider", "get_session"]


def get_provider(request: Request) -> PaperProvider:
    """Return the application-scoped provider stored during lifespan."""
    provider = getattr(request.app.state, "provider", None)
    if not isinstance(provider, PaperProvider):
        raise RuntimeError(
            "Paper provider is not initialized; the application lifespan did not run"
        )
    return provider


async def get_paper_service(
    request: Request,
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> AsyncIterator[PaperService]:
    """Build a :class:`PaperService` bound to the request session."""
    provider = get_provider(request)
    yield PaperService(session, provider)
