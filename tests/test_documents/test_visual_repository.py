"""PostgreSQL integration tests for the Visual Assets repositories.

Exercises :class:`VisualExtractionRunRepository` and
:class:`VisualAssetRepository` against the dedicated migrated test database
provided by the shared ``pg_session`` fixture (PostgreSQL only, no SQLite).
The enqueue-dedupe race condition is reproduced deterministically with two
concurrent sessions, mirroring the translation repository test discipline.
"""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from researchos.documents.models import Document, ExtractionResult
from researchos.documents.visuals.models import (
    AssetTypeSource,
    VisualAssetMethod,
    VisualAssetType,
    VisualExtractionRunStatus,
)
from researchos.documents.visuals.repository import (
    VisualAssetInput,
    VisualAssetRepository,
    VisualExtractionRunInput,
    VisualExtractionRunRepository,
)
from researchos.papers.models import Paper

_SHA_A = "a" * 64
_SHA_B = "b" * 64
_SHA_C = "c" * 64


async def _create_anchor(
    pg_session: AsyncSession, external_id: str = "V1"
) -> tuple[Document, ExtractionResult]:
    """Build and commit a paper → document → extraction chain."""
    paper = Paper(source="openalex", external_id=external_id, title=f"Paper {external_id}")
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
        pages=[{"page_number": 1, "text": "Hello"}],
        warnings=[],
    )
    pg_session.add(result)
    await pg_session.commit()
    return document, result


def _run_input(
    document: Document, result: ExtractionResult, **overrides: object
) -> VisualExtractionRunInput:
    """Enqueue input for the anchored chain with overridable dedupe fields."""
    kwargs: dict[str, object] = {
        "document_id": document.id,
        "source_extraction_id": result.id,
        "extractor_name": "pypdf-embedded",
        "extractor_version": "0.1.0",
        "input_sha256": _SHA_A,
        "engine_params_sha256": _SHA_B,
        "page_count": 2,
        "engine_params": {"min_side_px": 32, "min_size_kib": 5},
    }
    kwargs.update(overrides)
    return VisualExtractionRunInput(**kwargs)


def _asset_input(**overrides: object) -> VisualAssetInput:
    """One honest V1 asset input with overridable fields."""
    kwargs: dict[str, object] = {
        "page_number": 1,
        "ordinal": 0,
        "method": VisualAssetMethod.EMBEDDED_RASTER.value,
        "asset_type": VisualAssetType.UNKNOWN.value,
        "type_source": AssetTypeSource.DEFAULT.value,
        "mime_type": "image/png",
        "file_size_bytes": 2048,
        "content_sha256": _SHA_C,
        "storage_key": f"sha256/{_SHA_C[:2]}/{_SHA_C}.png",
    }
    kwargs.update(overrides)
    return VisualAssetInput(**kwargs)


