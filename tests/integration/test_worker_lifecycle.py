"""Worker lifecycle integration tests (Task 06.8, section 4).

Verifies the real application lifespan behavior for the two persistent
workers: independent start/stop, no background tasks when disabled, ordered
shutdown before database disposal, and clean repeated startup/shutdown cycles.
All tests run against the migrated PostgreSQL test database with the real
worker classes.
"""

import asyncio
from pathlib import Path
from typing import Any

import pytest

from researchos.documents.processing.worker import DocumentProcessingWorker
from researchos.documents.translation.worker import TranslationWorker
from tests.integration.e2e_helpers import (
    FakePaperProvider,
    FakeTranslationProvider,
    e2e_contour,
    make_paper_dto,
)


@pytest.fixture
def open_contour(
    monkeypatch: pytest.MonkeyPatch,
    migrated_test_database: str,
    tmp_path: Path,
    pg_session: Any,  # requested only for its per-test TRUNCATE side effect
):
    """Return a factory opening live application contours with test doubles."""

    def _open(
        *,
        processing_worker: bool = True,
        translation_worker: bool = True,
    ):
        return e2e_contour(
            monkeypatch,
            migrated_test_database,
            tmp_path / "storage",
            paper_provider=FakePaperProvider([make_paper_dto()]),
            translation_provider=FakeTranslationProvider(),
            processing_worker=processing_worker,
            translation_worker=translation_worker,
        )

    return _open


def _worker_task_names() -> set[str]:
    return {task.get_name() for task in asyncio.all_tasks() if "worker" in task.get_name()}


class TestWorkerLifecycle:
    async def test_both_workers_start_and_stop_independently(self, open_contour) -> None:
        async with open_contour() as (contour, _):
            processing = contour.app.state.processing_worker
            translation = contour.app.state.translation_worker
            assert isinstance(processing, DocumentProcessingWorker)
            assert isinstance(translation, TranslationWorker)
            assert processing.running is True
            assert translation.running is True

            health = await contour.client.get("/health")
            assert health.status_code == 200

            # Stopping one worker never stops the other one.
            await translation.stop()
            assert translation.running is False
            assert processing.running is True
            health = await contour.client.get("/health")
            assert health.status_code == 200

        # Lifespan shutdown stopped both workers before disposing resources.
        assert processing.running is False
        assert translation.running is False

    async def test_disabled_workers_create_no_background_tasks(self, open_contour) -> None:
        tasks_before = _worker_task_names()
        async with open_contour(processing_worker=False, translation_worker=False) as (
            contour,
            _,
        ):
            assert not hasattr(contour.app.state, "processing_worker")
            assert not hasattr(contour.app.state, "translation_worker")
            assert _worker_task_names() == tasks_before
            health = await contour.client.get("/health")
            assert health.status_code == 200
        assert _worker_task_names() == tasks_before

    async def test_shutdown_order_workers_before_dispose(self, open_contour) -> None:
        async with open_contour() as (contour, _):
            processing: DocumentProcessingWorker = contour.app.state.processing_worker
            translation: TranslationWorker = contour.app.state.translation_worker
            events = contour.events

            original_processing_stop = processing.stop
            original_translation_stop = translation.stop

            async def recording_processing_stop() -> None:
                events.append("processing-stop")
                await original_processing_stop()

            async def recording_translation_stop() -> None:
                events.append("translation-stop")
                await original_translation_stop()

            processing.stop = recording_processing_stop  # type: ignore[method-assign]
            translation.stop = recording_translation_stop  # type: ignore[method-assign]

        assert events == ["processing-stop", "translation-stop", "dispose_db"]

    async def test_restart_cycle_starts_and_stops_cleanly(self, open_contour) -> None:
        for _cycle in range(2):
            async with open_contour() as (contour, _):
                assert contour.app.state.processing_worker.running is True
                assert contour.app.state.translation_worker.running is True
                health = await contour.client.get("/health")
                assert health.status_code == 200
            assert contour.app.state.processing_worker.running is False
            assert contour.app.state.translation_worker.running is False
            assert contour.events == ["dispose_db"]
