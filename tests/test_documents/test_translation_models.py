"""Tests for the translation persistence layer (Task 06.1).

Two layers of coverage:

- pure metadata tests asserting that ``Base.metadata`` carries exactly the
  columns, CHECK/unique constraints, FKs and the partial unique index
  required by ``docs/translation_design.md`` §8.1–8.3;
- PostgreSQL integration tests (``pg_session`` fixture) exercising the
  migration ``0006_translation`` constraints against real rows.

No repository, service, provider or worker is involved: all rows are
inserted through the ORM directly.
"""

import pytest
from sqlalchemy import CheckConstraint, UniqueConstraint, text
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.core.database import Base
from researchos.documents.models import (
    Document,
    ExtractionResult,
    StructuredExtraction,
)
from researchos.documents.translation.models import (
    TranslatedSegment,
    TranslationRun,
    TranslationRunStatus,
)
from researchos.papers.models import Paper


def _check_names(table_name: str) -> set[str]:
    """Return the names of all CHECK constraints of a metadata table."""
    return {
        constraint.name
        for constraint in Base.metadata.tables[table_name].constraints
        if isinstance(constraint, CheckConstraint) and constraint.name is not None
    }


def _unique_names(table_name: str) -> set[str]:
    """Return the names of all unique constraints of a metadata table."""
    return {
        constraint.name
        for constraint in Base.metadata.tables[table_name].constraints
        if isinstance(constraint, UniqueConstraint) and constraint.name is not None
    }


class TestTranslationMetadata:
    def test_metadata_contains_both_tables(self) -> None:
        tables = Base.metadata.tables
        assert "translation_runs" in tables
        assert "translated_segments" in tables
        assert TranslationRun.__tablename__ == "translation_runs"
        assert TranslatedSegment.__tablename__ == "translated_segments"

    def test_translation_run_columns(self) -> None:
        columns = set(Base.metadata.tables["translation_runs"].columns.keys())
        assert columns == {
            "id",
            "source_extraction_id",
            "provider_name",
            "provider_version",
            "model_name",
            "source_language",
            "target_language",
            "input_sha256",
            "glossary_sha256",
            "glossary",
            "provider_params",
            "provider_params_sha256",
            "status",
            "attempts",
            "segment_count",
            "translated_count",
            "error_code",
            "error_message",
            "processing_token",
            "lease_expires_at",
            "created_at",
            "updated_at",
        }

    def test_translated_segment_columns(self) -> None:
        columns = set(Base.metadata.tables["translated_segments"].columns.keys())
        assert columns == {
            "id",
            "run_id",
            "paragraph_id",
            "section_position",
            "kind",
            "paragraph_index",
            "source_text",
            "source_spans",
            "section_id",
            "translated_text",
            "preservation_flags",
            "warnings",
            "created_at",
        }
        # Append-only artifact: no updated_at column exists (§8.3).
        assert "updated_at" not in columns

    def test_translation_run_check_constraints(self) -> None:
        assert _check_names("translation_runs") == {
            "ck_translation_runs_input_sha256_format",
            "ck_translation_runs_glossary_sha256_format",
            "ck_translation_runs_provider_params_sha256_format",
            "ck_translation_runs_status_supported",
            "ck_translation_runs_attempts_nonnegative",
            "ck_translation_runs_segment_count_nonnegative",
            "ck_translation_runs_translated_count_nonnegative",
        }

    def test_translated_segment_check_constraints(self) -> None:
        assert _check_names("translated_segments") == {
            "ck_translated_segments_paragraph_id_format",
            "ck_translated_segments_kind_supported",
            "ck_translated_segments_paragraph_index_min",
            "ck_translated_segments_section_position_nonnegative",
            "ck_translated_segments_kind_index",
        }

    def test_translation_run_unique_and_partial_index(self) -> None:
        indexes = {
            index.name: index
            for index in Base.metadata.tables["translation_runs"].indexes
            if index.name is not None
        }
        assert "uq_translation_runs_active_dedupe" in indexes
        dedupe = indexes["uq_translation_runs_active_dedupe"]
        assert dedupe.unique is True
        assert [column.name for column in dedupe.columns] == [
            "source_extraction_id",
            "provider_name",
            "provider_version",
            "model_name",
            "input_sha256",
            "glossary_sha256",
            "provider_params_sha256",
        ]
        where = dedupe.dialect_options["postgresql"]["where"]
        assert where is not None
        rendered = str(where)
        assert "'pending'" in rendered
        assert "'processing'" in rendered

    def test_translated_segment_unique_constraints(self) -> None:
        assert _unique_names("translated_segments") == {
            "uq_translated_segments_position",
            "uq_translated_segments_paragraph_id",
        }
        by_name = {
            constraint.name: constraint
            for constraint in Base.metadata.tables["translated_segments"].constraints
            if isinstance(constraint, UniqueConstraint)
        }
        assert [c.name for c in by_name["uq_translated_segments_position"].columns] == [
            "run_id",
            "section_position",
            "paragraph_index",
        ]
        assert [c.name for c in by_name["uq_translated_segments_paragraph_id"].columns] == [
            "run_id",
            "paragraph_id",
        ]

    def test_foreign_keys_are_restrict(self) -> None:
        runs_fks = {
            (fk.parent.name, fk.column.table.name, fk.column.name, fk.ondelete)
            for fk in Base.metadata.tables["translation_runs"].foreign_keys
        }
        assert runs_fks == {("source_extraction_id", "structured_extractions", "id", "RESTRICT")}
        segments_fks = {
            (fk.parent.name, fk.column.table.name, fk.column.name, fk.ondelete)
            for fk in Base.metadata.tables["translated_segments"].foreign_keys
        }
        assert segments_fks == {("run_id", "translation_runs", "id", "RESTRICT")}

    def test_status_enum_matches_check_list(self) -> None:
        # The CHECK constraint literal list must cover exactly the enum values.
        check_sql = next(
            str(constraint.sqltext)
            for constraint in Base.metadata.tables["translation_runs"].constraints
            if getattr(constraint, "name", None) == "ck_translation_runs_status_supported"
        )
        for member in TranslationRunStatus:
            assert f"'{member.value}'" in check_sql


