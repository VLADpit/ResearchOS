"""Tests for :class:`StructuringService` (task 05.11.1.4).

Pure unit coverage of the stored-page conversion runs without a database;
everything else exercises the service against the dedicated migrated
PostgreSQL test database (``pg_session`` fixture) with a fake or the real
heuristic structurer, verifying transaction boundaries, idempotency, error
mapping and the exact JSONB payloads written by the serialization contract.
"""

from collections.abc import Sequence
from dataclasses import replace

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from researchos.documents.models import (
    Document,
    DocumentStatus,
    ExtractionResult,
    StructuredExtraction,
)
from researchos.documents.structuring import (
    STRUCTURER_NAME,
    STRUCTURER_VERSION,
    HeuristicSegmenter,
    InvalidStructuringInputError,
    ProvenanceInvariantError,
    SourcePageDTO,
    StructuredDocumentDTO,
    StructuringSerializationError,
    StructuringWarningCode,
    StructuringWarningDTO,
    compute_input_sha256,
    structured_document_from_json,
    structured_document_to_json,
    structuring_warnings_to_json,
)
from researchos.documents.structuring import service as service_module
from researchos.documents.structuring.exceptions import (
    ExtractionResultNotFoundError,
    InvalidExtractionPagesError,
    StructuringRunError,
)
from researchos.documents.structuring.repository import StructuredExtractionRepository
from researchos.documents.structuring.service import StructuringService, _pages_from_extraction
from researchos.papers.models import Paper

IMRAD_TEXT = """Introduction
Scientific research requires clear structure.
We propose a method for organizing it.

Methods
We collected twelve papers from three venues.
The analysis followed standard procedures."""


def _source_pages(*texts: str) -> list[SourcePageDTO]:
    """Build source pages with consecutive 1-based numbers."""
    return [SourcePageDTO(page_number=index, text=text) for index, text in enumerate(texts, 1)]


def _page_rows(*texts: str) -> list[dict[str, object]]:
    """Build ``ExtractionResult.pages`` JSON rows for the given texts."""
    return [{"page_number": index, "text": text} for index, text in enumerate(texts, 1)]


def _extraction_with_pages(pages: list[object]) -> ExtractionResult:
    """Unflushed ORM instance for pure parsing tests (no database needed)."""
    return ExtractionResult(
        document_id=1,
        parser_name="pypdf",
        parser_version="0.0.1",
        page_count=len(pages),
        extracted_metadata={},
        pages=pages,
        warnings=[],
    )


class _FakeStructurer:
    """``DocumentStructurer`` double: records calls, can fail or observe DB state."""

    def __init__(
        self,
        *,
        result: StructuredDocumentDTO | None = None,
        error: Exception | None = None,
        session: AsyncSession | None = None,
    ) -> None:
        self._result = result
        self._error = error
        self._session = session
        self.calls: list[list[SourcePageDTO]] = []
        self.observed_in_transaction: bool | None = None

    def structure(self, pages: Sequence[SourcePageDTO]) -> StructuredDocumentDTO:
        self.calls.append(list(pages))
        if self._session is not None:
            self.observed_in_transaction = self._session.in_transaction()
        if self._error is not None:
            raise self._error
        if self._result is not None:
            return self._result
        return HeuristicSegmenter().structure(pages)


def _result_with_warning() -> StructuredDocumentDTO:
    """Deterministic DTO carrying exactly one document-level warning."""
    base = HeuristicSegmenter().structure([SourcePageDTO(page_number=1, text="plain text")])
    return replace(
        base,
        warnings=(
            StructuringWarningDTO(
                code=StructuringWarningCode.NO_HEADINGS.value,
                message="no heading recognized",
                page_number=None,
            ),
        ),
    )


async def _create_extraction(
    pg_session: AsyncSession,
    pages: list[dict[str, object]],
) -> tuple[ExtractionResult, Document]:
    """Build a committed paper -> document -> extraction chain."""
    paper = Paper(source="openalex", external_id="W1", title="Paper W1")
    pg_session.add(paper)
    await pg_session.commit()
    document = Document(
        paper_id=paper.id,
        original_filename="paper.pdf",
        mime_type="application/pdf",
        file_size_bytes=12345,
        sha256_checksum="a" * 64,
        storage_key="aa/" + "a" * 64 + ".pdf",
    )
    pg_session.add(document)
    await pg_session.commit()
    result = ExtractionResult(
        document_id=document.id,
        parser_name="pypdf",
        parser_version="0.0.1",
        page_count=len(pages),
        extracted_metadata={},
        pages=pages,
        warnings=[],
    )
    pg_session.add(result)
    await pg_session.commit()
    return result, document


