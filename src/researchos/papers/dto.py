from datetime import date
from typing import Any


class InternalPaperDTO:
    """Provider-independent normalized paper representation.

    This is the contract between a :class:`~researchos.providers.base.PaperProvider`
    implementation and the :class:`~researchos.papers.service.PaperService`.
    Provider-specific response shapes are converted to this DTO inside the
    provider layer; API schemas never reference it directly.
    """

    def __init__(
        self,
        *,
        source: str,
        external_id: str,
        title: str,
        doi: str | None = None,
        publication_year: int | None = None,
        publication_date: date | None = None,
        abstract: str | None = None,
        authors: list[dict[str, Any]] | None = None,
        raw_metadata: dict[str, Any] | None = None,
    ) -> None:
        self.source = source
        self.external_id = external_id
        self.title = title
        self.doi = doi
        self.publication_year = publication_year
        self.publication_date = publication_date
        self.abstract = abstract
        self.authors = authors if authors is not None else []
        self.raw_metadata = raw_metadata if raw_metadata is not None else {}

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, InternalPaperDTO):
            return NotImplemented
        return (
            self.source == other.source
            and self.external_id == other.external_id
            and self.title == other.title
            and self.doi == other.doi
            and self.publication_year == other.publication_year
            and self.publication_date == other.publication_date
            and self.abstract == other.abstract
            and self.authors == other.authors
        )

    def __repr__(self) -> str:
        return (
            f"InternalPaperDTO(source={self.source!r}, "
            f"external_id={self.external_id!r}, title={self.title!r})"
        )
