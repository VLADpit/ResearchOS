"""Tests for the internal paper DTO."""

from datetime import date

from researchos.papers.dto import InternalPaperDTO


def test_dto_minimal() -> None:
    dto = InternalPaperDTO(source="openalex", external_id="W123", title="Hello World")
    assert dto.source == "openalex"
    assert dto.external_id == "W123"
    assert dto.title == "Hello World"
    assert dto.doi is None
    assert dto.publication_year is None
    assert dto.publication_date is None
    assert dto.abstract is None
    assert dto.authors == []
    assert dto.raw_metadata == {}


def test_dto_full() -> None:
    dto = InternalPaperDTO(
        source="openalex",
        external_id="W456",
        title="AI Research",
        doi="10.1000/example",
        publication_year=2024,
        publication_date=date(2024, 3, 15),
        abstract="An abstract about AI.",
        authors=[{"name": "Jane Doe", "external_id": "A1"}],
        raw_metadata={"key": "value"},
    )
    assert dto.doi == "10.1000/example"
    assert dto.publication_year == 2024
    assert dto.publication_date == date(2024, 3, 15)
    assert dto.abstract == "An abstract about AI."
    assert dto.authors == [{"name": "Jane Doe", "external_id": "A1"}]
    assert dto.raw_metadata == {"key": "value"}


def test_dto_equality() -> None:
    a = InternalPaperDTO(source="openalex", external_id="W1", title="T")
    b = InternalPaperDTO(source="openalex", external_id="W1", title="T")
    c = InternalPaperDTO(source="openalex", external_id="W2", title="T")
    assert a == b
    assert a != c
    assert a != "not a dto"