async def _artifact_count(pg_session: AsyncSession, source_extraction_id: int) -> int:
    """Count persisted artifacts of one source extraction (autobegins)."""
    count = await pg_session.scalar(
        select(func.count())
        .select_from(StructuredExtraction)
        .where(StructuredExtraction.source_extraction_id == source_extraction_id)
    )
    await pg_session.rollback()
    return count or 0


class TestSourcePageParsing:
    """Unit coverage of the stored-page conversion: no database involved."""

    def test_valid_rows_convert_to_source_pages(self) -> None:
        extraction = _extraction_with_pages(_page_rows("alpha", "beta"))
        pages = _pages_from_extraction(extraction)
        assert pages == [SourcePageDTO(page_number=1, text="alpha"), SourcePageDTO(2, "beta")]

    def test_empty_rows_yield_empty_page_list(self) -> None:
        assert _pages_from_extraction(_extraction_with_pages([])) == []

    @pytest.mark.parametrize(
        "rows",
        [
            [{"page_number": "1", "text": "x"}],
            [{"page_number": 1}],
            [{"text": "x"}],
            [{"page_number": True, "text": "x"}],
            [{"page_number": 1, "text": 5}],
            ["not-a-dict"],
            [None],
        ],
    )
    def test_invalid_rows_rejected(self, rows: list[object]) -> None:
        with pytest.raises(InvalidExtractionPagesError):
            _pages_from_extraction(_extraction_with_pages(rows))

    def test_error_message_never_echoes_offending_values(self) -> None:
        rows = [{"page_number": "SECRET-PAGE", "text": "SECRET-TEXT"}]
        with pytest.raises(InvalidExtractionPagesError) as excinfo:
            _pages_from_extraction(_extraction_with_pages(rows))
        message = str(excinfo.value)
        assert "SECRET-PAGE" not in message
        assert "SECRET-TEXT" not in message


