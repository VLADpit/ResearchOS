"""OpenAlex-specific response validation models.

These models describe the *provider* response shape only.  They are never
leaked into API schemas or the database layer; the provider layer converts
validated OpenAlex records into :class:`~researchos.papers.dto.InternalPaperDTO`.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class OpenAlexAuthor(BaseModel):
    """A single author from an OpenAlex authorship record."""

    model_config = ConfigDict(extra="ignore")

    author: dict[str, Any]


class OpenAlexAuthorship(BaseModel):
    """An OpenAlex authorship entry."""

    model_config = ConfigDict(extra="ignore")

    author: dict[str, Any]


class OpenAlexLocation(BaseModel):
    """An OpenAlex source/location record."""

    model_config = ConfigDict(extra="ignore")

    source: dict[str, Any] | None = None


class OpenAlexWork(BaseModel):
    """A single OpenAlex work record.

    Only fields needed for normalization are declared; unknown fields are
    ignored to tolerate provider schema evolution.
    """

    model_config = ConfigDict(extra="ignore")

    id: str
    display_name: str | None = None
    title: str
    publication_year: int | None = None
    publication_date: str | None = None
    doi: str | None = None
    abstract_inverted_index: dict[str, list[int]] | None = None
    authorships: list[OpenAlexAuthorship] = Field(default_factory=list)
    primary_location: OpenAlexLocation | None = None
