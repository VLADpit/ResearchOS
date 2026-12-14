"""PostgreSQL integration tests for the Sprint 2 database foundation.

Exercises the ``Document`` and ``ExtractionResult`` ORM models and the
``0002_create_documents_tables`` migration constraints against the dedicated
test database provided by the shared ``pg_session`` fixture in
``tests/conftest.py``. No PDF files, storage adapters or extraction engines
are involved; all rows are inserted through the ORM.
"""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.documents.models import (
    Document,
    DocumentStatus,
    ExtractionResult,
    StructuredExtraction,
)
from researchos.papers.models import Paper


async def _create_paper(session: AsyncSession, external_id: str = "W1") -> Paper:
    """Insert and commit a minimal paper row to serve as an FK target."""
    paper = Paper(source="openalex", external_id=external_id, title=f"Paper {external_id}")
    session.add(paper)
    await session.commit()
    return paper


def _document_fields(paper: Paper, **overrides: object) -> dict[str, object]:
    """Return valid document field values with optional overrides."""
    checksum = "a" * 64
    fields: dict[str, object] = {
        "paper_id": paper.id,
        "original_filename": "paper.pdf",
        "mime_type": "application/pdf",
        "file_size_bytes": 12345,
        "sha256_checksum": checksum,
        "storage_key": f"aa/{checksum}.pdf",
    }
    fields.update(overrides)
    return fields


async def _create_extraction(pg_session: AsyncSession, document: Document) -> ExtractionResult:
    """Insert and commit an extraction result to serve as an FK target."""
    result = ExtractionResult(**_extraction_fields(document))
    pg_session.add(result)
    await pg_session.commit()
    return result


def _structured_fields(extraction: ExtractionResult, **overrides: object) -> dict[str, object]:
    """Return valid structured-extraction field values with optional overrides."""
    fields: dict[str, object] = {
        "source_extraction_id": extraction.id,
        "structurer_name": "heuristic-segmenter",
        "structurer_version": "0.1.0",
        "input_sha256": "d" * 64,
        "structured_data": {"page_count": 2, "sections": []},
        "warnings": [],
    }
    fields.update(overrides)
    return fields


def _extraction_fields(document: Document, **overrides: object) -> dict[str, object]:
    """Return valid extraction-result field values with optional overrides."""
    fields: dict[str, object] = {
        "document_id": document.id,
        "parser_name": "pypdf",
        "parser_version": "0.0.1",
        "page_count": 2,
        "extracted_metadata": {"title": "Example"},
        "pages": [{"page_number": 1, "text": "Hello"}, {"page_number": 2, "text": "World"}],
        "warnings": ["page 2: low text density"],
    }
    fields.update(overrides)
    return fields