class TestVisualExtractionRunRepository:
    async def test_create_inserts_pending_run(self, pg_session: AsyncSession) -> None:
        document, result = await _create_anchor(pg_session)
        repo = VisualExtractionRunRepository(pg_session)
        run = await repo.create(_run_input(document, result))
        await pg_session.commit()
        assert run.id is not None
        assert run.status == VisualExtractionRunStatus.PENDING.value
        assert run.attempts == 0
        assert run.engine_params == {"min_side_px": 32, "min_size_kib": 5}

    async def test_create_duplicate_active_key_raises(self, pg_session: AsyncSession) -> None:
        document, result = await _create_anchor(pg_session)
        repo = VisualExtractionRunRepository(pg_session)
        await repo.create(_run_input(document, result))
        await pg_session.commit()
        with pytest.raises(IntegrityError):
            await repo.create(_run_input(document, result))
        await pg_session.rollback()

    async def test_create_or_reuse_active_inserts_then_reuses(
        self, pg_session: AsyncSession
    ) -> None:
        document, result = await _create_anchor(pg_session)
        repo = VisualExtractionRunRepository(pg_session)
        enqueue = _run_input(document, result)

        first, created = await repo.create_or_reuse_active(enqueue)
        await pg_session.commit()
        assert created is True

        second, created_again = await repo.create_or_reuse_active(enqueue)
        await pg_session.commit()
        assert created_again is False
        assert second.id == first.id

    async def test_create_or_reuse_after_terminal_run_inserts_new(
        self, pg_session: AsyncSession
    ) -> None:
        document, result = await _create_anchor(pg_session)
        repo = VisualExtractionRunRepository(pg_session)
        enqueue = _run_input(document, result)
        first, _ = await repo.create_or_reuse_active(enqueue)
        await pg_session.commit()

        # Terminal runs are never reused (§4.1): the same key re-enqueues a
        # brand-new run once the previous one reached a terminal status.
        now = datetime.now(timezone.utc)
        claimed = await repo.claim_run(first.id, "token-1", now + timedelta(minutes=5))
        assert claimed is not None
        completed = await repo.complete_run(first.id, "token-1", asset_count=0)
        assert completed is not None
        await pg_session.commit()

        third, created = await repo.create_or_reuse_active(enqueue)
        await pg_session.commit()
        assert created is True
        assert third.id != first.id

    async def test_concurrent_enqueue_race_single_winner(
        self, pg_session: AsyncSession, migrated_test_database: str
    ) -> None:
        """Two independent sessions enqueueing the same key: exactly one wins.

        Reproduces the PostgreSQL dedupe race: both INSERTs collide on
        ``uq_visual_runs_active_dedupe``, the loser must receive the winner's
        run without an ``IntegrityError`` ever reaching the caller. The
        ``pg_session`` fixture guarantees the truncated, migrated database.
        """
        engine = create_async_engine(migrated_test_database, poolclass=NullPool)
        factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        try:
            document, result = await _create_anchor(pg_session)
            enqueue = _run_input(document, result)

            async def enqueue_once() -> bool:
                async with factory() as session:
                    repo = VisualExtractionRunRepository(session)
                    _, created = await repo.create_or_reuse_active(enqueue)
                    await session.commit()
                    return created

            results = await asyncio.gather(enqueue_once(), enqueue_once())
            assert sorted(results) == [False, True]
        finally:
            await engine.dispose()

    async def test_get_active_by_dedupe_key_only_active(self, pg_session: AsyncSession) -> None:
        document, result = await _create_anchor(pg_session)
        repo = VisualExtractionRunRepository(pg_session)
        enqueue = _run_input(document, result)
        run = await repo.create(enqueue)
        await pg_session.commit()
        assert await repo.get_active_by_dedupe_key(enqueue) is not None

        now = datetime.now(timezone.utc)
        await repo.claim_run(run.id, "token-x", now + timedelta(minutes=5))
        await repo.fail_run(run.id, "token-x", "boom", "boom")
        await pg_session.commit()
        # A failed run is terminal: the active lookup must not see it.
        assert await repo.get_active_by_dedupe_key(enqueue) is None

    async def test_list_for_document_orders_by_id(self, pg_session: AsyncSession) -> None:
        document, result = await _create_anchor(pg_session)
        repo = VisualExtractionRunRepository(pg_session)
        first = await repo.create(_run_input(document, result))
        await pg_session.commit()
        now = datetime.now(timezone.utc)
        await repo.claim_run(first.id, "t1", now + timedelta(minutes=5))
        await repo.complete_run(first.id, "t1", asset_count=0)
        await pg_session.commit()
        second = await repo.create(_run_input(document, result))
        await pg_session.commit()

        runs = await repo.list_for_document(document.id)
        assert [run.id for run in runs] == [first.id, second.id]

    async def test_claim_lifecycle_and_stale_token_rejected(self, pg_session: AsyncSession) -> None:
        document, result = await _create_anchor(pg_session)
        repo = VisualExtractionRunRepository(pg_session)
        run = await repo.create(_run_input(document, result))
        await pg_session.commit()

        now = datetime.now(timezone.utc)
        claimed = await repo.claim_run(run.id, "owner", now + timedelta(minutes=5))
        await pg_session.commit()
        assert claimed is not None
        assert claimed.status == VisualExtractionRunStatus.PROCESSING.value
        assert claimed.attempts == 1
        assert claimed.processing_token == "owner"

        # A second claimant loses: pending+token-less guard matches zero rows.
        assert await repo.claim_run(run.id, "other", now) is None

        renewed = await repo.renew_lease(run.id, "owner", now + timedelta(minutes=10))
        assert renewed is not None
        # A stale owner renews nothing.
        assert await repo.renew_lease(run.id, "stale", now) is None

        failed = await repo.fail_run(run.id, "stale", "boom", "boom")
        assert failed is None  # token-guarded: the stale writer changes nothing

        completed = await repo.complete_run(run.id, "owner", asset_count=7)
        await pg_session.commit()
        assert completed is not None
        assert completed.status == VisualExtractionRunStatus.COMPLETED.value
        assert completed.asset_count == 7
        assert completed.completed_at is not None
        assert completed.processing_token is None
        assert completed.lease_expires_at is None


