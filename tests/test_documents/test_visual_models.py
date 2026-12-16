"""Unit and PostgreSQL tests for the Visual Assets ORM models (Task 07.4-V1).

The unit half guards the declarative metadata of
``visual_extraction_runs``/``visual_assets`` (columns, CHECK constraints,
unique constraints and the partial dedupe index definition); the
PostgreSQL half enforces the same contract at the database level on the
dedicated migrated test database, mirroring
``tests/test_documents/test_translation_models.py``.
"""

from datetime import datetime, timezone

import pytest
from sqlalchemy import CheckConstraint, UniqueConstraint
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.core.database import Base
from researchos.documents.models import Document, ExtractionResult
from researchos.documents.visuals.models import (
    AssetTypeSource,
    CaptionKind,
    CaptionPosition,
    VisualAsset,
    VisualAssetMethod,
    VisualAssetType,
    VisualExtractionRun,
    VisualExtractionRunStatus,
)
from researchos.papers.models import Paper

_SHA_A = "a" * 64
_SHA_B = "b" * 64
_SHA_C = "c" * 64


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


class TestVisualMetadata:
    def test_metadata_contains_both_tables(self) -> None:
        tables = Base.metadata.tables
        assert "visual_extraction_runs" in tables
        assert "visual_assets" in tables
        assert VisualExtractionRun.__tablename__ == "visual_extraction_runs"
        assert VisualAsset.__tablename__ == "visual_assets"

    def test_visual_extraction_run_columns(self) -> None:
        columns = set(VisualExtractionRun.__table__.columns.keys())
        assert {
            "id",
            "document_id",
            "source_extraction_id",
            "extractor_name",
            "extractor_version",
            "engine_params",
            "engine_params_sha256",
            "input_sha256",
            "status",
            "attempts",
            "error_code",
            "error_message",
            "processing_token",
            "lease_expires_at",
            "page_count",
            "asset_count",
            "completed_at",
            "warnings",
            "created_at",
            "updated_at",
        } == columns

    def test_visual_asset_columns(self) -> None:
        columns = set(VisualAsset.__table__.columns.keys())
        assert {
            "id",
            "run_id",
            "page_number",
            "ordinal",
            "method",
            "asset_type",
            "type_source",
            "type_confidence",
            "bbox",
            "page_rotation",
            "pixel_width",
            "pixel_height",
            "mime_type",
            "file_size_bytes",
            "content_sha256",
            "storage_key",
            "source_xref",
            "caption_text",
            "caption_number",
            "caption_kind",
            "caption_confidence",
            "caption_position",
            "caption_provenance",
            "group_key",
            "ambiguity_flags",
            "warnings",
            "created_at",
        } == columns
        # Immutable artifact: no ``updated_at`` column exists at all.
        assert "updated_at" not in columns

    def test_visual_extraction_run_check_constraints(self) -> None:
        assert {
            "ck_visual_extraction_runs_engine_params_sha256_format",
            "ck_visual_extraction_runs_input_sha256_format",
            "ck_visual_extraction_runs_status_supported",
            "ck_visual_extraction_runs_attempts_nonnegative",
            "ck_visual_extraction_runs_page_count_nonnegative",
            "ck_visual_extraction_runs_asset_count_nonnegative",
            "ck_visual_extraction_runs_completed_at",
        } <= _check_names("visual_extraction_runs")

    def test_visual_asset_check_constraints(self) -> None:
        assert {
            "ck_visual_assets_page_number_min",
            "ck_visual_assets_ordinal_nonnegative",
            "ck_visual_assets_method_supported",
            "ck_visual_assets_asset_type_supported",
            "ck_visual_assets_type_source_supported",
            "ck_visual_assets_type_confidence_range",
            "ck_visual_assets_content_sha256_format",
            "ck_visual_assets_file_size_positive",
            "ck_visual_assets_page_rotation_supported",
            "ck_visual_assets_caption_kind_supported",
            "ck_visual_assets_caption_position_supported",
            "ck_visual_assets_caption_number_positive",
            "ck_visual_assets_caption_confidence_range",
        } <= _check_names("visual_assets")

    def test_visual_asset_unique_constraints(self) -> None:
        assert "uq_visual_assets_placement" in _unique_names("visual_assets")
        # No uniqueness on content_sha256: identical bytes may legitimately
        # map to different objects/contexts (§4.2).
        assert not any("content" in name for name in _unique_names("visual_assets"))

    def test_active_dedupe_partial_unique_index(self) -> None:
        dedupe_index = next(
            index
            for index in Base.metadata.tables["visual_extraction_runs"].indexes
            if index.name == "uq_visual_runs_active_dedupe"
        )
        assert dedupe_index.unique is True
        assert [column.name for column in dedupe_index.columns] == [
            "document_id",
            "source_extraction_id",
            "extractor_name",
            "extractor_version",
            "input_sha256",
            "engine_params_sha256",
        ]
        # The predicate covers exactly the two non-terminal statuses.
        where = str(dedupe_index.dialect_options["postgresql"]["where"])
        assert "'pending'" in where
        assert "'processing'" in where

    def test_foreign_keys_are_restrict(self) -> None:
        for table in (VisualExtractionRun.__table__, VisualAsset.__table__):
            for foreign_key in table.foreign_keys:
                assert foreign_key.ondelete.upper() == "RESTRICT"

    def test_enum_values_match_check_lists(self) -> None:
        assert [member.value for member in VisualExtractionRunStatus] == [
            "pending",
            "processing",
            "completed",
            "failed",
        ]
        assert [member.value for member in VisualAssetMethod] == [
            "embedded_raster",
            "rendered_region",
        ]
        # The asset-type CHECK keeps the full §4.2 vocabulary (documented
        # forward-compatibility decision); the V1-justified subset is
        # figure/table/unknown.
        assert [member.value for member in VisualAssetType] == [
            "figure",
            "plot",
            "chart",
            "diagram",
            "photograph",
            "table",
            "equation_image",
            "unknown",
        ]
        assert set(VisualAssetType.__members__) >= {"FIGURE", "TABLE", "UNKNOWN"}
        assert [member.value for member in AssetTypeSource] == [
            "default",
            "caption_label",
            "heuristic",
            "manual",
        ]
        assert [member.value for member in CaptionKind] == ["figure", "table"]
        assert [member.value for member in CaptionPosition] == ["above", "below", "unknown"]