class TestStructuringService:
    """PostgreSQL integration coverage of the happy path and idempotency."""

    async def test_successful_segmentation_persists_artifact(
        self, pg_session: AsyncSession
    ) -> None:
        extraction, _ = await _create_extraction(pg_session, _page_rows(IMRAD_TEXT))
        structurer = _FakeStructurer()
        service = StructuringService(pg_session, structurer)

        record, inserted = await service.structure_extraction(extraction.id)

        assert inserted is True
        assert record.source_extraction_id == extraction.id
        assert record.structurer_name == STRUCTURER_NAME
        assert record.structurer_version == STRUCTURER_VERSION
        expected_pages = _source_pages(IMRAD_TEXT)
        assert record.input_sha256 == compute_input_sha256(expected_pages)
        expected_dto = HeuristicSegmenter().structure(expected_pages)
        assert record.structured_data == structured_document_to_json(expected_dto)
        assert record.warnings == structuring_warnings_to_json(expected_dto.warnings)
        # The structurer received exactly the stored pages, unmodified.
        assert structurer.calls == [expected_pages]

    async def test_rerun_returns_existing_record(self, pg_session: AsyncSession) -> None:
        extraction, _ = await _create_extraction(pg_session, _page_rows(IMRAD_TEXT))
        structurer = _FakeStructurer(result=_result_with_warning())
        service = StructuringService(pg_session, structurer)

        first, first_inserted = await service.structure_extraction(extraction.id)
        second, second_inserted = await service.structure_extraction(extraction.id)

        assert first_inserted is True
        assert second_inserted is False
        assert second.id == first.id
        assert await _artifact_count(pg_session, extraction.id) == 1
        # Segmentation itself still ran; deduplication happens at storage.
        assert len(structurer.calls) == 2

    async def test_input_sha256_and_payload_exactness(self, pg_session: AsyncSession) -> None:
        extraction, _ = await _create_extraction(
            pg_session, _page_rows("first page", "second page")
        )
        service = StructuringService(pg_session, HeuristicSegmenter())

        record, inserted = await service.structure_extraction(extraction.id)

        assert inserted is True
        pages = _source_pages("first page", "second page")
        digest = compute_input_sha256(pages)
        assert record.input_sha256 == digest
        assert len(digest) == 64
        dto = HeuristicSegmenter().structure(pages)
        assert record.structured_data == structured_document_to_json(dto)
        # The stored payload survives the strict deserializer unchanged.
        restored = structured_document_from_json(record.structured_data, record.warnings)
        assert restored == dto

    async def test_warnings_stored_in_dedicated_column(self, pg_session: AsyncSession) -> None:
        extraction, _ = await _create_extraction(pg_session, _page_rows(IMRAD_TEXT))
        dto = _result_with_warning()
        structurer = _FakeStructurer(result=dto)
        service = StructuringService(pg_session, structurer)

        record, inserted = await service.structure_extraction(extraction.id)

        assert inserted is True
        expected_warnings = structuring_warnings_to_json(dto.warnings)
        assert expected_warnings  # the fixture really carries a warning
        assert record.warnings == expected_warnings
        assert record.warnings[0]["page_number"] is None
        # Warnings live only in their own column; the main payload never
        # duplicates them.
        assert "warnings" not in record.structured_data
        assert record.structured_data == structured_document_to_json(dto)

    async def test_empty_pages_are_valid_input(self, pg_session: AsyncSession) -> None:
        extraction, _ = await _create_extraction(pg_session, [])
        service = StructuringService(pg_session, HeuristicSegmenter())

        record, inserted = await service.structure_extraction(extraction.id)

        assert inserted is True
        assert record.input_sha256 == compute_input_sha256([])
        assert record.structured_data["page_count"] == 0
        codes = [warning["code"] for warning in record.warnings]
        assert StructuringWarningCode.EMPTY_DOCUMENT.value in codes

    async def test_document_and_extraction_state_untouched(self, pg_session: AsyncSession) -> None:
        extraction, document = await _create_extraction(pg_session, _page_rows(IMRAD_TEXT))
        # Capture ids up front: rollbacks expire ORM objects, so attribute
        # access afterwards would trigger lazy IO outside an async context.
        extraction_id = extraction.id
        document_id = document.id
        # Mark the document as owned by an in-flight run; structuring must
        # never touch status, token, lease or error fields.
        document.status = DocumentStatus.COMPLETED.value
        document.processing_token = "owner-token"
        pg_session.add(document)
        await pg_session.commit()

        service = StructuringService(pg_session, _FakeStructurer())
        await service.structure_extraction(extraction_id)

        pg_session.expire_all()
        refreshed = await pg_session.get(Document, document_id)
        assert refreshed is not None
        assert refreshed.status == DocumentStatus.COMPLETED.value
        assert refreshed.processing_token == "owner-token"
        assert refreshed.lease_expires_at is None
        assert refreshed.error_code is None
        assert refreshed.error_message is None
        refreshed_extraction = await pg_session.get(ExtractionResult, extraction_id)
        assert refreshed_extraction is not None
        assert refreshed_extraction.pages == _page_rows(IMRAD_TEXT)


