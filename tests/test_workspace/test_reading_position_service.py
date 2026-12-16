"""Unit tests of ``ReadingPositionService`` with doubled session/repositories.

No database access: the service is exercised with in-memory doubles, mirroring
``tests/test_workspace/test_service.py`` (Task 07.3-T1).
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import pytest

from researchos.documents.models import Document, ExtractionResult, StructuredExtraction
from researchos.papers.models import Paper
from researchos.workspace.dto import ReadingPositionDTO
from researchos.workspace.exceptions import (
    DocumentNotFoundError,
    InvalidReadingPositionError,
    PaperNotFoundError,
    StructuredExtractionNotFoundError,
)
from researchos.workspace.models import ReadingPosition
from researchos.workspace.service import ReadingPositionService

_EPOCH = datetime(2026, 1, 1, tzinfo=UTC)

_SECTIONS_PAYLOAD: dict[str, Any] = {
    "schema_version": 1,
    "sections": [
        {"section_id": "sec-1", "paragraphs": [{"index": 0}, {"index": 1}]},
        {"section_id": "sec-2", "paragraphs": [{"index": 0}]},
    ],
}


def _make_paper(paper_id: int = 1) -> Paper:
    return Paper(
        id=paper_id,
        source="openalex",
        external_id=f"W{paper_id}",
        title="Example paper",
        doi=None,
        publication_year=None,
        publication_date=None,
        abstract=None,
        authors=[],
        raw_metadata={},
        created_at=_EPOCH,
        updated_at=_EPOCH,
    )


def _make_document(document_id: int = 11, paper_id: int = 1) -> Document:
    return Document(
        id=document_id,
        paper_id=paper_id,
        original_filename="paper.pdf",
        mime_type="application/pdf",
        file_size_bytes=1024,
        sha256_checksum="ab" * 32,
        storage_key="sha256/ab/abcd.pdf",
        status="completed",
        attempts=1,
        created_at=_EPOCH,
        updated_at=_EPOCH,
    )


def _make_extraction(extraction_id: int = 31, document_id: int = 11) -> ExtractionResult:
    return ExtractionResult(
        id=extraction_id,
        document_id=document_id,
        parser_name="pypdf",
        parser_version="1.0.0",
        run_at=_EPOCH,
        page_count=2,
        extracted_metadata={},
        pages=[],
        warnings=[],
    )


def _make_artifact(
    artifact_id: int = 21,
    source_extraction_id: int = 31,
    structured_data: dict[str, Any] | None = None,
) -> StructuredExtraction:
    return StructuredExtraction(
        id=artifact_id,
        source_extraction_id=source_extraction_id,
        structurer_name="heuristic-segmenter",
        structurer_version="0.1.0",
        input_sha256="cd" * 32,
        created_at=_EPOCH,
        structured_data=structured_data if structured_data is not None else _SECTIONS_PAYLOAD,
        warnings=[],
    )


def _make_position(
    paper_id: int = 1,
    document_id: int = 11,
    artifact_id: int = 21,
    section_id: str = "sec-1",
    paragraph_index: int = 0,
) -> ReadingPosition:
    return ReadingPosition(
        paper_id=paper_id,
        document_id=document_id,
        structured_extraction_id=artifact_id,
        section_id=section_id,
        paragraph_index=paragraph_index,
        updated_at=_EPOCH,
    )


class FakeSession:
    """Minimal session double supporting the service's ``session.begin()``."""

    @asynccontextmanager
    async def begin(self) -> AsyncIterator["FakeSession"]:
        yield self


class FakePaperRepository:
    def __init__(self, paper: Paper | None = None) -> None:
        self._paper = paper

    async def get_by_id(self, paper_id: int) -> Paper | None:
        return self._paper


class FakeDocumentRepository:
    def __init__(self, document: Document | None = None) -> None:
        self._document = document

    async def get_by_id(self, document_id: int) -> Document | None:
        return self._document


class FakeExtractionRepository:
    def __init__(self, extraction: ExtractionResult | None = None) -> None:
        self._extraction = extraction

    async def get_by_id_and_document_id(
        self, document_id: int, extraction_id: int
    ) -> ExtractionResult | None:
        return self._extraction


class FakeStructuredRepository:
    def __init__(self, artifact: StructuredExtraction | None = None) -> None:
        self._artifact = artifact

    async def get_by_id(self, structured_extraction_id: int) -> StructuredExtraction | None:
        return self._artifact


class FakeReadingPositionRepository:
    def __init__(self, position: ReadingPosition | None = None) -> None:
        self._position = position
        self.save_calls: list[dict[str, Any]] = []
        self.delete_calls: list[int] = []

    async def get_position(self, paper_id: int) -> ReadingPosition | None:
        return self._position

    async def save_position(self, **kwargs: Any) -> ReadingPosition:
        self.save_calls.append(dict(kwargs))
        self._position = ReadingPosition(
            paper_id=kwargs["paper_id"],
            document_id=kwargs["document_id"],
            structured_extraction_id=kwargs["structured_extraction_id"],
            section_id=kwargs["section_id"],
            paragraph_index=kwargs["paragraph_index"],
            updated_at=datetime(2026, 6, 1, tzinfo=UTC),
        )
        return self._position

    async def delete_position(self, paper_id: int) -> bool:
        self.delete_calls.append(paper_id)
        if self._position is None:
            return False
        self._position = None
        return True


def _build_service(
    *,
    paper: Paper | None = None,
    document: Document | None = None,
    extraction: ExtractionResult | None = None,
    artifact: StructuredExtraction | None = None,
    position: ReadingPosition | None = None,
) -> ReadingPositionService:
    service = ReadingPositionService(FakeSession())
    service._papers = FakePaperRepository(paper)
    service._documents = FakeDocumentRepository(document)
    service._extractions = FakeExtractionRepository(extraction)
    service._structured = FakeStructuredRepository(artifact)
    service._repository = FakeReadingPositionRepository(position)
    return service