async def _create_run_anchor(pg_session: AsyncSession) -> tuple[Document, ExtractionResult]:
    """Build a committed paper → document → extraction chain."""
    paper = Paper(source="openalex", external_id="V1", title="Visual Paper")
    pg_session.add(paper)
    await pg_session.commit()
    document = Document(
        paper_id=paper.id,
        original_filename="paper.pdf",
        mime_type="application/pdf",
        file_size_bytes=1234,
        sha256_checksum=_SHA_A,
        storage_key=f"sha256/{_SHA_A[:2]}/{_SHA_A}.pdf",
    )
    pg_session.add(document)
    await pg_session.commit()
    result = ExtractionResult(
        document_id=document.id,
        parser_name="pypdf",
        parser_version="0.0.1",
        page_count=2,
        extracted_metadata={},
        pages=[{"page_number": 1, "text": "Hello"}, {"page_number": 2, "text": "World"}],
        warnings=[],
    )
    pg_session.add(result)
    await pg_session.commit()
    return document, result


def _run_row(document_id: int, source_extraction_id: int, **overrides: object) -> dict[str, object]:
    """One pending run row with overridable fields.

    Takes plain ids (not ORM instances) so callers can build rows even after
    a session rollback expired the anchor objects' attributes.
    """
    row: dict[str, object] = {
        "document_id": document_id,
        "source_extraction_id": source_extraction_id,
        "extractor_name": "pypdf-embedded",
        "extractor_version": "0.1.0",
        "input_sha256": _SHA_A,
        "engine_params_sha256": _SHA_B,
        "engine_params": {"min_side_px": 32},
        "status": VisualExtractionRunStatus.PENDING.value,
        "page_count": 2,
    }
    row.update(overrides)
    return row


def _asset_row(run_id: int, **overrides: object) -> dict[str, object]:
    """One honest V1 asset row with overridable fields."""
    row: dict[str, object] = {
        "run_id": run_id,
        "page_number": 1,
        "ordinal": 0,
        "method": VisualAssetMethod.EMBEDDED_RASTER.value,
        "asset_type": VisualAssetType.UNKNOWN.value,
        "type_source": AssetTypeSource.DEFAULT.value,
        "mime_type": "image/png",
        "file_size_bytes": 2048,
        "content_sha256": _SHA_C,
        "storage_key": f"sha256/{_SHA_C[:2]}/{_SHA_C}.png",
        "bbox": None,
        "ambiguity_flags": [],
        "warnings": [],
    }
    row.update(overrides)
    return row


