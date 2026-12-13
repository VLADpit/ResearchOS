"""PostgreSQL integration tests for the Sprint 2 database foundation.

Exercises the ``Document`` and ``ExtractionResult`` ORM models and the
``0002_create_documents_tables`` migration constraints against the dedicated
test database provided by the shared ``pg_session`` fixture in
``tests/conftest.py``. No PDF files, storage adapters or extraction engines
are involved; all rows are inserted through the ORM.
"""

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.documents.models import Document, DocumentStatus, ExtractionResult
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