class TestErrorPaths:
    """Controlled domain errors: nothing leaks, nothing is persisted."""

    async def test_missing_extraction_raises_domain_error(self, pg_session: AsyncSession) -> None:
        structurer = _FakeStructurer()
        service = StructuringService(pg_session, structurer)
        with pytest.raises(ExtractionResultNotFoundError):
            await service.structure_extraction(999999)
        assert structurer.calls == []
        # The failed read transaction was rolled back cleanly.
        assert pg_session.in_transaction() is False

    @pytest.mark.parametrize(
        "rows",
        [
            [{"page_number": "1", "text": "x"}],
            [{"page_number": 1}],
            [{"page_number": True, "text": "x"}],
            [{"page_number": 1, "text": 5}],
            ["not-a-dict"],
        ],
    )
    async def test_invalid_stored_pages_rejected(
        self, pg_session: AsyncSession, rows: list[object]
    ) -> None:
        extraction, _ = await _create_extraction(pg_session, rows)
        # The rollback of the failed read transaction expires ORM objects, so
        # the id is captured before the service call.
        extraction_id = extraction.id
        structurer = _FakeStructurer()
        service = StructuringService(pg_session, structurer)
        with pytest.raises(InvalidExtractionPagesError):
            await service.structure_extraction(extraction_id)
        assert structurer.calls == []
        assert await _artifact_count(pg_session, extraction_id) == 0

    async def test_structurer_input_error_wrapped(self, pg_session: AsyncSession) -> None:
        extraction, _ = await _create_extraction(pg_session, _page_rows(IMRAD_TEXT))
        secret = "internal detail must not leak"
        structurer = _FakeStructurer(error=InvalidStructuringInputError(secret))
        service = StructuringService(pg_session, structurer)
        with pytest.raises(StructuringRunError) as excinfo:
            await service.structure_extraction(extraction.id)
        assert secret not in str(excinfo.value)
        assert isinstance(excinfo.value.__cause__, InvalidStructuringInputError)
        assert await _artifact_count(pg_session, extraction.id) == 0

    async def test_structurer_internal_error_wrapped(self, pg_session: AsyncSession) -> None:
        extraction, _ = await _create_extraction(pg_session, _page_rows(IMRAD_TEXT))
        structurer = _FakeStructurer(error=ProvenanceInvariantError("segmenter bug"))
        service = StructuringService(pg_session, structurer)
        with pytest.raises(StructuringRunError) as excinfo:
            await service.structure_extraction(extraction.id)
        assert "segmenter bug" not in str(excinfo.value)
        assert isinstance(excinfo.value.__cause__, ProvenanceInvariantError)
        assert await _artifact_count(pg_session, extraction.id) == 0

    async def test_serialization_failure_wrapped(
        self, pg_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        extraction, _ = await _create_extraction(pg_session, _page_rows(IMRAD_TEXT))

        def raiser(dto: StructuredDocumentDTO) -> dict[str, object]:
            raise StructuringSerializationError("malformed payload internals")

        monkeypatch.setattr(service_module, "structured_document_to_json", raiser)
        service = StructuringService(pg_session, _FakeStructurer())
        with pytest.raises(StructuringRunError) as excinfo:
            await service.structure_extraction(extraction.id)
        assert "malformed payload internals" not in str(excinfo.value)
        assert isinstance(excinfo.value.__cause__, StructuringSerializationError)
        assert await _artifact_count(pg_session, extraction.id) == 0


class TestTransactionBoundaries:
    """The service owns transaction boundaries; the repository does not."""

    async def test_no_transaction_open_during_segmentation(self, pg_session: AsyncSession) -> None:
        extraction, _ = await _create_extraction(pg_session, _page_rows(IMRAD_TEXT))
        structurer = _FakeStructurer(session=pg_session)
        service = StructuringService(pg_session, structurer)

        await service.structure_extraction(extraction.id)

        # The structurer observed no open transaction, and the session is
        # clean again after the run.
        assert structurer.observed_in_transaction is False
        assert pg_session.in_transaction() is False

    async def test_save_runs_in_transaction_and_failure_rolls_back(
        self, pg_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        extraction, _ = await _create_extraction(pg_session, _page_rows(IMRAD_TEXT))
        # The rolled-back write transaction expires ORM objects, so the id is
        # captured before the service call.
        extraction_id = extraction.id
        observed: dict[str, bool] = {}

        async def failing_create(
            self: StructuredExtractionRepository, **kwargs: object
        ) -> tuple[StructuredExtraction, bool]:
            observed["in_transaction"] = self._session.in_transaction()
            raise RuntimeError("simulated save failure")

        monkeypatch.setattr(StructuredExtractionRepository, "create", failing_create)
        service = StructuringService(pg_session, _FakeStructurer())
        with pytest.raises(RuntimeError, match="simulated save failure"):
            await service.structure_extraction(extraction_id)

        # The insert ran inside the service's write transaction, and the
        # failure rolled that transaction back completely.
        assert observed["in_transaction"] is True
        assert pg_session.in_transaction() is False
        assert await _artifact_count(pg_session, extraction_id) == 0

    async def test_committed_artifact_visible_to_another_session(
        self, pg_session: AsyncSession, test_database_url: str
    ) -> None:
        extraction, _ = await _create_extraction(pg_session, _page_rows(IMRAD_TEXT))
        service = StructuringService(pg_session, _FakeStructurer())
        await service.structure_extraction(extraction.id)
        assert pg_session.in_transaction() is False

        # A separate session/engine sees the row only after the service's
        # write transaction committed.
        engine = create_async_engine(test_database_url, poolclass=NullPool)
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
            async with factory() as other:
                count = await other.scalar(
                    select(func.count())
                    .select_from(StructuredExtraction)
                    .where(StructuredExtraction.source_extraction_id == extraction.id)
                )
            assert count == 1
        finally:
            await engine.dispose()