def _run_fields(extraction: StructuredExtraction, **overrides: object) -> dict[str, object]:
    """Return valid translation-run field values with optional overrides."""
    fields: dict[str, object] = {
        "source_extraction_id": extraction.id,
        "provider_name": "openai-compat",
        "provider_version": "0.1.0",
        "model_name": "gpt-4o-mini",
        "input_sha256": "a" * 64,
        "glossary_sha256": "b" * 64,
        "provider_params_sha256": "c" * 64,
        "segment_count": 2,
    }
    fields.update(overrides)
    return fields


def _segment_fields(run: TranslationRun, **overrides: object) -> dict[str, object]:
    """Return valid translated-segment field values with optional overrides."""
    fields: dict[str, object] = {
        "run_id": run.id,
        "paragraph_id": "e" * 64,
        "section_position": 0,
        "kind": "paragraph",
        "paragraph_index": 0,
        "source_text": "Hello world",
        "source_spans": [{"page_number": 1, "start_offset": 0, "end_offset": 11}],
        "section_id": "sec-000-abcdef12",
        "translated_text": "Привет, мир",
        "preservation_flags": {"numbers": True, "citations": True},
        "warnings": [],
    }
    fields.update(overrides)
    return fields


async def _create_source_chain(pg_session: AsyncSession, suffix: str = "1") -> StructuredExtraction:
    """Insert and commit a minimal paper → document → extraction → artifact chain."""
    paper = Paper(source="openalex", external_id=f"W{suffix}", title=f"Paper W{suffix}")
    pg_session.add(paper)
    await pg_session.commit()
    document = Document(
        paper_id=paper.id,
        original_filename="paper.pdf",
        mime_type="application/pdf",
        file_size_bytes=12345,
        sha256_checksum="f" * 64,
        storage_key=f"ff/{'f' * 64}.pdf",
    )
    pg_session.add(document)
    await pg_session.commit()
    extraction = ExtractionResult(
        document_id=document.id,
        parser_name="pypdf",
        parser_version="0.0.1",
        page_count=1,
        extracted_metadata={},
        pages=[{"page_number": 1, "text": "Hello world"}],
        warnings=[],
    )
    pg_session.add(extraction)
    await pg_session.commit()
    artifact = StructuredExtraction(
        source_extraction_id=extraction.id,
        structurer_name="heuristic-segmenter",
        structurer_version="0.1.0",
        input_sha256="d" * 64,
        structured_data={"page_count": 1, "sections": []},
        warnings=[],
    )
    pg_session.add(artifact)
    await pg_session.commit()
    return artifact