class TestVisualAssetRepository:
    async def test_insert_and_read_back(self, pg_session: AsyncSession) -> None:
        document, result = await _create_anchor(pg_session)
        run_repo = VisualExtractionRunRepository(pg_session)
        run = await run_repo.create(_run_input(document, result))
        await pg_session.commit()

        asset_repo = VisualAssetRepository(pg_session)
        asset = await asset_repo.insert_asset(
            run.id, _asset_input(bbox=[1.0, 2.0, 3.0, 4.0], source_xref=42)
        )
        await pg_session.commit()
        assert asset.id is not None
        assert asset.bbox == [1.0, 2.0, 3.0, 4.0]
        assert asset.source_xref == 42
        assert asset.ambiguity_flags == []
        assert asset.warnings == []

    async def test_bbox_defaults_to_null(self, pg_session: AsyncSession) -> None:
        document, result = await _create_anchor(pg_session)
        run_repo = VisualExtractionRunRepository(pg_session)
        run = await run_repo.create(_run_input(document, result))
        await pg_session.commit()
        asset_repo = VisualAssetRepository(pg_session)
        asset = await asset_repo.insert_asset(run.id, _asset_input())
        await pg_session.commit()
        # Placement is unknown in V1: NULL is the honest state, never faked.
        assert asset.bbox is None

    async def test_duplicate_placement_raises(self, pg_session: AsyncSession) -> None:
        document, result = await _create_anchor(pg_session)
        run_repo = VisualExtractionRunRepository(pg_session)
        run = await run_repo.create(_run_input(document, result))
        await pg_session.commit()
        asset_repo = VisualAssetRepository(pg_session)
        await asset_repo.insert_asset(run.id, _asset_input(ordinal=0))
        await pg_session.commit()
        with pytest.raises(IntegrityError):
            await asset_repo.insert_asset(run.id, _asset_input(ordinal=0))
        await pg_session.rollback()

    async def test_insert_assets_batch_and_empty(self, pg_session: AsyncSession) -> None:
        document, result = await _create_anchor(pg_session)
        run_repo = VisualExtractionRunRepository(pg_session)
        run = await run_repo.create(_run_input(document, result))
        await pg_session.commit()
        asset_repo = VisualAssetRepository(pg_session)

        assert await asset_repo.insert_assets(run.id, []) == []
        inserted = await asset_repo.insert_assets(
            run.id,
            [_asset_input(page_number=2, ordinal=0), _asset_input(page_number=1, ordinal=0)],
        )
        await pg_session.commit()
        assert len(inserted) == 2
        assert await asset_repo.count_for_run(run.id) == 2

    async def test_list_for_run_ordering_and_pagination(self, pg_session: AsyncSession) -> None:
        document, result = await _create_anchor(pg_session)
        run_repo = VisualExtractionRunRepository(pg_session)
        run = await run_repo.create(_run_input(document, result))
        await pg_session.commit()
        asset_repo = VisualAssetRepository(pg_session)
        await asset_repo.insert_assets(
            run.id,
            [
                _asset_input(page_number=1, ordinal=1),
                _asset_input(page_number=2, ordinal=0),
                _asset_input(page_number=1, ordinal=0),
            ],
        )
        await pg_session.commit()

        items, total = await asset_repo.list_for_run(run.id, page=1, per_page=2)
        assert total == 3
        assert [(item.page_number, item.ordinal) for item in items] == [(1, 0), (1, 1)]

        with pytest.raises(ValueError):
            await asset_repo.list_for_run(run.id, page=0)
        with pytest.raises(ValueError):
            await asset_repo.list_for_run(run.id, per_page=101)

    def test_repository_exposes_no_asset_mutators(self) -> None:
        """Assets are immutable: the repository API has no update/delete path."""
        forbidden = {"update", "delete", "remove", "upsert", "insert_or_update"}
        public = {
            name
            for name, value in vars(VisualAssetRepository).items()
            if not name.startswith("_") and callable(value)
        }
        assert public.isdisjoint(forbidden)
