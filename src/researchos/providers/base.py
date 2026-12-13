from abc import ABC, abstractmethod

from researchos.papers.dto import InternalPaperDTO


class PaperProvider(ABC):
    """Abstract interface for paper discovery providers.

    Providers own all knowledge of upstream response formats.  The interface
    returns internal DTOs plus the total result count reported by the
    provider; it never returns SQLAlchemy models or API response schemas.
    """

    @abstractmethod
    async def search(
        self,
        query: str,
        page: int = 1,
        per_page: int = 10,
    ) -> tuple[list[InternalPaperDTO], int]:
        """Search for papers matching *query*.

        Args:
            query: Free-text search query.
            page: 1-based page number.
            per_page: Results per page (1..100).

        Returns:
            A tuple of ``(dtos, total)`` where ``dtos`` are the normalized
            papers for the current page and ``total`` is the provider's
            reported total match count.
        """
        ...  # pragma: no cover - abstract interface
