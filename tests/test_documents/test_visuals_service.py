"""PostgreSQL integration tests for VisualExtractionService (Task 07.4-V2).

Runs the full pipeline — synthetic PDF → discovery → normalization →
content-addressed storage → ``visual_extraction_runs``/``visual_assets``
persistence — against the dedicated migrated test database (``pg_session``)
with a temporary local storage root. All PDFs are synthetic fixtures.
"""

import hashlib
import json
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.documents.models import Document, ExtractionResult
from researchos.documents.storage import LocalStorageAdapter
from researchos.documents.structuring.serialization import compute_input_sha256
from researchos.documents.structuring.service import pages_from_extraction
from researchos.documents.visuals.exceptions import (
    VisualExtractionFailedError,
    VisualRunConflictError,
    VisualSourceExtractionMismatchError,
)
from researchos.documents.visuals.limits import ExtractionLimits
from researchos.documents.visuals.models import (
    VisualAssetMethod,
    VisualAssetType,
    VisualExtractionRunStatus,
)
from researchos.documents.visuals.repository import (
    VisualAssetRepository,
    VisualExtractionRunInput,
    VisualExtractionRunRepository,
)
from researchos.documents.visuals.service import (
    WARNING_ASSET_LIMIT_REACHED,
    VisualExtractionService,
)
from researchos.papers.models import Paper

from .visuals_fixtures import (
    XObjectSpec,
    build_pdf,
    flate_rgb_xobject,
    jpeg_xobject,
)


async def _create_anchor(
    pg_session: AsyncSession, pdf_bytes: bytes, storage: LocalStorageAdapter
) -> tuple[Document, ExtractionResult]:
    """Persist the PDF into storage and build the paper→document→extraction chain."""
    checksum = hashlib.sha256(pdf_bytes).hexdigest()
    storage.save(checksum, BytesIO(pdf_bytes))
    paper = Paper(source="openalex", external_id="VSVC", title="Visual service paper")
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
        page_count=2,
        extracted_metadata={},
        pages=[
            {"page_number": 1, "text": "Hello"},
            {"page_number": 2, "text": "World"},
        ],
        warnings=[],
    )
    pg_session.add(result)
    await pg_session.commit()
    return document, result


def _storage(tmp_path: Path) -> LocalStorageAdapter:
    return LocalStorageAdapter(tmp_path / "visual-store")