class TestDocumentModel:
    async def test_insert_and_retrieve(self, pg_session: AsyncSession) -> None:
        paper = await _create_paper(pg_session)
        doc = Document(**_document_fields(paper))
        pg_session.add(doc)
        await pg_session.commit()

        fetched = await pg_session.get(Document, doc.id)
        assert fetched is not None
        assert fetched.paper_id == paper.id
        assert fetched.original_filename == "paper.pdf"
        assert fetched.mime_type == "application/pdf"
        assert fetched.file_size_bytes == 12345
        assert fetched.sha256_checksum == "a" * 64
        assert fetched.storage_key == f"aa/{'a' * 64}.pdf"
        assert fetched.error_code is None
        assert fetched.error_message is None

    async def test_default_status_is_uploaded(self, pg_session: AsyncSession) -> None:
        paper = await _create_paper(pg_session)
        doc = Document(**_document_fields(paper))
        pg_session.add(doc)
        await pg_session.commit()

        await pg_session.refresh(doc)
        assert doc.status == DocumentStatus.UPLOADED

    async def test_default_attempts_is_zero(self, pg_session: AsyncSession) -> None:
        paper = await _create_paper(pg_session)
        doc = Document(**_document_fields(paper))
        pg_session.add(doc)
        await pg_session.commit()

        await pg_session.refresh(doc)
        assert doc.attempts == 0

    async def test_unique_paper_sha256_constraint(self, pg_session: AsyncSession) -> None:
        paper = await _create_paper(pg_session)
        pg_session.add(Document(**_document_fields(paper)))
        await pg_session.commit()

        pg_session.add(Document(**_document_fields(paper)))
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()

    async def test_same_checksum_for_different_papers(self, pg_session: AsyncSession) -> None:
        paper_one = await _create_paper(pg_session, "W1")
        paper_two = await _create_paper(pg_session, "W2")
        checksum = "b" * 64
        shared_key = f"bb/{checksum}.pdf"

        pg_session.add(
            Document(
                **_document_fields(paper_one, sha256_checksum=checksum, storage_key=shared_key)
            )
        )
        pg_session.add(
            Document(
                **_document_fields(paper_two, sha256_checksum=checksum, storage_key=shared_key)
            )
        )
        await pg_session.commit()

        assert (await pg_session.get(Document, 1)) is not None
        assert (await pg_session.get(Document, 2)) is not None

    async def test_same_storage_key_shared_across_papers(self, pg_session: AsyncSession) -> None:
        paper_one = await _create_paper(pg_session, "W3")
        paper_two = await _create_paper(pg_session, "W4")
        shared_key = "cc/content-addressed.pdf"

        pg_session.add(Document(**_document_fields(paper_one, storage_key=shared_key)))
        pg_session.add(
            Document(
                **_document_fields(paper_two, storage_key=shared_key, sha256_checksum="c" * 64)
            )
        )
        await pg_session.commit()

        assert (await pg_session.get(Document, 1)).storage_key == shared_key
        assert (await pg_session.get(Document, 2)).storage_key == shared_key

    async def test_invalid_paper_fk_rejected(self, pg_session: AsyncSession) -> None:
        paper = await _create_paper(pg_session)
        pg_session.add(Document(**_document_fields(paper, paper_id=999999)))
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()

    async def test_invalid_status_rejected(self, pg_session: AsyncSession) -> None:
        paper = await _create_paper(pg_session)
        pg_session.add(Document(**_document_fields(paper, status="bogus")))
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()

    async def test_negative_attempts_rejected(self, pg_session: AsyncSession) -> None:
        paper = await _create_paper(pg_session)
        pg_session.add(Document(**_document_fields(paper, attempts=-1)))
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()

    async def test_nonpositive_file_size_rejected(self, pg_session: AsyncSession) -> None:
        paper = await _create_paper(pg_session)
        pg_session.add(Document(**_document_fields(paper, file_size_bytes=0)))
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()

    async def test_timestamps_are_timezone_aware(self, pg_session: AsyncSession) -> None:
        paper = await _create_paper(pg_session)
        doc = Document(**_document_fields(paper))
        pg_session.add(doc)
        await pg_session.commit()

        await pg_session.refresh(doc)
        assert doc.created_at is not None and doc.created_at.tzinfo is not None
        assert doc.updated_at is not None and doc.updated_at.tzinfo is not None


class TestExtractionResultModel:
    async def test_insert_and_jsonb_retrieval(self, pg_session: AsyncSession) -> None:
        paper = await _create_paper(pg_session)
        doc = Document(**_document_fields(paper))
        pg_session.add(doc)
        await pg_session.commit()

        result = ExtractionResult(**_extraction_fields(doc))
        pg_session.add(result)
        await pg_session.commit()

        fetched = await pg_session.get(ExtractionResult, result.id)
        assert fetched is not None
        assert fetched.document_id == doc.id
        assert fetched.parser_name == "pypdf"
        assert fetched.parser_version == "0.0.1"
        assert fetched.page_count == 2
        assert fetched.extracted_metadata == {"title": "Example"}
        assert fetched.pages == [
            {"page_number": 1, "text": "Hello"},
            {"page_number": 2, "text": "World"},
        ]
        assert fetched.warnings == ["page 2: low text density"]

    async def test_multiple_results_same_parser_version_allowed(
        self, pg_session: AsyncSession
    ) -> None:
        paper = await _create_paper(pg_session)
        doc = Document(**_document_fields(paper))
        pg_session.add(doc)
        await pg_session.commit()

        pg_session.add(ExtractionResult(**_extraction_fields(doc)))
        pg_session.add(ExtractionResult(**_extraction_fields(doc)))
        await pg_session.commit()

        assert (await pg_session.get(ExtractionResult, 1)) is not None
        assert (await pg_session.get(ExtractionResult, 2)) is not None

    async def test_invalid_document_fk_rejected(self, pg_session: AsyncSession) -> None:
        paper = await _create_paper(pg_session)
        doc = Document(**_document_fields(paper))
        pg_session.add(doc)
        await pg_session.commit()

        pg_session.add(ExtractionResult(**_extraction_fields(doc, document_id=999999)))
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()


