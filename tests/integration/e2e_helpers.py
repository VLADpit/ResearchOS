"""Shared end-to-end test contour for the ResearchOS backend MVP (Task 06.8).

Everything in this module drives the REAL HTTP API of the real FastAPI
application (``create_app``) with its real lifespan (both workers, storage
adapter, exception handlers, routing). Only the two external boundaries are
replaced with deterministic doubles:

- the OpenAlex paper provider (no live external calls, ever);
- the translation provider resolution (a gated/failable fake provider).

The database is the real migrated PostgreSQL test database
(``TEST_DATABASE_URL``); the workers are the real
:class:`~researchos.documents.processing.worker.DocumentProcessingWorker` and
:class:`~researchos.documents.translation.worker.TranslationWorker` instances
started by the application lifespan with test-friendly intervals.
"""

import asyncio
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

import pytest
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from researchos.api.deps import get_session, get_translation_enqueue_service
from researchos.core.config import Settings
from researchos.documents.translation.dto import (
    PreservationFlagsDTO,
    TranslationSegmentDTO,
)
from researchos.documents.translation.providers.base import (
    TranslationProvider,
    TranslationSegmentRequest,
)
from researchos.documents.translation.service import TranslationService
from researchos.main import create_app
from researchos.papers.dto import InternalPaperDTO
from researchos.providers.base import PaperProvider

_T = TypeVar("_T")

# ``researchos.main`` resolves to the console-script function exported by the
# package ``__init__``; the module object must be fetched from sys.modules
# (same convention as ``tests/test_lifecycle.py``).
import researchos.main  # noqa: E402,F401  (ensures the module is imported)

main_module = sys.modules["researchos.main"]

#: Stand-in secret used by the leak checks: it must never surface in any API
#: response, log line or persisted public field.
SECRET_API_KEY = "sk-e2e-secret-do-not-leak-9f3a"


class FakeTranslationProvider(TranslationProvider):
    """Deterministic translation provider double with test-controllable behavior.

    - ``translated_text`` is always ``"[RU] <source text>"`` (deterministic,
      number-preserving, satisfying the hard per-segment validation);
    - ``block_after_calls`` + ``gate``: every call beyond the first
      ``block_after_calls`` calls awaits ``gate`` (models a slow provider and
      lets tests stop/recover the worker mid-attempt deterministically);
    - ``fail_next``: the next N calls raise a configured provider error
      (transient → retry, permanent → terminal failed run).
    """

    def __init__(self) -> None:
        self.calls: list[TranslationSegmentRequest] = []
        self.gate: asyncio.Event | None = None
        self.block_after_calls: int | None = None
        self._fail_times = 0
        self._fail_factory: Callable[[], Exception] | None = None

    @property
    def provider_name(self) -> str:
        return "e2e-fake"

    @property
    def provider_version(self) -> str:
        return "0.0.0"

    @property
    def model_name(self) -> str:
        return "e2e-model"

    def generation_params(self) -> dict[str, Any]:
        # The snapshot never carries runtime-only material (API key, URL).
        return {
            "model": "e2e-model",
            "temperature": 0.0,
            "prompt_template_version": "e2e-template-v1",
        }

    def fail_next(self, count: int, factory: Callable[[], Exception]) -> None:
        """Make the next *count* calls raise ``factory()``."""
        self._fail_times = count
        self._fail_factory = factory

    def reset_behavior(self) -> None:
        self.gate = None
        self.block_after_calls = None
        self._fail_times = 0
        self._fail_factory = None

    async def translate_segment(self, request: TranslationSegmentRequest) -> TranslationSegmentDTO:
        self.calls.append(request)
        if self._fail_times > 0 and self._fail_factory is not None:
            self._fail_times -= 1
            raise self._fail_factory()
        if (
            self.block_after_calls is not None
            and self.gate is not None
            and len(self.calls) > self.block_after_calls
        ):
            await self.gate.wait()
        return TranslationSegmentDTO(
            paragraph_id=request.paragraph_id,
            translated_text=f"[RU] {request.text}",
            preservation=PreservationFlagsDTO(
                numbers_preserved=True,
                citations_preserved=True,
                formulas_preserved=True,
                unicode_preserved=True,
            ),
            warnings=(),
        )


def make_paper_dto(external_id: str = "W-E2E-1", title: str = "E2E paper") -> InternalPaperDTO:
    """Build one normalized paper DTO for the fake provider."""
    return InternalPaperDTO(
        source="openalex",
        external_id=external_id,
        title=title,
        authors=[{"name": "E2E Author", "external_id": "A-E2E"}],
        raw_metadata={"upstream_payload": "must-not-appear"},
    )


# ---------------------------------------------------------------------------
# Application-scoped doubles
# ---------------------------------------------------------------------------


