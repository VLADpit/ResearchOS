"""API tests for the translation endpoints (Task 06.7).

Two layers of coverage, following the convention of
``tests/test_documents/test_api_structuring.py``:

- Unit tests override ``get_translation_service`` and
  ``get_translation_enqueue_service`` with :class:`AsyncMock` services, so
  routing, status codes, error mapping, the 202/200 distinction and response
  serialization are verified without any database.
- PostgreSQL integration tests (skipped when ``TEST_DATABASE_URL`` is unset)
  exercise the real services on the migrated test database with a fake
  provider, covering enqueue dedupe/reuse, historical re-runs after a
  terminal failure, run listing, run retrieval, segment pagination in the
  deterministic total order, ownership scoping and the absence of any
  synchronous provider call during ``POST translate``.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.api.deps import (
    get_translation_enqueue_service,
    get_translation_service,
)
from researchos.documents.models import Document, ExtractionResult, StructuredExtraction
from researchos.documents.structuring.dto import (
    ClassificationEvidence,
    ParagraphDTO,
    SectionClassificationDTO,
    SectionDTO,
    SourceSpan,
    StructuredDocumentDTO,
)
from researchos.documents.structuring.serialization import structured_document_to_json
from researchos.documents.translation.dto import (
    PreservationFlagsDTO,
    TranslationSegmentDTO,
    compute_paragraph_id,
)
from researchos.documents.translation.exceptions import (
    InvalidGlossaryError,
    InvalidSourceArtifactError,
    InvalidTranslationRequestError,
    ProviderConfigurationError,
    SourceArtifactNotFoundError,
)
from researchos.documents.translation.glossary import GlossaryEntryDTO
from researchos.documents.translation.models import (
    SegmentKind,
    TranslatedSegment,
    TranslationRun,
)
from researchos.documents.translation.providers.base import (
    TranslationProvider,
    TranslationSegmentRequest,
)
from researchos.documents.translation.repository import TranslationRepository
from researchos.documents.translation.service import (
    TranslationEnqueueResult,
    TranslationService,
)
from researchos.main import create_app
from researchos.papers.models import Paper

_SHA_A = "a" * 64
_TRANSLATE_URL = "/api/v1/documents/{doc}/structured-extractions/{extr}/translate"
_TRANSLATIONS_URL = "/api/v1/documents/{doc}/structured-extractions/{extr}/translations"
_RUN_URL = "/api/v1/documents/{doc}/translations/{run}"
_SEGMENTS_URL = "/api/v1/documents/{doc}/translations/{run}/segments"

# Type alias of the ``pg_translation`` fixture tuple for readable signatures.
_PgTranslation = tuple[AsyncClient, "FakeTranslationProvider", TranslationService, AsyncSession]


class FakeTranslationProvider(TranslationProvider):
    """Minimal fake provider: records every call, never touches the network."""

    def __init__(self) -> None:
        self.calls: list[TranslationSegmentRequest] = []

    @property
    def provider_name(self) -> str:
        return "fake"

    @property
    def provider_version(self) -> str:
        return "0.0.0"

    @property
    def model_name(self) -> str:
        return "fake-model"

    def generation_params(self) -> dict[str, Any]:
        return {
            "model": "fake-model",
            "temperature": 0.0,
            "response_format": "json_object",
            "prompt_template_version": "fake-template-v1",
        }

    async def translate_segment(self, request: TranslationSegmentRequest) -> TranslationSegmentDTO:
        self.calls.append(request)
        return TranslationSegmentDTO(
            paragraph_id=request.paragraph_id,
            translated_text=f"Перевод: {request.text}",
            preservation=PreservationFlagsDTO(
                numbers_preserved=True,
                citations_preserved=True,
                formulas_preserved=True,
                unicode_preserved=True,
            ),
            warnings=(),
        )


def _flags_json() -> dict[str, bool]:
    return {
        "numbers_preserved": True,
        "citations_preserved": True,
        "formulas_preserved": True,
        "unicode_preserved": True,
    }


def _run(**overrides: Any) -> TranslationRun:
    """Construct an in-memory TranslationRun for unit serialization tests."""
    fields: dict[str, Any] = {
        "id": 5,
        "source_extraction_id": 7,
        "provider_name": "fake",
        "provider_version": "0.0.0",
        "model_name": "fake-model",
        "source_language": "en",
        "target_language": "ru",
        "status": "pending",
        "attempts": 0,
        "segment_count": 4,
        "translated_count": 0,
        "error_code": None,
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
        "updated_at": datetime(2026, 1, 2, tzinfo=UTC),
        # Internal worker fields that must NEVER appear in API responses.
        "processing_token": "secret-token",
        "lease_expires_at": datetime(2026, 1, 3, tzinfo=UTC),
    }
    fields.update(overrides)
    return TranslationRun(**fields)  # type: ignore[arg-type]


def _segment(**overrides: Any) -> TranslatedSegment:
    """Construct an in-memory TranslatedSegment for unit serialization."""
    fields: dict[str, Any] = {
        "id": 11,
        "run_id": 5,
        "paragraph_id": _SHA_A,
        "section_position": 1,
        "kind": "paragraph",
        "paragraph_index": 0,
        "source_text": "We measured 42 samples.",
        "source_spans": [
            {"page_number": 1, "start_offset": 0, "end_offset": 11, "raw_text": "We measured"}
        ],
        "section_id": "sec-methods",
        "translated_text": "Мы измерили 42 образца.",
        "preservation_flags": _flags_json(),
        "warnings": [
            {
                "code": "numeric_invariant_warning",
                "message": "formatting-only change",
                "paragraph_id": _SHA_A,
            }
        ],
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
    }
    fields.update(overrides)
    return TranslatedSegment(**fields)  # type: ignore[arg-type]


def _build_app(read_service: Any, enqueue_service: Any) -> FastAPI:
    """Wire a test app with overridden translation service dependencies."""
    app = create_app()

    async def override_read_service() -> AsyncIterator[TranslationService]:
        yield read_service

    async def override_enqueue_service() -> AsyncIterator[TranslationService]:
        yield enqueue_service

    app.dependency_overrides[get_translation_service] = override_read_service
    app.dependency_overrides[get_translation_enqueue_service] = override_enqueue_service
    return app


async def _client_for(read_service: Any, enqueue_service: Any) -> AsyncClient:
    app = _build_app(read_service, enqueue_service)
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _mock_enqueue(result: TranslationEnqueueResult) -> AsyncMock:
    """Enqueue-service mock returning *result* and a serializable run."""
    enqueue = AsyncMock(spec=TranslationService)
    enqueue.enqueue_translation.return_value = result
    enqueue.get_run_for_document.return_value = _run(id=result.run_id)
    return enqueue


class TestTranslateEndpointUnit:
    """Routing, status codes and error mapping of POST translate."""

    async def test_new_run_returns_202_with_created_flag(self) -> None:
        enqueue = _mock_enqueue(TranslationEnqueueResult(run_id=5, created=True, segment_count=4))
        async with await _client_for(AsyncMock(spec=TranslationService), enqueue) as client:
            response = await client.post(_TRANSLATE_URL.format(doc=1, extr=2))
        assert response.status_code == 202
        payload = response.json()
        assert payload["created"] is True
        assert payload["run"]["id"] == 5
        assert payload["run"]["status"] == "pending"
        assert payload["run"]["segment_count"] == 4
        assert payload["run"]["translated_count"] == 0
        # Internal worker fields are never exposed.
        assert "processing_token" not in payload["run"]
        assert "lease_expires_at" not in payload["run"]
        assert "error_message" not in payload["run"]
        enqueue.enqueue_translation.assert_awaited_once_with(1, 2, glossary=())

    async def test_reused_active_run_returns_200(self) -> None:
        enqueue = _mock_enqueue(TranslationEnqueueResult(run_id=5, created=False, segment_count=4))
        async with await _client_for(AsyncMock(spec=TranslationService), enqueue) as client:
            response = await client.post(_TRANSLATE_URL.format(doc=1, extr=2))
        assert response.status_code == 200
        payload = response.json()
        assert payload["created"] is False
        assert payload["run"]["id"] == 5

    async def test_glossary_is_passed_as_dtos(self) -> None:
        enqueue = _mock_enqueue(TranslationEnqueueResult(run_id=5, created=True, segment_count=4))
        body = {
            "glossary": [
                {"source_term": "embedding", "target_term": "эмбеддинг"},
                {
                    "source_term": "accuracy",
                    "target_term": "точность",
                    "description": "keep context",
                    "case_sensitive": False,
                },
            ]
        }
        async with await _client_for(AsyncMock(spec=TranslationService), enqueue) as client:
            response = await client.post(_TRANSLATE_URL.format(doc=1, extr=2), json=body)
        assert response.status_code == 202
        expected = (
            GlossaryEntryDTO("embedding", "эмбеддинг", None, True),
            GlossaryEntryDTO("accuracy", "точность", "keep context", False),
        )
        enqueue.enqueue_translation.assert_awaited_once_with(1, 2, glossary=expected)

    async def test_malformed_glossary_body_is_422(self) -> None:
        enqueue = _mock_enqueue(TranslationEnqueueResult(run_id=5, created=True, segment_count=4))
        async with await _client_for(AsyncMock(spec=TranslationService), enqueue) as client:
            # Unknown field inside a glossary entry: rejected by the schema.
            bad_entry = await client.post(
                _TRANSLATE_URL.format(doc=1, extr=2),
                json={"glossary": [{"source_term": "a", "target_term": "b", "oops": 1}]},
            )
            # Unknown top-level field: rejected by the closed schema.
            bad_field = await client.post(
                _TRANSLATE_URL.format(doc=1, extr=2), json={"model": "gpt-x"}
            )
            # Empty term: rejected by the schema.
            empty_term = await client.post(
                _TRANSLATE_URL.format(doc=1, extr=2),
                json={"glossary": [{"source_term": "", "target_term": "b"}]},
            )
        assert bad_entry.status_code == 422
        assert bad_field.status_code == 422
        assert empty_term.status_code == 422
        enqueue.enqueue_translation.assert_not_awaited()

    @pytest.mark.parametrize(
        ("exc", "expected_status"),
        [
            (SourceArtifactNotFoundError("foreign or missing artifact"), 404),
            (InvalidSourceArtifactError("undeserializable artifact"), 422),
            (InvalidGlossaryError("conflicting duplicates"), 422),
            (InvalidTranslationRequestError("domain invariant violated"), 422),
            (ProviderConfigurationError("missing provider settings"), 503),
        ],
    )
    async def test_post_error_mapping(self, exc: Exception, expected_status: int) -> None:
        enqueue = AsyncMock(spec=TranslationService)
        enqueue.enqueue_translation.side_effect = exc
        async with await _client_for(AsyncMock(spec=TranslationService), enqueue) as client:
            response = await client.post(_TRANSLATE_URL.format(doc=1, extr=2))
        assert response.status_code == expected_status
        # The error body never embeds the internal exception message.
        assert str(exc) not in response.text


class TestTranslationRetrievalUnit:
    """Routing and error mapping of the three GET routes."""

    async def test_get_run_not_found_returns_404(self) -> None:
        read = AsyncMock(spec=TranslationService)
        read.get_run_for_document.return_value = None
        async with await _client_for(read, AsyncMock(spec=TranslationService)) as client:
            response = await client.get(_RUN_URL.format(doc=1, run=5))
        assert response.status_code == 404
        assert response.json()["detail"] == "Translation run not found."

    async def test_list_translations_scopes_to_extraction(self) -> None:
        read = AsyncMock(spec=TranslationService)
        read.list_runs_for_extraction.side_effect = SourceArtifactNotFoundError("foreign")
        async with await _client_for(read, AsyncMock(spec=TranslationService)) as client:
            response = await client.get(_TRANSLATIONS_URL.format(doc=1, extr=2))
        assert response.status_code == 404

    async def test_list_translations_returns_summaries(self) -> None:
        read = AsyncMock(spec=TranslationService)
        read.list_runs_for_extraction.return_value = [_run(id=6), _run(id=5)]
        async with await _client_for(read, AsyncMock(spec=TranslationService)) as client:
            response = await client.get(_TRANSLATIONS_URL.format(doc=1, extr=2))
        assert response.status_code == 200
        payload = response.json()
        assert payload["total"] == 2
        assert [item["id"] for item in payload["items"]] == [6, 5]
        # No translated-segment content and no internal fields in the listing.
        for item in payload["items"]:
            assert "processing_token" not in item
            assert "translated_text" not in item
            assert "source_text" not in item

    async def test_segments_pagination_validation(self) -> None:
        read = AsyncMock(spec=TranslationService)
        async with await _client_for(read, AsyncMock(spec=TranslationService)) as client:
            assert (
                await client.get(_SEGMENTS_URL.format(doc=1, run=5) + "?page=0")
            ).status_code == 422
            assert (
                await client.get(_SEGMENTS_URL.format(doc=1, run=5) + "?per_page=0")
            ).status_code == 422
            assert (
                await client.get(_SEGMENTS_URL.format(doc=1, run=5) + "?per_page=101")
            ).status_code == 422
        read.get_segments_page_for_document.assert_not_awaited()

    async def test_segments_not_found_returns_404(self) -> None:
        read = AsyncMock(spec=TranslationService)
        read.get_segments_page_for_document.return_value = None
        async with await _client_for(read, AsyncMock(spec=TranslationService)) as client:
            response = await client.get(_SEGMENTS_URL.format(doc=1, run=5))
        assert response.status_code == 404

    async def test_segments_serialization(self) -> None:
        read = AsyncMock(spec=TranslationService)
        read.get_segments_page_for_document.return_value = ([_segment()], 1)
        async with await _client_for(read, AsyncMock(spec=TranslationService)) as client:
            response = await client.get(_SEGMENTS_URL.format(doc=1, run=5) + "?page=2&per_page=1")
        assert response.status_code == 200
        payload = response.json()
        assert payload["total"] == 1
        assert payload["page"] == 2
        assert payload["per_page"] == 1
        item = payload["items"][0]
        assert item["paragraph_id"] == _SHA_A
        assert item["kind"] == "paragraph"
        assert item["section_position"] == 1
        assert item["paragraph_index"] == 0
        assert item["source_text"] == "We measured 42 samples."
        assert item["translated_text"] == "Мы измерили 42 образца."
        assert item["source_spans"] == [
            {"page_number": 1, "start_offset": 0, "end_offset": 11, "raw_text": "We measured"}
        ]
        assert item["preservation_flags"] == _flags_json()
        assert item["warnings"] == [
            {
                "code": "numeric_invariant_warning",
                "message": "formatting-only change",
                "paragraph_id": _SHA_A,
            }
        ]
        read.get_segments_page_for_document.assert_awaited_once_with(1, 5, page=2, per_page=1)

    async def test_get_run_exposes_safe_fields_only(self) -> None:
        read = AsyncMock(spec=TranslationService)
        read.get_run_for_document.return_value = _run(
            status="failed", error_code="validation_permanent"
        )
        async with await _client_for(read, AsyncMock(spec=TranslationService)) as client:
            response = await client.get(_RUN_URL.format(doc=1, run=5))
        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "failed"
        assert payload["error_code"] == "validation_permanent"
        assert "processing_token" not in payload
        assert "lease_expires_at" not in payload
        assert "error_message" not in payload
        assert "glossary" not in payload
        assert "provider_params" not in payload
        assert "input_sha256" not in payload


# ---------------------------------------------------------------------------
# PostgreSQL integration infrastructure
# ---------------------------------------------------------------------------


def _span(text: str, start: int = 0) -> SourceSpan:
    return SourceSpan(
        page_number=1, start_offset=start, end_offset=start + len(text), raw_text=text
    )


def _structured_payload() -> dict[str, Any]:
    """Two-section artifact: preamble (1 paragraph) + Methods (heading + 2
    paragraphs) — 4 expected segments in the total order of §4.3."""
    document = StructuredDocumentDTO(
        structurer_name="heuristic-segmenter",
        structurer_version="0.1.0",
        page_count=1,
        sections=(
            SectionDTO(
                section_id="sec-preamble",
                heading=None,
                heading_level=None,
                heading_span=None,
                classification=SectionClassificationDTO(
                    label="unclassified",
                    method="none",
                    evidence=ClassificationEvidence.NO_HEADING_PREAMBLE.value,
                ),
                paragraphs=(
                    ParagraphDTO(index=0, text="First paragraph.", spans=(_span("First"),)),
                ),
            ),
            SectionDTO(
                section_id="sec-methods",
                heading="Methods",
                heading_level=1,
                heading_span=_span("Methods"),
                classification=SectionClassificationDTO(
                    label="methods",
                    method="alias-map-1",
                    evidence=ClassificationEvidence.ALIAS_MATCH.value,
                ),
                paragraphs=(
                    ParagraphDTO(
                        index=0, text="We measured 42 samples.", spans=(_span("We measured"),)
                    ),
                    ParagraphDTO(index=1, text="Twelve runs.", spans=(_span("Twelve"),)),
                ),
            ),
        ),
        warnings=(),
    )
    return structured_document_to_json(document)


async def _create_document(session: AsyncSession, external_id: str) -> Document:
    """Insert and commit a paper -> document chain."""
    paper = Paper(source="openalex", external_id=external_id, title=f"Paper {external_id}")
    session.add(paper)
    await session.commit()
    checksum = _SHA_A if external_id == "W1" else "b" * 64
    document = Document(
        paper_id=paper.id,
        original_filename="paper.pdf",
        mime_type="application/pdf",
        file_size_bytes=12345,
        sha256_checksum=checksum,
        storage_key="aa/" + checksum + ".pdf",
    )
    session.add(document)
    await session.commit()
    return document


async def _create_artifact(session: AsyncSession, document: Document) -> StructuredExtraction:
    """Insert and commit an extraction + structured artifact chain."""
    extraction = ExtractionResult(
        document_id=document.id,
        parser_name="pypdf",
        parser_version="0.0.1",
        page_count=1,
        extracted_metadata={},
        pages=[{"page_number": 1, "text": "Hello"}],
        warnings=[],
    )
    session.add(extraction)
    await session.commit()
    artifact = StructuredExtraction(
        source_extraction_id=extraction.id,
        structurer_name="heuristic-segmenter",
        structurer_version="0.1.0",
        input_sha256=_SHA_A,
        structured_data=_structured_payload(),
        warnings=[],
    )
    session.add(artifact)
    await session.commit()
    return artifact


@pytest.fixture
async def pg_translation(
    pg_session: AsyncSession,
) -> AsyncIterator[_PgTranslation]:
    """API client wired to real translation services on the test database."""
    provider = FakeTranslationProvider()
    app = _build_app(TranslationService(pg_session), TranslationService(pg_session, provider))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, provider, TranslationService(pg_session, provider), pg_session
    app.dependency_overrides.clear()


class TestTranslateEndpointIntegration:
    """Enqueue behavior against the real migrated PostgreSQL database."""

    async def test_post_translate_creates_new_run_without_provider_call(
        self, pg_translation: _PgTranslation
    ) -> None:
        client, provider, _, session = pg_translation
        document = await _create_document(session, "W1")
        artifact = await _create_artifact(session, document)

        response = await client.post(
            _TRANSLATE_URL.format(doc=document.id, extr=artifact.id), json={}
        )
        assert response.status_code == 202
        payload = response.json()
        assert payload["created"] is True
        run = payload["run"]
        assert run["status"] == "pending"
        assert run["segment_count"] == 4
        assert run["translated_count"] == 0
        assert run["provider_name"] == "fake"
        assert run["provider_version"] == "0.0.0"
        assert run["model_name"] == "fake-model"
        assert run["source_language"] == "en"
        assert run["target_language"] == "ru"
        assert run["source_extraction_id"] == artifact.source_extraction_id
        # The enqueue never calls the provider synchronously (§12).
        assert provider.calls == []

    async def test_post_translate_reuses_active_run(self, pg_translation: _PgTranslation) -> None:
        client, _, _, session = pg_translation
        document = await _create_document(session, "W1")
        artifact = await _create_artifact(session, document)
        url = _TRANSLATE_URL.format(doc=document.id, extr=artifact.id)

        first = await client.post(url)
        second = await client.post(url)
        assert first.status_code == 202 and first.json()["created"] is True
        assert second.status_code == 200 and second.json()["created"] is False
        assert second.json()["run"]["id"] == first.json()["run"]["id"]

        repo = TranslationRepository(session)
        runs = await repo.list_for_extraction(artifact.source_extraction_id)
        assert len(runs) == 1

    async def test_post_translate_after_terminal_failed_creates_new_run(
        self, pg_translation: _PgTranslation
    ) -> None:
        client, _, _, session = pg_translation
        document = await _create_document(session, "W1")
        artifact = await _create_artifact(session, document)
        url = _TRANSLATE_URL.format(doc=document.id, extr=artifact.id)

        first = await client.post(url)
        first_run_id = first.json()["run"]["id"]
        # Drive the first run to a terminal failed state (§8.2.2).
        await session.execute(
            update(TranslationRun)
            .where(TranslationRun.id == first_run_id)
            .values(status="failed", error_code="validation_permanent", error_message="x")
        )
        await session.commit()

        second = await client.post(url)
        assert second.status_code == 202
        assert second.json()["created"] is True
        assert second.json()["run"]["id"] != first_run_id

    async def test_post_translate_ownership_checks(self, pg_translation: _PgTranslation) -> None:
        client, _, _, session = pg_translation
        document_a = await _create_document(session, "W1")
        document_b = await _create_document(session, "W2")
        artifact = await _create_artifact(session, document_a)
        # Ids captured up front: a failed service phase rolls back the test
        # session, which expires every loaded ORM instance.
        doc_a_id = document_a.id
        doc_b_id = document_b.id
        artifact_id = artifact.id

        # The artifact belongs to document A: enqueuing under document B (or
        # a missing document/artifact) fails identically — ownership never
        # leaks (§8.2).
        foreign = await client.post(_TRANSLATE_URL.format(doc=doc_b_id, extr=artifact_id))
        missing = await client.post(_TRANSLATE_URL.format(doc=doc_a_id, extr=999999))
        missing_doc = await client.post(_TRANSLATE_URL.format(doc=999999, extr=artifact_id))
        assert foreign.status_code == 404
        assert missing.status_code == 404
        assert missing_doc.status_code == 404

    async def test_post_translate_invalid_glossary_returns_422(
        self, pg_translation: _PgTranslation
    ) -> None:
        client, _, _, session = pg_translation
        document = await _create_document(session, "W1")
        artifact = await _create_artifact(session, document)
        conflicting = {
            "glossary": [
                {"source_term": "embedding", "target_term": "эмбеддинг"},
                {"source_term": "embedding", "target_term": "вложение"},
            ]
        }
        response = await client.post(
            _TRANSLATE_URL.format(doc=document.id, extr=artifact.id), json=conflicting
        )
        assert response.status_code == 422


class TestTranslationRetrievalIntegration:
    """Run listing/status and segment retrieval against real PostgreSQL."""

    async def test_list_translations_newest_first_without_content(
        self, pg_translation: _PgTranslation
    ) -> None:
        client, _, _, session = pg_translation
        document = await _create_document(session, "W1")
        artifact = await _create_artifact(session, document)
        translate_url = _TRANSLATE_URL.format(doc=document.id, extr=artifact.id)

        first = await client.post(translate_url)
        first_id = first.json()["run"]["id"]
        await session.execute(
            update(TranslationRun)
            .where(TranslationRun.id == first_id)
            .values(status="failed", error_code="validation_permanent", error_message="x")
        )
        await session.commit()
        second = await client.post(translate_url)
        second_id = second.json()["run"]["id"]

        response = await client.get(_TRANSLATIONS_URL.format(doc=document.id, extr=artifact.id))
        assert response.status_code == 200
        payload = response.json()
        assert payload["total"] == 2
        # Newest first: the historical re-run precedes the old terminal run.
        assert [item["id"] for item in payload["items"]] == [second_id, first_id]
        for item in payload["items"]:
            assert "processing_token" not in item
            assert "translated_text" not in item

    async def test_list_translations_foreign_or_missing_extraction_404(
        self, pg_translation: _PgTranslation
    ) -> None:
        client, _, _, session = pg_translation
        document_a = await _create_document(session, "W1")
        document_b = await _create_document(session, "W2")
        artifact = await _create_artifact(session, document_a)
        # Ids captured up front: the failed phases roll back the test session
        # and expire every loaded ORM instance.
        doc_a_id = document_a.id
        doc_b_id = document_b.id
        artifact_id = artifact.id

        foreign = await client.get(_TRANSLATIONS_URL.format(doc=doc_b_id, extr=artifact_id))
        missing = await client.get(_TRANSLATIONS_URL.format(doc=doc_a_id, extr=999999))
        assert foreign.status_code == 404
        assert missing.status_code == 404

    async def test_get_translation_run_hides_worker_internals(
        self, pg_translation: _PgTranslation
    ) -> None:
        client, _, _, session = pg_translation
        document = await _create_document(session, "W1")
        artifact = await _create_artifact(session, document)
        post = await client.post(_TRANSLATE_URL.format(doc=document.id, extr=artifact.id))
        run_id = post.json()["run"]["id"]
        # Simulate a claimed run: worker internals exist in the row but must
        # never surface through the API.
        await session.execute(
            update(TranslationRun)
            .where(TranslationRun.id == run_id)
            .values(status="processing", processing_token="secret-token", attempts=1)
        )
        await session.commit()

        response = await client.get(_RUN_URL.format(doc=document.id, run=run_id))
        assert response.status_code == 200
        payload = response.json()
        assert payload["id"] == run_id
        assert payload["status"] == "processing"
        assert payload["attempts"] == 1
        assert payload["error_code"] is None
        assert "processing_token" not in payload
        assert "lease_expires_at" not in payload
        assert "error_message" not in payload

    async def test_get_translation_run_foreign_or_missing_404(
        self, pg_translation: _PgTranslation
    ) -> None:
        client, _, _, session = pg_translation
        document_a = await _create_document(session, "W1")
        document_b = await _create_document(session, "W2")
        artifact = await _create_artifact(session, document_a)
        post = await client.post(_TRANSLATE_URL.format(doc=document_a.id, extr=artifact.id))
        run_id = post.json()["run"]["id"]

        foreign = await client.get(_RUN_URL.format(doc=document_b.id, run=run_id))
        missing = await client.get(_RUN_URL.format(doc=document_a.id, run=999999))
        assert foreign.status_code == 404
        assert missing.status_code == 404

    async def test_segments_pagination_order_and_payload(
        self, pg_translation: _PgTranslation
    ) -> None:
        client, provider, service, session = pg_translation
        document = await _create_document(session, "W1")
        artifact = await _create_artifact(session, document)
        post = await client.post(_TRANSLATE_URL.format(doc=document.id, extr=artifact.id))
        run_id = post.json()["run"]["id"]

        # Translate all four segments through the service (the worker's path;
        # the API itself never translates synchronously).
        extraction_id = artifact.source_extraction_id
        expected_order = [
            ("sec-preamble", SegmentKind.PARAGRAPH.value, 0),
            ("sec-methods", SegmentKind.HEADING.value, -1),
            ("sec-methods", SegmentKind.PARAGRAPH.value, 0),
            ("sec-methods", SegmentKind.PARAGRAPH.value, 1),
        ]
        for section_id, kind, index in expected_order:
            paragraph_id = compute_paragraph_id(extraction_id, section_id, kind, index)
            await service.translate_segment(run_id, paragraph_id)
        assert len(provider.calls) == 4

        segments_url = _SEGMENTS_URL.format(doc=document.id, run=run_id)
        page1 = await client.get(segments_url + "?page=1&per_page=2")
        page2 = await client.get(segments_url + "?page=2&per_page=2")
        assert page1.status_code == 200
        assert page2.status_code == 200
        first_payload = page1.json()
        second_payload = page2.json()
        assert first_payload["total"] == 4
        assert first_payload["page"] == 1
        assert first_payload["per_page"] == 2

        # Deterministic total order §4.3: (section_position, paragraph_index),
        # heading first inside its section.
        positions = [
            (item["section_position"], item["paragraph_index"])
            for item in first_payload["items"] + second_payload["items"]
        ]
        assert positions == [(0, 0), (1, -1), (1, 0), (1, 1)]

        item = first_payload["items"][1]
        assert item["kind"] == "heading"
        assert item["source_text"] == "Methods"
        assert item["translated_text"] == "Перевод: Methods"
        assert item["source_spans"] == [
            {"page_number": 1, "start_offset": 0, "end_offset": 7, "raw_text": "Methods"}
        ]
        assert item["preservation_flags"] == _flags_json()
        assert item["warnings"] == []
        # A page beyond the end is a valid empty page, never an error.
        beyond = await client.get(segments_url + "?page=3&per_page=2")
        assert beyond.status_code == 200
        assert beyond.json()["items"] == []

    async def test_segments_foreign_document_404(self, pg_translation: _PgTranslation) -> None:
        client, _, _, session = pg_translation
        document_a = await _create_document(session, "W1")
        document_b = await _create_document(session, "W2")
        artifact = await _create_artifact(session, document_a)
        post = await client.post(_TRANSLATE_URL.format(doc=document_a.id, extr=artifact.id))
        run_id = post.json()["run"]["id"]

        foreign = await client.get(_SEGMENTS_URL.format(doc=document_b.id, run=run_id))
        missing = await client.get(_SEGMENTS_URL.format(doc=document_a.id, run=999999))
        assert foreign.status_code == 404
        assert missing.status_code == 404
