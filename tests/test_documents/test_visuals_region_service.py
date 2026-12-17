"""PostgreSQL integration tests for RegionExtractionService (Task 07.4-V3).

Runs the full V3 pipeline — synthetic vector PDF → geometric detection →
PDFium region rendering → content-addressed storage → ``visual_extraction_runs``
/ ``visual_assets`` persistence — against the dedicated migrated test database
(``pg_session``) with a temporary local storage root. All PDFs are synthetic
fixtures with known geometry.
"""

import hashlib
from io import BytesIO
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.documents.models import Document, ExtractionResult
from researchos.documents.storage import LocalStorageAdapter
from researchos.documents.visuals.exceptions import VisualExtractionFailedError
from researchos.documents.visuals.limits import RegionExtractionLimits
from researchos.documents.visuals.models import (
    VisualAssetMethod,
    VisualAssetType,
    VisualExtractionRunStatus,
)
from researchos.documents.visuals.region_service import (
    WARNING_RUN_STATS,
    RegionExtractionService,
)
from researchos.documents.visuals.repository import (
    VisualAssetRepository,
    VisualExtractionRunRepository,
)
from researchos.documents.visuals.service import VisualExtractionService
from researchos.papers.models import Paper

from .visuals_fixtures import build_pdf, flate_rgb_xobject
from .visuals_region_fixtures import VectorPageSpec, build_vector_pdf, fill_rect, stroke_rect


async def _create_anchor(
    pg_session: AsyncSession, pdf_bytes: bytes, storage: LocalStorageAdapter
) -> tuple[Document, ExtractionResult]:
    """Persist the PDF into storage and build the paper→document→extraction chain."""
    checksum = hashlib.sha256(pdf_bytes).hexdigest()
    storage.save(checksum, BytesIO(pdf_bytes))
    paper = Paper(source="openalex", external_id="VSREG", title="Region service paper")
    pg_session.add(paper)
    await pg_session.commit()
    document = Document(
        paper_id=paper.id,
        original_filename="paper.pdf",
        mime_type="application/pdf",
        file_size_bytes=len(pdf_bytes),
        sha256_checksum=checksum,
        storage_key=f"sha256/{checksum[:2]}/{checksum}.pdf",
    )
    pg_session.add(document)
    await pg_session.commit()
    result = ExtractionResult(
        document_id=document.id,
        parser_name="pypdf",
        parser_version="7.3.1",
        page_count=1,
        extracted_metadata={},
        pages=[{"page_number": 1, "text": "Hello"}],
        warnings=[],
    )
    pg_session.add(result)
    await pg_session.commit()
    return document, result


def _storage(tmp_path: Path) -> LocalStorageAdapter:
    return LocalStorageAdapter(tmp_path / "region-store")


def _two_region_pdf() -> bytes:
    return build_vector_pdf(
        [VectorPageSpec(content=fill_rect(100, 500, 100, 100) + stroke_rect(350, 200, 120, 80))]
    )