class TestVisualModelsAgainstPostgres:
    async def test_insert_and_defaults(self, pg_session: AsyncSession) -> None:
        document, result = await _create_run_anchor(pg_session)
        run = VisualExtractionRun(**_run_row(document.id, result.id))
        pg_session.add(run)
        await pg_session.commit()
        assert run.id is not None
        assert run.status == "pending"
        assert run.attempts == 0
        assert run.asset_count == 0
        assert run.completed_at is None
        assert run.created_at is not None

        asset = VisualAsset(**_asset_row(run.id))
        pg_session.add(asset)
        await pg_session.commit()
        assert asset.id is not None
        assert asset.bbox is None
        assert asset.ambiguity_flags == []
        assert asset.created_at is not None

    @pytest.mark.parametrize("status", ["queued", "done", "PROCESSING", ""])
    async def test_invalid_run_status_rejected(self, pg_session: AsyncSession, status: str) -> None:
        document, result = await _create_run_anchor(pg_session)
        pg_session.add(VisualExtractionRun(**_run_row(document.id, result.id, status=status)))
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()

    @pytest.mark.parametrize(
        "column,value",
        [
            ("page_number", 0),
            ("ordinal", -1),
            ("page_rotation", 45),
            ("type_confidence", 1.5),
            ("type_confidence", -0.1),
            ("caption_confidence", 2.0),
            ("caption_kind", "chart"),
            ("caption_position", "inside"),
            ("caption_number", 0),
            ("file_size_bytes", 0),
            ("method", "vector_trace"),
            ("asset_type", "photo"),
            ("type_source", "guess"),
            ("content_sha256", "A" * 64),
            ("content_sha256", "z" * 64),
        ],
    )
    async def test_invalid_asset_values_rejected(
        self, pg_session: AsyncSession, column: str, value: object
    ) -> None:
        document, result = await _create_run_anchor(pg_session)
        run = VisualExtractionRun(**_run_row(document.id, result.id))
        pg_session.add(run)
        await pg_session.commit()
        pg_session.add(VisualAsset(**_asset_row(run.id, **{column: value})))
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()

    @pytest.mark.parametrize(
        "column,value",
        [
            ("input_sha256", "z" * 64),
            ("engine_params_sha256", "short"),
            ("page_count", -1),
        ],
    )
    async def test_invalid_run_values_rejected(
        self, pg_session: AsyncSession, column: str, value: object
    ) -> None:
        document, result = await _create_run_anchor(pg_session)
        pg_session.add(VisualExtractionRun(**_run_row(document.id, result.id, **{column: value})))
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()

    async def test_completed_at_invariant(self, pg_session: AsyncSession) -> None:
        document, result = await _create_run_anchor(pg_session)
        # Ids are captured up front: a rollback expires the ORM anchors.
        document_id, extraction_id = document.id, result.id
        # completed without completed_at is rejected by
        # ck_visual_extraction_runs_completed_at.
        pg_session.add(
            VisualExtractionRun(**_run_row(document_id, extraction_id, status="completed"))
        )
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()

        # ... and a completed_at on a non-completed run is rejected too.
        pg_session.add(
            VisualExtractionRun(
                **_run_row(
                    document_id,
                    extraction_id,
                    completed_at=datetime.now(timezone.utc),
                )
            )
        )
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()

    async def test_duplicate_placement_rejected(self, pg_session: AsyncSession) -> None:
        document, result = await _create_run_anchor(pg_session)
        run = VisualExtractionRun(**_run_row(document.id, result.id))
        pg_session.add(run)
        await pg_session.commit()
        pg_session.add(VisualAsset(**_asset_row(run.id)))
        await pg_session.commit()
        pg_session.add(VisualAsset(**_asset_row(run.id, ordinal=0)))
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()

    async def test_duplicate_content_within_run_allowed(self, pg_session: AsyncSession) -> None:
        # §4.2: identical bytes may appear twice on one page — no uniqueness
        # on content_sha256 within a run.
        document, result = await _create_run_anchor(pg_session)
        run = VisualExtractionRun(**_run_row(document.id, result.id))
        pg_session.add(run)
        await pg_session.commit()
        pg_session.add(VisualAsset(**_asset_row(run.id, ordinal=0)))
        pg_session.add(VisualAsset(**_asset_row(run.id, ordinal=1)))
        await pg_session.commit()

    async def test_duplicate_active_run_rejected(self, pg_session: AsyncSession) -> None:
        document, result = await _create_run_anchor(pg_session)
        pg_session.add(VisualExtractionRun(**_run_row(document.id, result.id)))
        await pg_session.commit()
        pg_session.add(VisualExtractionRun(**_run_row(document.id, result.id)))
        with pytest.raises(IntegrityError):
            await pg_session.commit()
        await pg_session.rollback()

    async def test_terminal_run_does_not_block_rerun(self, pg_session: AsyncSession) -> None:
        document, result = await _create_run_anchor(pg_session)
        first = VisualExtractionRun(
            **_run_row(
                document.id,
                result.id,
                status="completed",
                completed_at=datetime.now(timezone.utc),
                asset_count=3,
            )
        )
        pg_session.add(first)
        await pg_session.commit()
        # Terminal runs are never reused: the identical key may reappear.
        pg_session.add(VisualExtractionRun(**_run_row(document.id, result.id)))
        await pg_session.commit()

    async def test_deleting_referenced_document_restricted(self, pg_session: AsyncSession) -> None:
        document, result = await _create_run_anchor(pg_session)
        run = VisualExtractionRun(**_run_row(document.id, result.id))
        pg_session.add(run)
        await pg_session.commit()
        with pytest.raises(IntegrityError):
            await pg_session.delete(document)
            await pg_session.commit()
        await pg_session.rollback()
