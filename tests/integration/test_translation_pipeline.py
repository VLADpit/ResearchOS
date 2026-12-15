"""End-to-end MVP pipeline tests (Task 06.8).

Every scenario drives the REAL HTTP API of the real application (real
lifespan, real routing, services, repositories, storage, exception handlers)
against the migrated PostgreSQL test database, with both real workers and a
deterministic fake translation provider (no paid external API, ever).

Covered scenarios: the full successful pipeline with provenance verification,
duplicate upload rejection, active-run reuse, terminal failure followed by a
new run, transient provider failure with automatic retry, worker stop mid
attempt with resume (no re-translation of persisted segments), application
restart recovering a pending run, multi-page segment pagination, document
ownership scoping, empty/invalid structured artifacts and secret-leak checks.
"""

import asyncio
import logging
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.documents.models import StructuredExtraction
from researchos.documents.structuring.dto import (
    StructuredDocumentDTO,
)
from researchos.documents.structuring.serialization import structured_document_to_json
from researchos.documents.translation import TranslationWorker
from researchos.documents.translation.exceptions import (
    ProviderClientError,
    ProviderTransientError,
)
from researchos.papers.dto import InternalPaperDTO
from tests.integration.e2e_helpers import (
    SECRET_API_KEY,
    FakePaperProvider,
    FakeTranslationProvider,
    e2e_contour,
    expected_segment_order,
    expected_source_texts,
    fetch_all_segments,
    get_run,
    make_paper_dto,
    run_pipeline_to_artifact,
    search_papers,
    upload_pdf,
    wait_document_completed,
    wait_run_status,
    wait_until,
)
from tests.test_documents.test_extraction import _build_pdf

#: Fixed two-page fixture PDF: heading-like line + paragraph per page,
#: separated by blank lines so the segmenter yields multiple segments.
PDF_BYTES = _build_pdf(
    [
        "Introduction\n\nThis paper measures the effect of 42 samples on accuracy over twelve trials.",
        "Methods\n\nWe repeated every experiment three times and recorded a 12.5 percent error.",
    ]
)


@pytest.fixture
def pdf_bytes() -> bytes:
    return PDF_BYTES


def _translate_url(document_id: int, extraction_id: int) -> str:
    return f"/api/v1/documents/{document_id}/structured-extractions/{extraction_id}/translate"


def _translations_url(document_id: int, extraction_id: int) -> str:
    return f"/api/v1/documents/{document_id}/structured-extractions/{extraction_id}/translations"


def _run_url(document_id: int, run_id: int) -> str:
    return f"/api/v1/documents/{document_id}/translations/{run_id}"


def _segments_url(document_id: int, run_id: int) -> str:
    return f"/api/v1/documents/{document_id}/translations/{run_id}/segments"


@pytest.fixture
def open_contour(
    monkeypatch: pytest.MonkeyPatch,
    migrated_test_database: str,
    tmp_path: Path,
    pg_session: AsyncSession,
):
    """Return a factory opening live application contours with test doubles.

    ``pg_session`` is requested only for its per-test TRUNCATE side effect:
    every test starts from an empty, migrated test database.
    """

    def _open(
        *,
        processing_worker: bool = True,
        translation_worker: bool = True,
        translation_provider: FakeTranslationProvider | None = None,
        papers: list[InternalPaperDTO] | None = None,
    ):
        provider = (
            translation_provider if translation_provider is not None else FakeTranslationProvider()
        )
        paper_provider = (
            FakePaperProvider(papers)
            if papers is not None
            else FakePaperProvider([make_paper_dto()])
        )
        return e2e_contour(
            monkeypatch,
            migrated_test_database,
            tmp_path / "storage",
            paper_provider=paper_provider,
            translation_provider=provider,
            processing_worker=processing_worker,
            translation_worker=translation_worker,
        )

    return _open


async def _segments_count(client: AsyncClient, document_id: int, run_id: int) -> int:
    response = await client.get(
        _segments_url(document_id, run_id), params={"page": 1, "per_page": 1}
    )
    assert response.status_code == 200
    return response.json()["total"]