class TestTranslationRunModel:
    async def test_insert_and_defaults(self, pg_session: AsyncSession) -> None:
        artifact = await _create_source_chain(pg_session)
        run = TranslationRun(**_run_fields(artifact))
        pg_session.add(run)
        await pg_session.commit()

        fetched = await pg_session.get(TranslationRun, run.id)
        assert fetched is not None
        assert fetched.source_extraction_id == artifact.id
        assert fetched.provider_name == "openai-compat"
        assert fetched.provider_version == "0.1.0"
        assert fetched.model_name == "gpt-4o-mini"
        assert fetched.source_language == "en"
        assert fetched.target_language == "ru"
        assert fetched.status == TranslationRunStatus.PENDING
        assert fetched.attempts == 0
        assert fetched.translated_count == 0
        assert fetched.segment_count == 2
        assert fetched.glossary == []
        assert fetched.provider_params == {}
        assert fetched.processing_token is None
        assert fetched.lease_expires_at is None
        assert fetched.error_code is None
        assert fetched.error_message is None
        assert fetched.created_at is not None and fetched.created_at.tzinfo is not None
        assert fetched.updated_at is not None and fetched.updated_at.tzinfo is not None

    async def test_invalid_status_rejected(self, pg_session: AsyncSession) -> None:
        artifact = await _create_source_chain(pg_session)
        pg_session.add(TranslationRun(**_run_fields(artifact, status="bogus")))
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()

    @pytest.mark.parametrize("counter", ["attempts", "segment_count", "translated_count"])
    async def test_negative_counters_rejected(self, pg_session: AsyncSession, counter: str) -> None:
        artifact = await _create_source_chain(pg_session)
        pg_session.add(TranslationRun(**_run_fields(artifact, **{counter: -1})))
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()

    @pytest.mark.parametrize(
        "hash_field",
        ["input_sha256", "glossary_sha256", "provider_params_sha256"],
    )
    @pytest.mark.parametrize(
        "invalid_sha, expected_error",
        [
            ("A" * 64, IntegrityError),  # uppercase hex fails the CHECK
            ("a" * 63, IntegrityError),  # too short fails the CHECK
            ("a" * 65, DataError),  # exceeds VARCHAR(64) before the CHECK
            ("z" * 64, IntegrityError),  # non-hex characters fail the CHECK
            ("", IntegrityError),  # empty fails the CHECK
        ],
    )
    async def test_invalid_hash_format_rejected(
        self,
        pg_session: AsyncSession,
        hash_field: str,
        invalid_sha: str,
        expected_error: type[Exception],
    ) -> None:
        artifact = await _create_source_chain(pg_session)
        pg_session.add(TranslationRun(**_run_fields(artifact, **{hash_field: invalid_sha})))
        with pytest.raises(expected_error):
            await pg_session.commit()
        await pg_session.rollback()

    async def test_invalid_source_extraction_fk_rejected(self, pg_session: AsyncSession) -> None:
        artifact = await _create_source_chain(pg_session)
        pg_session.add(TranslationRun(**_run_fields(artifact, source_extraction_id=999999)))
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()

    async def test_deleting_referenced_artifact_restricted(self, pg_session: AsyncSession) -> None:
        artifact = await _create_source_chain(pg_session)
        pg_session.add(TranslationRun(**_run_fields(artifact)))
        await pg_session.commit()

        await pg_session.delete(artifact)
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()

    async def test_duplicate_active_run_rejected(self, pg_session: AsyncSession) -> None:
        artifact = await _create_source_chain(pg_session)
        pg_session.add(TranslationRun(**_run_fields(artifact)))
        await pg_session.commit()

        pg_session.add(TranslationRun(**_run_fields(artifact)))
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()

    async def test_processing_run_blocks_duplicate_enqueue(self, pg_session: AsyncSession) -> None:
        artifact = await _create_source_chain(pg_session)
        first = TranslationRun(**_run_fields(artifact, status="processing"))
        pg_session.add(first)
        await pg_session.commit()

        pg_session.add(TranslationRun(**_run_fields(artifact)))
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()

    async def test_terminal_run_does_not_block_rerun(self, pg_session: AsyncSession) -> None:
        artifact = await _create_source_chain(pg_session)
        pg_session.add(TranslationRun(**_run_fields(artifact, status="completed")))
        await pg_session.commit()

        # Historical re-run (§8.2.2): the partial index no longer covers the
        # terminal run, so the identical key inserts a new row.
        pg_session.add(TranslationRun(**_run_fields(artifact)))
        await pg_session.commit()

        rows = (await pg_session.execute(text("SELECT id FROM translation_runs"))).scalars().all()
        assert len(rows) == 2

    async def test_different_params_hash_not_deduped(self, pg_session: AsyncSession) -> None:
        artifact = await _create_source_chain(pg_session)
        pg_session.add(TranslationRun(**_run_fields(artifact)))
        pg_session.add(TranslationRun(**_run_fields(artifact, provider_params_sha256="9" * 64)))
        await pg_session.commit()

        rows = (await pg_session.execute(text("SELECT id FROM translation_runs"))).scalars().all()
        assert len(rows) == 2

    async def test_different_model_not_deduped(self, pg_session: AsyncSession) -> None:
        artifact = await _create_source_chain(pg_session)
        pg_session.add(TranslationRun(**_run_fields(artifact)))
        pg_session.add(TranslationRun(**_run_fields(artifact, model_name="gpt-4o")))
        await pg_session.commit()

        rows = (await pg_session.execute(text("SELECT id FROM translation_runs"))).scalars().all()
        assert len(rows) == 2

    async def test_jsonb_unicode_roundtrip(self, pg_session: AsyncSession) -> None:
        artifact = await _create_source_chain(pg_session)
        glossary = [
            {
                "source_term": "embedding",
                "target_term": "эмбеддинг",
                "description": "keep untranslated — \u4f8b",
                "case_sensitive": True,
            }
        ]
        params = {"temperature": 0.2, "prompt_template_version": "1.0.0"}
        run = TranslationRun(**_run_fields(artifact, glossary=glossary, provider_params=params))
        pg_session.add(run)
        await pg_session.commit()

        fetched = await pg_session.get(TranslationRun, run.id)
        assert fetched is not None
        assert fetched.glossary == glossary
        assert fetched.provider_params == params