def _valid_chain() -> dict[str, Any]:
    """A fully consistent paper/document/artifact chain for save tests."""
    return {
        "paper": _make_paper(),
        "document": _make_document(),
        "extraction": _make_extraction(),
        "artifact": _make_artifact(),
    }


_VALID_SAVE = {
    "document_id": 11,
    "structured_extraction_id": 21,
    "section_id": "sec-1",
    "paragraph_index": 1,
}


class TestGetReadingPosition:
    async def test_returns_none_without_a_saved_position(self) -> None:
        service = _build_service(paper=_make_paper())

        result = await service.get_position(1)

        assert result is None

    async def test_returns_dto_for_a_saved_position(self) -> None:
        service = _build_service(paper=_make_paper(), position=_make_position(paragraph_index=1))

        dto = await service.get_position(1)

        assert dto == ReadingPositionDTO(
            paper_id=1,
            document_id=11,
            structured_extraction_id=21,
            section_id="sec-1",
            paragraph_index=1,
            updated_at=_EPOCH,
        )

    async def test_raises_when_paper_does_not_exist(self) -> None:
        service = _build_service()

        with pytest.raises(PaperNotFoundError):
            await service.get_position(999999)


class TestSaveReadingPosition:
    async def test_saves_a_valid_position(self) -> None:
        service = _build_service(**_valid_chain())

        dto = await service.save_position(1, **_VALID_SAVE)

        assert dto.paper_id == 1
        assert dto.document_id == 11
        assert dto.structured_extraction_id == 21
        assert dto.section_id == "sec-1"
        assert dto.paragraph_index == 1
        assert service._repository.save_calls == [
            {
                "paper_id": 1,
                "document_id": 11,
                "structured_extraction_id": 21,
                "section_id": "sec-1",
                "paragraph_index": 1,
            }
        ]

    async def test_repeated_save_with_same_values_is_safe(self) -> None:
        service = _build_service(**_valid_chain())

        first = await service.save_position(1, **_VALID_SAVE)
        second = await service.save_position(1, **_VALID_SAVE)

        assert first == second
        assert len(service._repository.save_calls) == 2

    async def test_raises_when_paper_does_not_exist(self) -> None:
        service = _build_service(document=_make_document(), artifact=_make_artifact())

        with pytest.raises(PaperNotFoundError):
            await service.save_position(999999, **_VALID_SAVE)

    async def test_raises_when_document_does_not_exist(self) -> None:
        service = _build_service(paper=_make_paper(), artifact=_make_artifact())

        with pytest.raises(DocumentNotFoundError):
            await service.save_position(1, **_VALID_SAVE)

    async def test_raises_for_document_of_another_paper(self) -> None:
        service = _build_service(
            paper=_make_paper(paper_id=1),
            document=_make_document(document_id=11, paper_id=2),
            artifact=_make_artifact(),
        )

        with pytest.raises(InvalidReadingPositionError):
            await service.save_position(1, **_VALID_SAVE)
        assert service._repository.save_calls == []

    async def test_raises_when_artifact_does_not_exist(self) -> None:
        service = _build_service(paper=_make_paper(), document=_make_document())

        with pytest.raises(StructuredExtractionNotFoundError):
            await service.save_position(1, **_VALID_SAVE)

    async def test_raises_for_artifact_of_another_document(self) -> None:
        # The artifact exists but its source extraction is not owned by the
        # requested document: the scoped lookup returns None.
        service = _build_service(
            paper=_make_paper(),
            document=_make_document(),
            extraction=None,
            artifact=_make_artifact(),
        )

        with pytest.raises(StructuredExtractionNotFoundError):
            await service.save_position(1, **_VALID_SAVE)

    async def test_raises_for_unknown_section(self) -> None:
        service = _build_service(**_valid_chain())

        with pytest.raises(InvalidReadingPositionError):
            await service.save_position(1, **{**_VALID_SAVE, "section_id": "sec-missing"})
        assert service._repository.save_calls == []

    async def test_raises_for_out_of_range_paragraph_index(self) -> None:
        service = _build_service(**_valid_chain())

        with pytest.raises(InvalidReadingPositionError):
            await service.save_position(1, **{**_VALID_SAVE, "paragraph_index": 42})
        assert service._repository.save_calls == []

    async def test_raises_for_negative_paragraph_index(self) -> None:
        service = _build_service(**_valid_chain())

        with pytest.raises(InvalidReadingPositionError):
            await service.save_position(1, **{**_VALID_SAVE, "paragraph_index": -1})
        assert service._repository.save_calls == []

    async def test_raises_for_malformed_artifact_payload(self) -> None:
        service = _build_service(
            **{**_valid_chain(), "artifact": _make_artifact(structured_data={})}
        )

        with pytest.raises(InvalidReadingPositionError):
            await service.save_position(1, **_VALID_SAVE)


class TestDeleteReadingPosition:
    async def test_deletes_an_existing_position(self) -> None:
        service = _build_service(paper=_make_paper(), position=_make_position())

        await service.delete_position(1)

        assert service._repository.delete_calls == [1]
        assert await service._repository.get_position(1) is None

    async def test_deleting_a_missing_position_is_a_noop(self) -> None:
        service = _build_service(paper=_make_paper())

        await service.delete_position(1)

        assert service._repository.delete_calls == [1]

    async def test_raises_when_paper_does_not_exist(self) -> None:
        service = _build_service()

        with pytest.raises(PaperNotFoundError):
            await service.delete_position(999999)
        assert service._repository.delete_calls == []
