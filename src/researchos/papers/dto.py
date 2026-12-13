from dataclasses import dataclass, field
from datetime import date
from typing import Any

from researchos.papers.models import Paper


@dataclass(slots=True, eq=True)
class InternalPaperDTO:
    """Provider-independent normalized paper representation.

    This is the contract between a :class:`~researchos.providers.base.PaperProvider`
    implementation and the :class:`~researchos.papers.service.PaperService`.
    Provider-specific response shapes are converted to this DTO inside the
    provider layer; API schemas never reference it directly.
    """

    source: str
    external_id: str
    title: str
    doi: str | None = None
    publication_year: int | None = None
    publication_date: date | None = None
    abstract: str | None = None
    authors: list[dict[str, Any]] = field(default_factory=list)
    raw_metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class PaperSearchResult:
    """Internal application result returned by :class:`PaperService`.

    This is not a public API schema; API schemas must be defined separately
    and must never expose provider-specific models. It may reference SQLAlchemy
    ``Paper`` ORM objects because it stays inside the papers module boundary.

    Attributes:
        papers: Persisted ORM records (search) or locally stored records (list).
        total: For searches, the total match count reported by the external
            provider. For local library listings, the total number of records
            in the local database. These meanings are intentionally different.
        page: The 1-based page number of the operation.
        per_page: The page size requested for the operation.
    """

    papers: list[Paper]
    total: int
    page: int
    per_page: int