class TestTranslatedSegmentModel:
    async def test_insert_and_retrieve(self, pg_session: AsyncSession) -> None:
        artifact = await _create_source_chain(pg_session)
        run = TranslationRun(**_run_fields(artifact))
        pg_session.add(run)
        await pg_session.commit()

        segment = TranslatedSegment(**_segment_fields(run))
        pg_session.add(segment)
        await pg_session.commit()

        fetched = await pg_session.get(TranslatedSegment, segment.id)
        assert fetched is not None
        assert fetched.run_id == run.id
        assert fetched.paragraph_id == "e" * 64
        assert fetched.section_position == 0
        assert fetched.kind == "paragraph"
        assert fetched.paragraph_index == 0
        assert fetched.source_text == "Hello world"
        assert fetched.source_spans == [{"page_number": 1, "start_offset": 0, "end_offset": 11}]
        assert fetched.section_id == "sec-000-abcdef12"
        assert fetched.translated_text == "Привет, мир"
        assert fetched.preservation_flags == {"numbers": True, "citations": True}
        assert fetched.warnings == []
        assert fetched.created_at is not None and fetched.created_at.tzinfo is not None

    async def test_heading_segment_with_index_minus_one(self, pg_session: AsyncSession) -> None:
        artifact = await _create_source_chain(pg_session)
        run = TranslationRun(**_run_fields(artifact))
        pg_session.add(run)
        await pg_session.commit()

        heading = TranslatedSegment(
            **_segment_fields(
                run,
                paragraph_id="1" * 64,
                kind="heading",
                paragraph_index=-1,
                source_text="Methods",
                translated_text="Методы",
            )
        )
        pg_session.add(heading)
        await pg_session.commit()

        fetched = await pg_session.get(TranslatedSegment, heading.id)
        assert fetched is not None
        assert fetched.kind == "heading"
        assert fetched.paragraph_index == -1

    @pytest.mark.parametrize(
        "kind, paragraph_index",
        [
            ("heading", 0),  # heading must be -1
            ("heading", 5),  # heading must be -1
            ("paragraph", -1),  # paragraphs must be >= 0
            ("heading", -2),  # below the minimum
            ("paragraph", -2),  # below the minimum
            ("subheading", -1),  # unknown kind
            ("SubHeading", 0),  # unknown kind, wrong case
        ],
    )
    async def test_kind_index_incoherence_rejected(
        self, pg_session: AsyncSession, kind: str, paragraph_index: int
    ) -> None:
        artifact = await _create_source_chain(pg_session)
        run = TranslationRun(**_run_fields(artifact))
        pg_session.add(run)
        await pg_session.commit()

        pg_session.add(
            TranslatedSegment(**_segment_fields(run, kind=kind, paragraph_index=paragraph_index))
        )
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()

    @pytest.mark.parametrize(
        "invalid_id, expected_error",
        [
            ("E" * 64, IntegrityError),  # uppercase hex fails the CHECK
            ("e" * 63, IntegrityError),  # too short fails the CHECK
            ("e" * 65, DataError),  # exceeds VARCHAR(64) before the CHECK
            ("z" * 64, IntegrityError),  # non-hex characters fail the CHECK
            ("", IntegrityError),  # empty fails the CHECK
        ],
    )
    async def test_invalid_paragraph_id_rejected(
        self, pg_session: AsyncSession, invalid_id: str, expected_error: type[Exception]
    ) -> None:
        artifact = await _create_source_chain(pg_session)
        run = TranslationRun(**_run_fields(artifact))
        pg_session.add(run)
        await pg_session.commit()

        pg_session.add(TranslatedSegment(**_segment_fields(run, paragraph_id=invalid_id)))
        with pytest.raises(expected_error):
            await pg_session.commit()
        await pg_session.rollback()

    async def test_negative_section_position_rejected(self, pg_session: AsyncSession) -> None:
        artifact = await _create_source_chain(pg_session)
        run = TranslationRun(**_run_fields(artifact))
        pg_session.add(run)
        await pg_session.commit()

        pg_session.add(TranslatedSegment(**_segment_fields(run, section_position=-1)))
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()

    async def test_duplicate_position_within_run_rejected(self, pg_session: AsyncSession) -> None:
        artifact = await _create_source_chain(pg_session)
        run = TranslationRun(**_run_fields(artifact))
        pg_session.add(run)
        await pg_session.commit()

        pg_session.add(TranslatedSegment(**_segment_fields(run)))
        await pg_session.commit()

        # Same (run_id, section_position, paragraph_index), different identity key.
        pg_session.add(TranslatedSegment(**_segment_fields(run, paragraph_id="1" * 64)))
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()

    async def test_same_position_in_different_runs_allowed(self, pg_session: AsyncSession) -> None:
        artifact = await _create_source_chain(pg_session)
        first = TranslationRun(**_run_fields(artifact))
        second = TranslationRun(**_run_fields(artifact, provider_params_sha256="9" * 64))
        pg_session.add_all([first, second])
        await pg_session.commit()

        pg_session.add(TranslatedSegment(**_segment_fields(first)))
        pg_session.add(TranslatedSegment(**_segment_fields(second)))
        await pg_session.commit()

        rows = (
            (await pg_session.execute(text("SELECT id FROM translated_segments"))).scalars().all()
        )
        assert len(rows) == 2

    async def test_duplicate_paragraph_id_within_run_rejected(
        self, pg_session: AsyncSession
    ) -> None:
        artifact = await _create_source_chain(pg_session)
        run = TranslationRun(**_run_fields(artifact))
        pg_session.add(run)
        await pg_session.commit()

        pg_session.add(TranslatedSegment(**_segment_fields(run)))
        await pg_session.commit()

        # Same identity key at a different position: uq_..._paragraph_id blocks it.
        pg_session.add(TranslatedSegment(**_segment_fields(run, paragraph_index=1)))
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()

    async def test_same_paragraph_id_across_runs_allowed(self, pg_session: AsyncSession) -> None:
        artifact = await _create_source_chain(pg_session)
        first = TranslationRun(**_run_fields(artifact))
        second = TranslationRun(**_run_fields(artifact, model_name="gpt-4o"))
        pg_session.add_all([first, second])
        await pg_session.commit()

        # Re-running translation reproduces the same positional keys (§4.2).
        pg_session.add(TranslatedSegment(**_segment_fields(first)))
        pg_session.add(TranslatedSegment(**_segment_fields(second)))
        await pg_session.commit()

        rows = (
            (await pg_session.execute(text("SELECT id FROM translated_segments"))).scalars().all()
        )
        assert len(rows) == 2

    async def test_invalid_run_fk_rejected(self, pg_session: AsyncSession) -> None:
        artifact = await _create_source_chain(pg_session)
        run = TranslationRun(**_run_fields(artifact))
        pg_session.add(run)
        await pg_session.commit()

        pg_session.add(TranslatedSegment(**_segment_fields(run, run_id=999999)))
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()

    async def test_deleting_run_with_segments_restricted(self, pg_session: AsyncSession) -> None:
        artifact = await _create_source_chain(pg_session)
        run = TranslationRun(**_run_fields(artifact))
        pg_session.add(run)
        await pg_session.commit()
        pg_session.add(TranslatedSegment(**_segment_fields(run)))
        await pg_session.commit()

        await pg_session.delete(run)
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()
