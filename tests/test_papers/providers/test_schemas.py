"""Tests for OpenAlex response validation models."""

from researchos.providers.schemas import OpenAlexWork


def test_openalex_work_minimal() -> None:
    work = OpenAlexWork(
        id="https://openalex.org/W123",
        title="Sample Paper",
    )
    assert work.id == "https://openalex.org/W123"
    assert work.title == "Sample Paper"
    assert work.display_name is None
    assert work.publication_year is None
    assert work.publication_date is None
    assert work.doi is None
    assert work.abstract_inverted_index is None
    assert work.authorships == []
    assert work.primary_location is None


def test_openalex_work_full() -> None:
    work = OpenAlexWork(
        id="https://openalex.org/W456",
        title="Full Paper",
        publication_year=2024,
        publication_date="2024-03-15",
        doi="https://doi.org/10.1000/example",
        abstract_inverted_index={"hello": [0], "world": [1]},
        authorships=[{"author": {"display_name": "Jane Doe", "id": "https://openalex.org/A1"}}],
        primary_location={"source": {"display_name": "Journal X"}},
    )
    assert work.publication_year == 2024
    assert work.publication_date == "2024-03-15"
    assert work.doi == "https://doi.org/10.1000/example"
    assert work.abstract_inverted_index == {"hello": [0], "world": [1]}
    assert len(work.authorships) == 1
    assert work.authorships[0].author["display_name"] == "Jane Doe"
    assert work.primary_location is not None
    assert work.primary_location.source == {"display_name": "Journal X"}


def test_openalex_work_ignores_unknown_fields() -> None:
    work = OpenAlexWork(
        id="https://openalex.org/W789",
        title="Unknown Fields",
        extra_field="should be ignored",
        another_extra=123,
    )
    assert work.id == "https://openalex.org/W789"
    assert work.title == "Unknown Fields"
