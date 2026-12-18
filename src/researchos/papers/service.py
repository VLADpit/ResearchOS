"""Application service layer for paper discovery and local library access.

The service coordinates the provider and the repository and owns write
transaction boundaries. It is independent of FastAPI: provider errors stay
typed provider exceptions and invalid inputs raise :class:`ServiceValidationError`,
never HTTP exceptions.
"""

from sqlalchemy.ext.asyncio import AsyncSession

from researchos.papers.dto import PaperListSort, PaperSearchResult
from researchos.papers.models import Paper
from researchos.papers.repository import PaperRepository
from researchos.providers.base import PaperProvider
from researchos.workspace.models import ReadStatus

_MAX_PER_PAGE = 100
_VALID_READ_STATUSES = frozenset(member.value for member in ReadStatus)


class ServiceValidationError(ValueError):
    """Raised when service-level input validation fails.

    Deliberately not a FastAPI exception: mapping to HTTP status codes is
    the API layer's responsibility.
    """


def _validate_pagination(page: int, per_page: int) -> None:
    """Validate 1-based pagination boundaries shared by service operations."""
    if page < 1:
        raise ServiceValidationError(f"page must be >= 1, got {page}")
    if per_page < 1:
        raise ServiceValidationError(f"per_page must be >= 1, got {per_page}")
    if per_page > _MAX_PER_PAGE:
        raise ServiceValidationError(f"per_page must not exceed {_MAX_PER_PAGE}, got {per_page}")


class PaperService:
    """Coordinates :class:`PaperProvider` and :class:`PaperRepository`.

    The service receives an :class:`AsyncSession` (typically per request via
    FastAPI dependency injection) and a provider instance. Write operations
    own their transaction boundaries explicitly; the repository remains
    transaction-agnostic.

    Note: ``search_papers`` starts an explicit transaction with
    ``session.begin()`` after the provider call. This requires the session to
    be free of an already-open transaction (SQLAlchemy autobegin), which holds
    for the per-request session lifecycle used by this project.
    """

    def __init__(self, session: AsyncSession, provider: PaperProvider) -> None:
        self._session = session
        self._provider = provider
        self._repository = PaperRepository(session)

    async def search_papers(
        self,
        query: str,
        page: int = 1,
        per_page: int = 20,
    ) -> PaperSearchResult:
        """Search papers via the provider and persist the results.

        Sequence: validate inputs, call the provider (external HTTP runs
        outside any database transaction), then open an explicit write
        transaction, persist via the repository and commit. Provider errors
        propagate unchanged and leave no transaction open; persistence errors
        propagate after rollback.

        Returns:
            A result whose ``total`` is the provider-reported match count
            (not the local database count) and whose ``papers`` are the
            persisted ORM records in provider result order.
        """
        if not query or not query.strip():
            raise ServiceValidationError("query must not be empty or whitespace-only")
        _validate_pagination(page, per_page)

        # External HTTP happens before any database work so no transaction is
        # open while waiting for the provider, including retry sleeps.
        provider_papers, total = await self._provider.search(
            query=query,
            page=page,
            per_page=per_page,
        )

        async with self._session.begin():
            saved_papers = await self._repository.save_many(provider_papers)

        return PaperSearchResult(
            papers=saved_papers,
            total=total,
            page=page,
            per_page=per_page,
        )

    async def list_papers(
        self,
        page: int = 1,
        per_page: int = 20,
        *,
        search: str | None = None,
        is_favorite: bool | None = None,
        read_status: str | None = None,
        sort: PaperListSort = PaperListSort.NEWEST,
    ) -> PaperSearchResult:
        """List locally stored papers with pagination and server-side filters.

        Delegates to the repository, which applies the filters and the count
        in PostgreSQL before LIMIT/OFFSET. The returned ``total`` is the size
        of the **filtered** result set, not the whole table. Papers without a
        library-state row are treated as ``favorite=false``/``unread``.

        A whitespace-only ``search`` is normalized to no filter. Read-only;
        no transaction is committed.
        """
        _validate_pagination(page, per_page)
        if read_status is not None and read_status not in _VALID_READ_STATUSES:
            raise ServiceValidationError(
                f"read_status must be one of {sorted(_VALID_READ_STATUSES)}, got {read_status!r}"
            )
        normalized_search = search.strip() if search is not None else None
        papers, total = await self._repository.list_papers(
            page=page,
            per_page=per_page,
            search=normalized_search or None,
            is_favorite=is_favorite,
            read_status=read_status,
            sort=sort,
        )
        return PaperSearchResult(papers=papers, total=total, page=page, per_page=per_page)

    async def get_paper(self, paper_id: int) -> Paper | None:
        """Return the locally stored paper with the given ID, or ``None``.

        Pure local lookup: no provider call, no HTTP-style exceptions.
        """
        return await self._repository.get_by_id(paper_id)
