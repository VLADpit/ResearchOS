from dataclasses import dataclass, field
from datetime import date
from typing import Any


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