async def _extraction_and_artifact(
    client: AsyncClient, document_id: int
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Fetch the latest extraction and run structuring for one document."""
    extraction_response = await client.get(f"/api/v1/documents/{document_id}/extraction")
    assert extraction_response.status_code == 200
    extraction = extraction_response.json()["extraction"]
    structure_response = await client.post(
        f"/api/v1/documents/{document_id}/extractions/{extraction['id']}/structure"
    )
    assert structure_response.status_code == 200
    return extraction, structure_response.json()["extraction"]


class TestEndToEndPipeline:
    """Scenario 1/8: the full MVP pipeline through the real HTTP API."""

    async def test_full_successful_pipeline(self, open_contour, pdf_bytes: bytes) -> None:
        async with open_contour() as (contour, provider):
            client = contour.client
            artifacts = await run_pipeline_to_artifact(client, pdf_bytes)
            document_id = artifacts.document_id
            artifact = artifacts.artifact
            order = expected_segment_order(artifact)
            assert order, "the segmenter produced no segments for the fixture PDF"

            # Structuring is idempotent: a repeat returns the stored artifact.
            repeat = await client.post(
                f"/api/v1/documents/{document_id}/extractions/{artifacts.extraction['id']}/structure"
            )
            assert repeat.status_code == 200
            assert repeat.json()["inserted"] is False

            translate_url = _translate_url(document_id, artifact["source_extraction_id"])
            response = await client.post(translate_url, json={})
            assert response.status_code == 202
            payload = response.json()
            assert payload["created"] is True
            run_id = payload["run"]["id"]
            assert payload["run"]["status"] == "pending"
            assert payload["run"]["segment_count"] == len(order)
            assert payload["run"]["translated_count"] == 0
            # The enqueue never translated synchronously.
            assert provider.calls == []

            completed = await wait_run_status(client, document_id, run_id, "completed")
            assert completed["translated_count"] == len(order)
            assert completed["attempts"] == 1
            assert completed["error_code"] is None

            # Multi-page pagination: one segment per page, concatenated in API
            # order — no gaps, no duplicates, the artifact order preserved.
            segments, total = await fetch_all_segments(client, document_id, run_id, per_page=1)
            assert total == len(order)
            coordinates = [
                (item["section_position"], item["kind"], item["paragraph_index"])
                for item in segments
            ]
            assert coordinates == order

            # Source text, provenance spans and translations match the source
            # artifact exactly; spans point at the original page text.
            expected_texts = expected_source_texts(artifact)
            page_texts = {
                page["page_number"]: page["text"] for page in artifacts.extraction["pages"]
            }
            for segment in segments:
                coordinate = (
                    segment["section_position"],
                    segment["kind"],
                    segment["paragraph_index"],
                )
                expected = expected_texts[coordinate]
                assert segment["source_text"] == expected["text"]
                assert segment["translated_text"] == f"[RU] {expected['text']}"
                assert segment["section_id"] == expected["section_id"]
                assert segment["source_spans"] == expected["spans"]
                for span in segment["source_spans"]:
                    page_text = page_texts[span["page_number"]]
                    assert page_text[span["start_offset"] : span["end_offset"]] == span["raw_text"]
                flags = segment["preservation_flags"]
                assert flags == {
                    "numbers_preserved": True,
                    "citations_preserved": True,
                    "formulas_preserved": True,
                    "unicode_preserved": True,
                }
                assert segment["warnings"] == []
            assert len(provider.calls) == len(order)

            # Translation never modifies the extraction or the artifact.
            extraction_after = await client.get(
                f"/api/v1/documents/{document_id}/extractions/{artifacts.extraction['id']}"
            )
            assert extraction_after.json() == artifacts.extraction
            artifact_after = await client.get(
                f"/api/v1/documents/{document_id}/structured-extractions/{artifact['id']}"
            )
            after_payload = artifact_after.json()
            assert after_payload["structured_data"] == artifact["structured_data"]
            assert after_payload["warnings"] == artifact["warnings"]

    async def test_duplicate_upload_is_rejected(self, open_contour, pdf_bytes: bytes) -> None:
        """Scenario 2: the same PDF cannot be attached to the same paper twice."""
        async with open_contour(translation_worker=False) as (contour, _):
            client = contour.client
            paper_ids = await search_papers(client)
            await upload_pdf(client, paper_ids[0], pdf_bytes)

            duplicate = await client.post(
                f"/api/v1/papers/{paper_ids[0]}/documents",
                files={"file": ("paper.pdf", pdf_bytes, "application/pdf")},
            )
            assert duplicate.status_code == 409

            listing = await client.get(f"/api/v1/papers/{paper_ids[0]}/documents")
            assert listing.status_code == 200
            assert listing.json()["total"] == 1

    async def test_repeated_translate_reuses_active_run(
        self, open_contour, pdf_bytes: bytes
    ) -> None:
        """Scenario 3: an identical active run is reused, never duplicated."""
        provider = FakeTranslationProvider()
        provider.gate = asyncio.Event()
        provider.block_after_calls = 0  # the first provider call stays blocked
        async with open_contour(translation_provider=provider) as (contour, _):
            client = contour.client
            artifacts = await run_pipeline_to_artifact(client, pdf_bytes)
            document_id = artifacts.document_id
            artifact = artifacts.artifact
            translate_url = _translate_url(document_id, artifact["source_extraction_id"])

            first = await client.post(translate_url)
            assert first.status_code == 202
            run_id = first.json()["run"]["id"]
            await wait_run_status(client, document_id, run_id, "processing")

            second = await client.post(translate_url)
            assert second.status_code == 200
            assert second.json()["created"] is False
            assert second.json()["run"]["id"] == run_id

            listing = await client.get(
                _translations_url(document_id, artifact["source_extraction_id"])
            )
            assert listing.json()["total"] == 1

            provider.gate.set()
            completed = await wait_run_status(client, document_id, run_id, "completed")
            assert completed["translated_count"] == len(expected_segment_order(artifact))

    async def test_translate_after_terminal_failed_run_creates_new_run(
        self, open_contour, pdf_bytes: bytes
    ) -> None:
        """Scenario 4: a terminal failure is continued only by a new run."""
        provider = FakeTranslationProvider()
        provider.fail_next(1, lambda: ProviderClientError("upstream rejected the request", 400))
        async with open_contour(translation_provider=provider) as (contour, _):
            client = contour.client
            artifacts = await run_pipeline_to_artifact(client, pdf_bytes)
            document_id = artifacts.document_id
            translate_url = _translate_url(document_id, artifacts.artifact["source_extraction_id"])

            first = await client.post(translate_url)
            assert first.status_code == 202
            first_run_id = first.json()["run"]["id"]
            failed = await wait_run_status(client, document_id, first_run_id, "failed")
            assert failed["error_code"] == "provider_client_permanent"

            # A permanent failure is terminal: the provider now recovers and a
            # fresh explicit request must create a NEW run (§8.2.2).
            provider.reset_behavior()
            second = await client.post(translate_url)
            assert second.status_code == 202
            assert second.json()["created"] is True
            second_run_id = second.json()["run"]["id"]
            assert second_run_id != first_run_id

            completed = await wait_run_status(client, document_id, second_run_id, "completed")
            assert completed["translated_count"] == len(expected_segment_order(artifacts.artifact))

    async def test_worker_stop_mid_processing_recovers_without_retranslating(
        self, open_contour, pdf_bytes: bytes
    ) -> None:
        """Scenario 5/11: stop mid attempt, then resume from the first missing segment."""
        provider = FakeTranslationProvider()
        provider.gate = asyncio.Event()
        provider.block_after_calls = 1  # the second provider call stays blocked
        async with open_contour(translation_worker=False, translation_provider=provider) as (
            contour,
            _,
        ):
            client = contour.client
            artifacts = await run_pipeline_to_artifact(client, pdf_bytes)
            document_id = artifacts.document_id
            order = expected_segment_order(artifacts.artifact)
            assert len(order) >= 2, "the fixture must produce at least two segments"

            response = await client.post(
                _translate_url(document_id, artifacts.artifact["source_extraction_id"])
            )
            assert response.status_code == 202
            run_id = response.json()["run"]["id"]

            worker = TranslationWorker(
                session_factory=contour.factory,
                provider_factory=lambda name, version, model, params: provider,
                poll_interval_seconds=0.05,
                lease_duration_seconds=5.0,
                heartbeat_interval_seconds=1.0,
                max_attempts=3,
                drain_timeout_seconds=0.2,
            )
            await worker.start()
            # The first segment is persisted; the attempt then blocks on the gate.

            async def has_first_segment() -> bool:
                return await _segments_count(client, document_id, run_id) == 1

            await wait_until(has_first_segment, timeout=10.0)
            await worker.stop()

            interrupted = await get_run(client, document_id, run_id)
            assert interrupted["status"] == "pending"
            assert interrupted["attempts"] == 1
            assert interrupted["translated_count"] == 1

            # A fresh worker resumes the run: persisted segments are never
            # re-translated, only the missing ones are processed.
            provider.reset_behavior()
            provider.calls.clear()
            resume_worker = TranslationWorker(
                session_factory=contour.factory,
                provider_factory=lambda name, version, model, params: provider,
                poll_interval_seconds=0.05,
                lease_duration_seconds=5.0,
                heartbeat_interval_seconds=1.0,
                max_attempts=3,
                drain_timeout_seconds=0.2,
            )
            await resume_worker.start()
            try:
                completed = await wait_run_status(client, document_id, run_id, "completed")
                assert completed["translated_count"] == len(order)
                first_text = expected_source_texts(artifacts.artifact)[order[0]]["text"]
                assert all(call.text != first_text for call in provider.calls)
                assert len(provider.calls) == len(order) - 1
            finally:
                await resume_worker.stop()

    async def test_restart_app_recovers_pending_run(self, open_contour, pdf_bytes: bytes) -> None:
        """Scenario 6: an unfinished run completes after an application restart."""
        async with open_contour(translation_worker=False) as (contour, provider):
            client = contour.client
            artifacts = await run_pipeline_to_artifact(client, pdf_bytes)
            document_id = artifacts.document_id
            response = await client.post(
                _translate_url(document_id, artifacts.artifact["source_extraction_id"])
            )
            assert response.status_code == 202
            run_id = response.json()["run"]["id"]
            # No translation worker runs in this application instance.
            run = await get_run(client, document_id, run_id)
            assert run["status"] == "pending"

        # Restart: a new application instance with the translation worker
        # enabled claims and completes the still-pending run.
        async with open_contour(
            processing_worker=False, translation_worker=True, translation_provider=provider
        ) as (restarted, _):
            completed = await wait_run_status(restarted.client, document_id, run_id, "completed")
            assert completed["translated_count"] == len(expected_segment_order(artifacts.artifact))

    async def test_transient_provider_failure_is_retried(
        self, open_contour, pdf_bytes: bytes
    ) -> None:
        """Scenario 7: a transient provider failure is requeued automatically."""
        provider = FakeTranslationProvider()
        provider.fail_next(1, lambda: ProviderTransientError("simulated transient failure"))
        async with open_contour(translation_provider=provider) as (contour, _):
            client = contour.client
            artifacts = await run_pipeline_to_artifact(client, pdf_bytes)
            document_id = artifacts.document_id
            response = await client.post(
                _translate_url(document_id, artifacts.artifact["source_extraction_id"])
            )
            assert response.status_code == 202
            run_id = response.json()["run"]["id"]

            completed = await wait_run_status(client, document_id, run_id, "completed")
            # One failed claim plus one successful retry.
            assert completed["attempts"] == 2
            assert completed["error_code"] is None
            assert completed["translated_count"] == len(expected_segment_order(artifacts.artifact))

    async def test_foreign_resources_are_not_accessible(
        self, open_contour, pdf_bytes: bytes
    ) -> None:
        """Scenario 9: resources of one document never surface through another."""
        papers = [make_paper_dto("W-E2E-A", "Paper A"), make_paper_dto("W-E2E-B", "Paper B")]
        async with open_contour(papers=papers) as (contour, _):
            client = contour.client
            paper_ids = await search_papers(client)
            assert len(paper_ids) == 2
            document_a = await upload_pdf(client, paper_ids[0], pdf_bytes)
            document_b = await upload_pdf(client, paper_ids[1], pdf_bytes)
            await wait_document_completed(client, document_a)
            await wait_document_completed(client, document_b)
            extraction_a, artifact_a = await _extraction_and_artifact(client, document_a)
            await _extraction_and_artifact(client, document_b)

            response = await client.post(
                _translate_url(document_a, artifact_a["source_extraction_id"])
            )
            assert response.status_code == 202
            run_a_id = response.json()["run"]["id"]

            # Everything of document A is invisible through document B — the
            # failures are identical to plain "not found" (no ownership leak).
            foreign_translate = await client.post(
                _translate_url(document_b, artifact_a["source_extraction_id"])
            )
            foreign_run = await client.get(_run_url(document_b, run_a_id))
            foreign_segments = await client.get(_segments_url(document_b, run_a_id))
            foreign_artifact = await client.get(
                f"/api/v1/documents/{document_b}/structured-extractions/{artifact_a['id']}"
            )
            assert foreign_translate.status_code == 404
            assert foreign_run.status_code == 404
            assert foreign_segments.status_code == 404
            assert foreign_artifact.status_code == 404

            # The same resources are reachable through their own document.
            assert (await client.get(_run_url(document_a, run_a_id))).status_code == 200
            assert extraction_a["document_id"] == document_a

    async def test_invalid_and_empty_artifacts(self, open_contour, pdf_bytes: bytes) -> None:
        """Scenario 10: an undeserializable artifact is 422; an empty one completes."""
        async with open_contour() as (contour, _):
            client = contour.client
            artifacts = await run_pipeline_to_artifact(client, pdf_bytes)
            document_id = artifacts.document_id
            extraction_id = artifacts.extraction["id"]

            async with contour.factory() as session:
                broken = StructuredExtraction(
                    source_extraction_id=extraction_id,
                    structurer_name="heuristic-segmenter",
                    structurer_version="0.1.0",
                    input_sha256="a" * 64,
                    structured_data={"schema_version": 1, "sections": "not-a-list"},
                    warnings=[],
                )
                empty_document = StructuredDocumentDTO(
                    structurer_name="heuristic-segmenter",
                    structurer_version="0.1.0",
                    page_count=1,
                    sections=(),
                    warnings=(),
                )
                empty = StructuredExtraction(
                    source_extraction_id=extraction_id,
                    structurer_name="heuristic-segmenter",
                    structurer_version="0.1.0",
                    input_sha256="b" * 64,
                    structured_data=structured_document_to_json(empty_document),
                    warnings=[],
                )
                session.add(broken)
                session.add(empty)
                await session.commit()
                broken_id = broken.id
                empty_id = empty.id

            broken_response = await client.post(_translate_url(document_id, broken_id))
            assert broken_response.status_code == 422

            empty_response = await client.post(_translate_url(document_id, empty_id))
            assert empty_response.status_code == 202
            assert empty_response.json()["run"]["segment_count"] == 0
            empty_run_id = empty_response.json()["run"]["id"]
            completed = await wait_run_status(client, document_id, empty_run_id, "completed")
            assert completed["translated_count"] == 0
            segments, total = await fetch_all_segments(client, document_id, empty_run_id)
            assert total == 0
            assert segments == []

    async def test_no_secrets_in_responses_or_logs(
        self, open_contour, pdf_bytes: bytes, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Scenario 12: provider secrets and worker internals never leak."""
        caplog.set_level(logging.DEBUG)
        async with open_contour() as (contour, _):
            client = contour.client
            artifacts = await run_pipeline_to_artifact(client, pdf_bytes)
            document_id = artifacts.document_id
            response = await client.post(
                _translate_url(document_id, artifacts.artifact["source_extraction_id"])
            )
            run_id = response.json()["run"]["id"]
            await wait_run_status(client, document_id, run_id, "completed")

            responses = [
                await client.get(f"/api/v1/documents/{document_id}"),
                await client.get(
                    f"/api/v1/documents/{document_id}/extractions/{artifacts.extraction['id']}"
                ),
                await client.get(
                    f"/api/v1/documents/{document_id}/structured-extractions/"
                    f"{artifacts.artifact['id']}"
                ),
                await client.get(_run_url(document_id, run_id)),
                await client.get(_segments_url(document_id, run_id)),
            ]
            for api_response in responses:
                assert api_response.status_code == 200
                assert SECRET_API_KEY not in api_response.text
                assert "processing_token" not in api_response.text
                assert "lease_expires_at" not in api_response.text
                assert "error_message" not in api_response.text
            run_payload = (await client.get(_run_url(document_id, run_id))).json()
            assert "provider_params" not in run_payload
            assert "glossary" not in run_payload
            assert "input_sha256" not in run_payload
            assert SECRET_API_KEY not in caplog.text