class TestFullRegionRun:
    async def test_run_persists_regions_with_provenance(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        pdf = _two_region_pdf()
        storage = _storage(tmp_path)
        document, extraction = await _create_anchor(pg_session, pdf, storage)
        service = RegionExtractionService(pg_session, storage)

        outcome = await service.run_region_extraction(document.id, extraction.id)
        assert outcome.created is True
        assert outcome.asset_count == 2
        assert outcome.candidates_found == 2
        assert outcome.render_failures == 0

        run = await VisualExtractionRunRepository(pg_session).get_by_id(outcome.run_id)
        assert run is not None
        assert run.status == VisualExtractionRunStatus.COMPLETED.value
        assert run.extractor_name == "pdfplumber-regions"
        # The frozen engine-params snapshot records the full recipe.
        assert run.engine_params["limits"]["render_dpi"] == 150
        assert run.engine_params["renderer"]["name"] == "pypdfium2"
        assert run.engine_params["detector"]["version"] == "0.3.0"
        # The run records the candidate/render funnel counts.
        stats_entries = [
            warning for warning in run.warnings if warning["code"] == WARNING_RUN_STATS
        ]
        assert len(stats_entries) == 1
        assert stats_entries[0]["candidates_found"] == 2
        assert stats_entries[0]["regions_rendered"] == 2
        assert stats_entries[0]["render_failures"] == 0

        assets, total = await VisualAssetRepository(pg_session).list_for_run(outcome.run_id)
        assert total == 2
        assert [(a.page_number, a.ordinal) for a in assets] == [(1, 0), (1, 1)]
        for asset in assets:
            assert asset.method == VisualAssetMethod.RENDERED_REGION.value
            # No classifier exists: the honest unknown state, never fabricated.
            assert asset.asset_type == VisualAssetType.UNKNOWN.value
            assert asset.mime_type == "image/png"
            assert asset.storage_key.endswith(".png")
            assert asset.bbox is not None and len(asset.bbox) == 4
            assert asset.page_rotation == 0
            assert asset.pixel_width is not None and asset.pixel_height is not None

        # The stored rect region keeps its known geometry (top-left origin,
        # MediaBox-absolute points, tolerance for the 2-decimal rounding).
        first = assets[0]
        assert first.bbox == pytest.approx([100.0, 192.0, 200.0, 292.0], abs=0.01)

    async def test_stored_png_is_checksum_verified(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        pdf = _two_region_pdf()
        storage = _storage(tmp_path)
        document, extraction = await _create_anchor(pg_session, pdf, storage)
        service = RegionExtractionService(pg_session, storage)
        outcome = await service.run_region_extraction(document.id, extraction.id)

        assets, _ = await VisualAssetRepository(pg_session).list_for_run(outcome.run_id)
        row = assets[0]
        with storage.open_read(row.content_sha256, extension="png") as stream:
            content = stream.read()
        assert hashlib.sha256(content).hexdigest() == row.content_sha256
        assert len(content) == row.file_size_bytes


class TestRerunSemantics:
    async def test_rerun_appends_new_run_with_identical_bytes(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        pdf = _two_region_pdf()
        storage = _storage(tmp_path)
        document, extraction = await _create_anchor(pg_session, pdf, storage)
        service = RegionExtractionService(pg_session, storage)

        first = await service.run_region_extraction(document.id, extraction.id)
        second = await service.run_region_extraction(document.id, extraction.id)
        assert second.created is True
        assert second.run_id != first.run_id

        assets_repo = VisualAssetRepository(pg_session)
        assert await assets_repo.count_for_run(first.run_id) == 2
        assert await assets_repo.count_for_run(second.run_id) == 2
        # Deterministic rendering: identical bytes map to the same objects.
        first_assets, _ = await assets_repo.list_for_run(first.run_id)
        second_assets, _ = await assets_repo.list_for_run(second.run_id)
        assert {a.content_sha256 for a in first_assets} == {a.content_sha256 for a in second_assets}


class TestPartialFailures:
    async def test_render_failure_does_not_fail_run(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        pdf = _two_region_pdf()
        storage = _storage(tmp_path)
        document, extraction = await _create_anchor(pg_session, pdf, storage)
        # A tiny side limit makes every region exceed the render bounds: all
        # regions fail, but the run still completes with zero assets.
        limits = RegionExtractionLimits(max_side_px=50)
        service = RegionExtractionService(pg_session, storage, limits=limits)

        outcome = await service.run_region_extraction(document.id, extraction.id)
        assert outcome.asset_count == 0
        assert outcome.render_failures == 2
        codes = {warning["code"] for warning in outcome.warnings}
        assert "region_render_limits_exceeded" in codes

        run = await VisualExtractionRunRepository(pg_session).get_by_id(outcome.run_id)
        assert run is not None
        assert run.status == VisualExtractionRunStatus.COMPLETED.value


class TestFatalFailures:
    async def test_missing_stored_object_fails_run(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        storage = _storage(tmp_path)
        document, extraction = await _create_anchor(pg_session, b"placeholder", storage)
        document.sha256_checksum = "e" * 64
        document.storage_key = f"sha256/ee/{'e' * 64}.pdf"
        await pg_session.commit()
        service = RegionExtractionService(pg_session, storage)

        with pytest.raises(VisualExtractionFailedError) as exc_info:
            await service.run_region_extraction(document.id, extraction.id)
        assert exc_info.value.error_code == "storage_object_missing"

        runs = await VisualExtractionRunRepository(pg_session).list_for_document(document.id)
        assert len(runs) == 1
        assert runs[0].status == VisualExtractionRunStatus.FAILED.value
        assert runs[0].processing_token is None


class TestV2Coexistence:
    async def test_v2_embedded_extraction_still_works_alongside_v3(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        # A PDF with an embedded image: V2 extracts it; V3 must skip the
        # image geometry (already covered) and complete without duplication.
        pdf = build_pdf([flate_rgb_xobject("Im0", 8, 8, (255, 0, 0))], [["Im0"]])
        storage = _storage(tmp_path)
        document, extraction = await _create_anchor(pg_session, pdf, storage)

        v2_outcome = await VisualExtractionService(pg_session, storage).run_extraction(
            document.id, extraction.id
        )
        assert v2_outcome.asset_count == 1

        v3_outcome = await RegionExtractionService(pg_session, storage).run_region_extraction(
            document.id, extraction.id
        )
        assert v3_outcome.asset_count == 0
        codes = {warning["code"] for warning in v3_outcome.warnings}
        assert "embedded_image_region_skipped" in codes

        v2_assets, _ = await VisualAssetRepository(pg_session).list_for_run(v2_outcome.run_id)
        assert v2_assets[0].method == VisualAssetMethod.EMBEDDED_RASTER.value
        v3_run = await VisualExtractionRunRepository(pg_session).get_by_id(v3_outcome.run_id)
        assert v3_run is not None
        assert v3_run.status == VisualExtractionRunStatus.COMPLETED.value