class TestFullRun:
    async def test_run_persists_assets_with_provenance(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        pdf = build_pdf(
            [
                flate_rgb_xobject("Im0", 8, 8, (255, 0, 0)),
                jpeg_xobject("Im1", 12, 12, (0, 0, 255)),
            ],
            [["Im0"], ["Im1"]],
        )
        storage = _storage(tmp_path)
        document, extraction = await _create_anchor(pg_session, pdf, storage)
        service = VisualExtractionService(pg_session, storage)

        outcome = await service.run_extraction(document.id, extraction.id)
        assert outcome.created is True
        assert outcome.asset_count == 2
        # Every page carries the full resource dictionary, so images drawn on
        # the *other* page are reported as non-displayed there.
        assert {warning["code"] for warning in outcome.warnings} == {"non_displayed_images_skipped"}

        run = await VisualExtractionRunRepository(pg_session).get_by_id(outcome.run_id)
        assert run is not None
        assert run.status == VisualExtractionRunStatus.COMPLETED.value
        assert run.attempts == 1
        assert run.asset_count == 2
        assert run.completed_at is not None
        assert run.error_code is None
        assert run.extractor_name == "pypdf-embedded"
        # The frozen engine-params snapshot records the exact limits used.
        assert run.engine_params["max_assets_per_run"] == 500

        assets, total = await VisualAssetRepository(pg_session).list_for_run(outcome.run_id)
        assert total == 2
        assert [(a.page_number, a.ordinal) for a in assets] == [(1, 0), (2, 0)]
        for asset in assets:
            assert asset.method == VisualAssetMethod.EMBEDDED_RASTER.value
            assert asset.asset_type == VisualAssetType.UNKNOWN.value
            assert asset.mime_type == "image/png"
            assert asset.storage_key.endswith(".png")
            assert asset.source_xref is not None
            assert asset.bbox is None  # placement is unknown: never fabricated
            assert asset.pixel_width is not None and asset.pixel_height is not None

    async def test_stored_bytes_are_readable_and_checksum_verified(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        pdf = build_pdf([jpeg_xobject("Im0", 16, 16)], [["Im0"]])
        storage = _storage(tmp_path)
        document, extraction = await _create_anchor(pg_session, pdf, storage)
        service = VisualExtractionService(pg_session, storage)
        outcome = await service.run_extraction(document.id, extraction.id)

        assets, _ = await VisualAssetRepository(pg_session).list_for_run(outcome.run_id)
        assert len(assets) == 1
        row = assets[0]
        # Re-read through the adapter and verify the persisted checksum.
        with storage.open_read(row.content_sha256, extension="png") as stream:
            content = stream.read()
        assert hashlib.sha256(content).hexdigest() == row.content_sha256
        assert len(content) == row.file_size_bytes


class TestPartialFailures:
    async def test_broken_image_does_not_fail_run(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        corrupt = XObjectSpec(
            key="ImBad", data=b"\xff\xd8corrupt", filter_name="/DCTDecode", width=16, height=16
        )
        pdf = build_pdf(
            [corrupt, flate_rgb_xobject("ImGood", 8, 8, (0, 255, 0))], [["ImBad", "ImGood"]]
        )
        storage = _storage(tmp_path)
        document, extraction = await _create_anchor(pg_session, pdf, storage)
        service = VisualExtractionService(pg_session, storage)

        outcome = await service.run_extraction(document.id, extraction.id)
        assert outcome.asset_count == 1
        run = await VisualExtractionRunRepository(pg_session).get_by_id(outcome.run_id)
        assert run is not None
        assert run.status == VisualExtractionRunStatus.COMPLETED.value
        codes = {warning["code"] for warning in run.warnings}
        # pypdf fails decoding the corrupt payload during discovery.
        assert "image_read_failed" in codes

    async def test_asset_limit_reached_is_run_warning(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        pdf = build_pdf(
            [
                flate_rgb_xobject("Im0", 8, 8, (255, 0, 0)),
                flate_rgb_xobject("Im1", 8, 8, (0, 255, 0)),
                flate_rgb_xobject("Im2", 8, 8, (0, 0, 255)),
            ],
            [["Im0"], ["Im1"], ["Im2"]],
        )
        storage = _storage(tmp_path)
        document, extraction = await _create_anchor(pg_session, pdf, storage)
        service = VisualExtractionService(
            pg_session, storage, limits=ExtractionLimits(max_assets_per_run=2)
        )

        outcome = await service.run_extraction(document.id, extraction.id)
        assert outcome.asset_count == 2
        codes = {warning["code"] for warning in outcome.warnings}
        assert WARNING_ASSET_LIMIT_REACHED in codes
        run = await VisualExtractionRunRepository(pg_session).get_by_id(outcome.run_id)
        assert run is not None
        assert run.status == VisualExtractionRunStatus.COMPLETED.value
        assert run.asset_count == 2


class TestFatalFailures:
    async def test_missing_stored_object_fails_run(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        # The Document row exists but its declared checksum has no matching
        # physical object in the store.
        storage = _storage(tmp_path)
        document, extraction = await _create_anchor(pg_session, b"placeholder", storage)
        document.sha256_checksum = "e" * 64
        document.storage_key = f"sha256/ee/{'e' * 64}.pdf"
        await pg_session.commit()
        service = VisualExtractionService(pg_session, storage)

        with pytest.raises(VisualExtractionFailedError) as exc_info:
            await service.run_extraction(document.id, extraction.id)
        assert exc_info.value.error_code == "storage_object_missing"

        runs = await VisualExtractionRunRepository(pg_session).list_for_document(document.id)
        assert len(runs) == 1
        assert runs[0].status == VisualExtractionRunStatus.FAILED.value
        assert runs[0].error_code == "storage_object_missing"
        assert runs[0].processing_token is None

    async def test_foreign_extraction_is_rejected(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        pdf = build_pdf([jpeg_xobject("Im0", 8, 8)], [["Im0"]])
        storage = _storage(tmp_path)
        document, extraction = await _create_anchor(pg_session, pdf, storage)
        service = VisualExtractionService(pg_session, storage)

        with pytest.raises(VisualSourceExtractionMismatchError):
            await service.run_extraction(document.id, extraction.id + 1000)


class TestRerunAndConflict:
    async def test_rerun_appends_new_run_and_preserves_previous(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        pdf = build_pdf(
            [flate_rgb_xobject("Im0", 8, 8, (255, 0, 0)), jpeg_xobject("Im1", 8, 8)],
            [["Im0"], ["Im1"]],
        )
        storage = _storage(tmp_path)
        document, extraction = await _create_anchor(pg_session, pdf, storage)
        service = VisualExtractionService(pg_session, storage)

        first = await service.run_extraction(document.id, extraction.id)
        second = await service.run_extraction(document.id, extraction.id)
        assert second.created is True
        assert second.run_id != first.run_id

        assets_repo = VisualAssetRepository(pg_session)
        assert await assets_repo.count_for_run(first.run_id) == 2
        assert await assets_repo.count_for_run(second.run_id) == 2

        # Identical normalized bytes map to the same physical objects.
        first_assets, _ = await assets_repo.list_for_run(first.run_id)
        second_assets, _ = await assets_repo.list_for_run(second.run_id)
        assert {a.content_sha256 for a in first_assets} == {a.content_sha256 for a in second_assets}

    async def test_owned_run_cannot_be_claimed_twice(
        self, pg_session: AsyncSession, tmp_path: Path
    ) -> None:
        pdf = build_pdf([jpeg_xobject("Im0", 8, 8)], [["Im0"]])
        storage = _storage(tmp_path)
        document, extraction = await _create_anchor(pg_session, pdf, storage)
        service = VisualExtractionService(pg_session, storage)

        # Enqueue the exact run the service would create and claim it with a
        # foreign token (simulating a concurrent worker): the service's
        # enqueue reuses the active run, but its claim must fail.
        limits = ExtractionLimits()
        params = limits.to_engine_params()
        canonical = json.dumps(params, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        params_sha = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        run_input = VisualExtractionRunInput(
            document_id=document.id,
            source_extraction_id=extraction.id,
            extractor_name="pypdf-embedded",
            extractor_version="0.2.0",
            input_sha256=compute_input_sha256(pages_from_extraction(extraction)),
            engine_params_sha256=params_sha,
            page_count=extraction.page_count,
            engine_params=params,
        )
        runs = VisualExtractionRunRepository(pg_session)
        run, created = await runs.create_or_reuse_active(run_input)
        await pg_session.commit()
        assert created is True
        claimed = await runs.claim_run(
            run.id, "foreign-worker", datetime.now(timezone.utc) + timedelta(minutes=5)
        )
        await pg_session.commit()
        assert claimed is not None

        with pytest.raises(VisualRunConflictError):
            await service.run_extraction(document.id, extraction.id)