class TestStructuredExtractionModel:
    async def _create_extraction(self, pg_session: AsyncSession) -> ExtractionResult:
        """Build a committed paper → document → extraction chain for tests."""
        paper = await _create_paper(pg_session)
        doc = Document(**_document_fields(paper))
        pg_session.add(doc)
        await pg_session.commit()
        return await _create_extraction(pg_session, doc)

    async def test_insert_and_retrieve(self, pg_session: AsyncSession) -> None:
        extraction = await self._create_extraction(pg_session)
        row = StructuredExtraction(**_structured_fields(extraction))
        pg_session.add(row)
        await pg_session.commit()

        fetched = await pg_session.get(StructuredExtraction, row.id)
        assert fetched is not None
        assert fetched.source_extraction_id == extraction.id
        assert fetched.structurer_name == "heuristic-segmenter"
        assert fetched.structurer_version == "0.1.0"
        assert fetched.input_sha256 == "d" * 64
        assert fetched.structured_data == {"page_count": 2, "sections": []}
        assert fetched.warnings == []

    async def test_links_to_existing_extraction_result(self, pg_session: AsyncSession) -> None:
        extraction = await self._create_extraction(pg_session)
        row = StructuredExtraction(**_structured_fields(extraction))
        pg_session.add(row)
        await pg_session.commit()

        # The owning document is reachable only through extraction_results.
        linked = await pg_session.get(ExtractionResult, row.source_extraction_id)
        assert linked is not None
        assert linked.document_id is not None

    async def test_no_document_id_column(self, pg_session: AsyncSession) -> None:
        # The schema deliberately stores no document_id: document ownership
        # is derived through extraction_results.document_id.
        columns = (
            (
                await pg_session.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name = 'structured_extractions'"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert "document_id" not in columns
        assert set(columns) == {
            "id",
            "source_extraction_id",
            "structurer_name",
            "structurer_version",
            "input_sha256",
            "created_at",
            "structured_data",
            "warnings",
        }

    async def test_invalid_source_extraction_fk_rejected(self, pg_session: AsyncSession) -> None:
        extraction = await self._create_extraction(pg_session)
        pg_session.add(
            StructuredExtraction(**_structured_fields(extraction, source_extraction_id=999999))
        )
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()

    async def test_deleting_referenced_extraction_restricted(
        self, pg_session: AsyncSession
    ) -> None:
        extraction = await self._create_extraction(pg_session)
        pg_session.add(StructuredExtraction(**_structured_fields(extraction)))
        await pg_session.commit()

        await pg_session.delete(extraction)
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()

    async def test_duplicate_dedupe_key_rejected(self, pg_session: AsyncSession) -> None:
        extraction = await self._create_extraction(pg_session)
        pg_session.add(StructuredExtraction(**_structured_fields(extraction)))
        await pg_session.commit()

        pg_session.add(StructuredExtraction(**_structured_fields(extraction)))
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()

    async def test_different_structurer_version_allowed(self, pg_session: AsyncSession) -> None:
        extraction = await self._create_extraction(pg_session)
        pg_session.add(StructuredExtraction(**_structured_fields(extraction)))
        pg_session.add(
            StructuredExtraction(**_structured_fields(extraction, structurer_version="0.2.0"))
        )
        await pg_session.commit()

        rows = (
            (await pg_session.execute(text("SELECT id FROM structured_extractions")))
            .scalars()
            .all()
        )
        assert len(rows) == 2

    async def test_different_input_sha256_allowed(self, pg_session: AsyncSession) -> None:
        extraction = await self._create_extraction(pg_session)
        pg_session.add(StructuredExtraction(**_structured_fields(extraction)))
        pg_session.add(
            StructuredExtraction(**_structured_fields(extraction, input_sha256="e" * 64))
        )
        await pg_session.commit()

        rows = (
            (await pg_session.execute(text("SELECT id FROM structured_extractions")))
            .scalars()
            .all()
        )
        assert len(rows) == 2

    @pytest.mark.parametrize(
        "invalid_sha, expected_error",
        [
            ("D" * 64, IntegrityError),  # uppercase hex fails the CHECK
            ("d" * 63, IntegrityError),  # too short fails the CHECK
            ("d" * 65, DataError),  # exceeds VARCHAR(64) before the CHECK
            ("z" * 64, IntegrityError),  # non-hex characters fail the CHECK
            ("", IntegrityError),  # empty fails the CHECK
        ],
    )
    async def test_invalid_input_sha256_rejected(
        self, pg_session: AsyncSession, invalid_sha: str, expected_error: type[Exception]
    ) -> None:
        extraction = await self._create_extraction(pg_session)
        pg_session.add(
            StructuredExtraction(**_structured_fields(extraction, input_sha256=invalid_sha))
        )
        with pytest.raises(expected_error):
            await pg_session.commit()
        await pg_session.rollback()

    async def test_created_at_is_timezone_aware_server_default(
        self, pg_session: AsyncSession
    ) -> None:
        extraction = await self._create_extraction(pg_session)
        # Raw SQL insert omits created_at entirely so the server default is
        # exercised instead of any ORM-side value.
        await pg_session.execute(
            text(
                "INSERT INTO structured_extractions "
                "(source_extraction_id, structurer_name, structurer_version, input_sha256) "
                "VALUES (:extraction_id, :name, :version, :sha)"
            ),
            {
                "extraction_id": extraction.id,
                "name": "heuristic-segmenter",
                "version": "0.1.0",
                "sha": "d" * 64,
            },
        )
        await pg_session.commit()

        created_at = (
            await pg_session.execute(
                text("SELECT created_at FROM structured_extractions ORDER BY id DESC LIMIT 1")
            )
        ).scalar_one()
        assert created_at is not None and created_at.tzinfo is not None

    async def test_jsonb_preserves_nested_unicode_and_lists(self, pg_session: AsyncSession) -> None:
        extraction = await self._create_extraction(pg_session)
        payload = {
            "page_count": 2,
            "sections": [
                {
                    "section_id": "sec-000-abcdef12",
                    "heading": "Методы \u4f8b — émoji \U0001f600",
                    "heading_span": {
                        "page_number": 1,
                        "start_offset": 0,
                        "end_offset": 10,
                        "raw_text": "Методы \u4f8b",
                    },
                    "paragraphs": [
                        {"index": 0, "text": "line1\nline2\r", "spans": [{"page_number": 1}]},
                    ],
                }
            ],
        }
        warnings = [{"code": "page_empty", "message": "стр. 2 пуста", "page_number": 2}]
        row = StructuredExtraction(
            **_structured_fields(extraction, structured_data=payload, warnings=warnings)
        )
        pg_session.add(row)
        await pg_session.commit()

        fetched = await pg_session.get(StructuredExtraction, row.id)
        assert fetched is not None
        assert fetched.structured_data == payload
        assert fetched.warnings == warnings

    async def test_server_defaults_for_jsonb_columns(self, pg_session: AsyncSession) -> None:
        extraction = await self._create_extraction(pg_session)
        # Raw SQL insert omits the JSONB columns so the server defaults
        # ({}, []) are exercised instead of ORM-side defaults.
        await pg_session.execute(
            text(
                "INSERT INTO structured_extractions "
                "(source_extraction_id, structurer_name, structurer_version, input_sha256) "
                "VALUES (:extraction_id, :name, :version, :sha)"
            ),
            {
                "extraction_id": extraction.id,
                "name": "heuristic-segmenter",
                "version": "0.1.0",
                "sha": "d" * 64,
            },
        )
        await pg_session.commit()

        row = (
            await pg_session.execute(
                text(
                    "SELECT structured_data, warnings FROM structured_extractions "
                    "ORDER BY id DESC LIMIT 1"
                )
            )
        ).one()
        assert row.structured_data == {}
        assert row.warnings == []