class FakePaperProvider(PaperProvider):
    """Deterministic paper provider double; never calls OpenAlex."""

    def __init__(self, papers: Sequence[InternalPaperDTO]) -> None:
        self._papers = list(papers)
        self.aclose_calls = 0

    async def search(
        self, query: str, page: int = 1, per_page: int = 10
    ) -> tuple[list[InternalPaperDTO], int]:
        return list(self._papers), len(self._papers)

    async def aclose(self) -> None:
        self.aclose_calls += 1


# ---------------------------------------------------------------------------
# Application contour
# ---------------------------------------------------------------------------


def build_settings(
    storage_root: Path,
    *,
    processing_worker: bool,
    translation_worker: bool,
) -> Settings:
    """Test settings: fast polling, short drains, test storage root."""
    return Settings(
        app_name="researchos-e2e",
        database_url="postgresql+asyncpg://unused:unused@localhost/unused",
        storage_root=storage_root,
        worker_enabled=processing_worker,
        worker_poll_interval_seconds=0.05,
        worker_drain_timeout_seconds=0.5,
        translation_worker_enabled=translation_worker,
        translation_worker_poll_interval_seconds=0.05,
        translation_worker_lease_duration_seconds=5.0,
        translation_worker_heartbeat_interval_seconds=1.0,
        translation_worker_drain_timeout_seconds=0.3,
        translation_provider_base_url="http://127.0.0.1:9/v1",
        translation_provider_model="e2e-model",
        translation_provider_api_key=SECRET_API_KEY,
    )


@dataclass(frozen=True)
class E2EContour:
    """Handles of one live application contour under test."""

    client: AsyncClient
    app: FastAPI
    factory: async_sessionmaker[AsyncSession]
    settings: Settings
    events: list[str]


@asynccontextmanager
async def e2e_contour(
    monkeypatch: pytest.MonkeyPatch,
    test_database_url: str,
    storage_root: Path,
    *,
    paper_provider: FakePaperProvider,
    translation_provider: FakeTranslationProvider,
    processing_worker: bool = True,
    translation_worker: bool = True,
) -> AsyncIterator[E2EContour]:
    """Run the real application (real lifespan, both real worker classes).

    Patches only the module-level seams of ``researchos.main`` (settings,
    session factory, dispose hook, provider classes) and overrides the two
    FastAPI dependencies that would otherwise reach the network or the
    production database. All routing, services, repositories, workers,
    storage and exception mapping stay real.
    """
    settings = build_settings(
        storage_root,
        processing_worker=processing_worker,
        translation_worker=translation_worker,
    )
    engine = create_async_engine(test_database_url, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    events: list[str] = []

    async def fake_dispose_db() -> None:
        events.append("dispose_db")

    monkeypatch.setattr(main_module, "get_settings", lambda: settings)
    monkeypatch.setattr(main_module, "async_session_maker", factory)
    monkeypatch.setattr(main_module, "dispose_db", fake_dispose_db)
    monkeypatch.setattr(main_module, "OpenAlexProvider", lambda: paper_provider)
    # The worker now also passes the run provider's runtime config (read
    # from the persisted settings at claim time, Task T4.2-B); the fake
    # ignores every argument.
    monkeypatch.setattr(
        main_module,
        "resolve_provider",
        lambda *args: translation_provider,
    )

    app = create_app()

    async def override_get_session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    async def override_enqueue_service(
        session: AsyncSession = Depends(get_session),  # noqa: B008
    ) -> AsyncIterator[TranslationService]:
        # Enqueue only snapshots the provider generation identity; the fake
        # never performs a network call, so POST translate stays synchronous.
        yield TranslationService(session, translation_provider)

    app.dependency_overrides[get_session] = override_get_session
    app.dependency_overrides[get_translation_enqueue_service] = override_enqueue_service

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield (
                E2EContour(
                    client=client,
                    app=app,
                    factory=factory,
                    settings=settings,
                    events=events,
                ),
                translation_provider,
            )
    await engine.dispose()


# ---------------------------------------------------------------------------
# HTTP-level pipeline helpers (real API only)
# ---------------------------------------------------------------------------


async def wait_until(check: Callable[[], Awaitable[_T]], timeout: float = 30.0) -> _T:
    """Poll an async predicate until it returns a truthy value."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        result = await check()
        if result:
            return result
        await asyncio.sleep(0.05)
    raise TimeoutError("condition was not met within the timeout")


async def search_papers(client: AsyncClient, query: str = "e2e quantum") -> list[int]:
    """Run the real Paper Discovery search and return persisted paper ids."""
    response = await client.post("/api/v1/papers/search", json={"query": query})
    assert response.status_code == 200
    return [item["id"] for item in response.json()["items"]]


async def upload_pdf(client: AsyncClient, paper_id: int, pdf: bytes) -> int:
    """Upload one PDF through the real multipart endpoint; return document id."""
    response = await client.post(
        f"/api/v1/papers/{paper_id}/documents",
        files={"file": ("paper.pdf", pdf, "application/pdf")},
    )
    assert response.status_code == 201
    return response.json()["id"]


async def get_document_status(client: AsyncClient, document_id: int) -> str:
    response = await client.get(f"/api/v1/documents/{document_id}")
    assert response.status_code == 200
    return response.json()["status"]


async def wait_document_completed(client: AsyncClient, document_id: int) -> None:
    """Wait until the real processing worker finishes the document."""

    async def check() -> str | None:
        status = await get_document_status(client, document_id)
        return status if status == "completed" else None

    await wait_until(check)


@dataclass(frozen=True)
class PipelineArtifacts:
    """Identifiers and payloads of the ingestion chain produced via the API."""

    paper_id: int
    document_id: int
    extraction: dict[str, Any]
    artifact: dict[str, Any]


async def run_pipeline_to_artifact(
    client: AsyncClient,
    pdf: bytes,
    *,
    external_id: str = "W-E2E-1",
    title: str = "E2E paper",
) -> PipelineArtifacts:
    """Drive search → upload → extraction → structuring through the real API."""
    paper_ids = await search_papers(client)
    assert paper_ids, "the fake provider returned no papers"
    document_id = await upload_pdf(client, paper_ids[0], pdf)
    await wait_document_completed(client, document_id)

    extraction_response = await client.get(f"/api/v1/documents/{document_id}/extraction")
    assert extraction_response.status_code == 200
    extraction_payload = extraction_response.json()
    assert extraction_payload["available"] is True
    extraction = extraction_payload["extraction"]

    structure_response = await client.post(
        f"/api/v1/documents/{document_id}/extractions/{extraction['id']}/structure"
    )
    assert structure_response.status_code == 200
    artifact = structure_response.json()["extraction"]
    return PipelineArtifacts(
        paper_id=paper_ids[0],
        document_id=document_id,
        extraction=extraction,
        artifact=artifact,
    )


def expected_segment_order(artifact_payload: Mapping[str, Any]) -> list[tuple[int, str, int]]:
    """Total order of §4.3 derived from the artifact: (section, kind, index)."""
    order: list[tuple[int, str, int]] = []
    for position, section in enumerate(artifact_payload["structured_data"]["sections"]):
        if section["heading"] is not None:
            order.append((position, "heading", -1))
        for paragraph in section["paragraphs"]:
            order.append((position, "paragraph", paragraph["index"]))
    return order


def expected_source_texts(
    artifact_payload: Mapping[str, Any],
) -> dict[tuple[int, str, int], dict[str, Any]]:
    """Map each expected coordinate to its artifact source text and spans."""
    texts: dict[tuple[int, str, int], dict[str, Any]] = {}
    for position, section in enumerate(artifact_payload["structured_data"]["sections"]):
        if section["heading"] is not None:
            texts[(position, "heading", -1)] = {
                "text": section["heading"],
                "spans": [section["heading_span"]] if section["heading_span"] else [],
                "section_id": section["section_id"],
            }
        for paragraph in section["paragraphs"]:
            texts[(position, "paragraph", paragraph["index"])] = {
                "text": paragraph["text"],
                "spans": paragraph["spans"],
                "section_id": section["section_id"],
            }
    return texts


async def fetch_all_segments(
    client: AsyncClient,
    document_id: int,
    run_id: int,
    *,
    per_page: int = 1,
) -> tuple[list[dict[str, Any]], int]:
    """Fetch every segments page through the API and concatenate in order."""
    items: list[dict[str, Any]] = []
    total: int | None = None
    page = 1
    while True:
        response = await client.get(
            f"/api/v1/documents/{document_id}/translations/{run_id}/segments",
            params={"page": page, "per_page": per_page},
        )
        assert response.status_code == 200
        payload = response.json()
        total = payload["total"]
        items.extend(payload["items"])
        if total is not None and len(items) >= total:
            return items, total
        page += 1


async def get_run(client: AsyncClient, document_id: int, run_id: int) -> dict[str, Any]:
    """Return one translation run via the API."""
    response = await client.get(f"/api/v1/documents/{document_id}/translations/{run_id}")
    assert response.status_code == 200
    return response.json()


async def wait_run_status(
    client: AsyncClient,
    document_id: int,
    run_id: int,
    expected_status: str,
) -> dict[str, Any]:
    """Wait until a run reaches *expected_status*; return its final payload."""

    async def check() -> dict[str, Any] | None:
        run = await get_run(client, document_id, run_id)
        return run if run["status"] == expected_status else None

    return await wait_until(check)
