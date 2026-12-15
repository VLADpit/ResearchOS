"""Integration tests for :class:`TranslationService` (Task 06.5).

Runs against the dedicated migrated PostgreSQL test database (``pg_session``
fixture, no SQLite) with a fake :class:`TranslationProvider` — no real LLM API
is ever called. The fake also asserts the §9 transaction rule from the inside:
no database transaction may be open while a provider call is in flight.
"""

import logging
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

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
    TranslationWarningCode,
    TranslationWarningDTO,
    compute_paragraph_id,
    compute_snapshot_sha256,
)
from researchos.documents.translation.exceptions import (
    InvalidSourceArtifactError,
    ProviderConfigurationError,
    ProviderRateLimitedError,
    ProviderResponseError,
    ProviderServerError,
    ProviderTimeoutError,
    ProviderTransportError,
    SourceArtifactNotFoundError,
    TranslationRunErrorCode,
    TranslationRunNotFoundError,
    TranslationSegmentNotFoundError,
    TranslationSegmentRejectedError,
    run_error_code,
)
from researchos.documents.translation.glossary import (
    GlossaryEntryDTO,
    glossary_entry_to_json,
    normalize_glossary,
)
from researchos.documents.translation.models import SegmentKind, TranslationRun
from researchos.documents.translation.providers.base import (
    TranslationProvider,
    TranslationSegmentRequest,
)
from researchos.documents.translation.repository import TranslationRepository
from researchos.documents.translation.service import TranslationService
from researchos.papers.models import Paper

_SHA_A = "a" * 64


def _flags() -> PreservationFlagsDTO:
    return PreservationFlagsDTO(
        numbers_preserved=True,
        citations_preserved=True,
        formulas_preserved=True,
        unicode_preserved=True,
    )


class FakeTranslationProvider(TranslationProvider):
    """Configurable fake provider recording every request (§7.1 contract).

    When given a session, every call asserts that no database transaction is
    open — the §9 rule enforced from the provider's side.
    """

    def __init__(self, session: AsyncSession | None = None) -> None:
        self._session = session
        self.calls: list[TranslationSegmentRequest] = []
        self.responses: dict[str, TranslationSegmentDTO] = {}
        self.errors: dict[str, Exception] = {}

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
        if self._session is not None:
            assert not self._session.in_transaction(), (
                "no database transaction may be open during a provider call"
            )
        self.calls.append(request)
        error = self.errors.get(request.paragraph_id)
        if error is not None:
            raise error
        response = self.responses.get(request.paragraph_id)
        if response is not None:
            return response
        return TranslationSegmentDTO(
            paragraph_id=request.paragraph_id,
            translated_text=f"Перевод: {request.text}",
            preservation=_flags(),
            warnings=(),
        )


def _span(text: str, start: int = 0) -> SourceSpan:
    return SourceSpan(
        page_number=1, start_offset=start, end_offset=start + len(text), raw_text=text
    )


def _build_structured_document() -> StructuredDocumentDTO:
    """A three-section artifact: preamble (2 paragraphs), Methods (heading +
    1 paragraph) and a heading-only Conclusion — 5 expected segments (§4.3)."""
    return StructuredDocumentDTO(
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
                    ParagraphDTO(
                        index=0, text="First preamble paragraph.", spans=(_span("First"),)
                    ),
                    ParagraphDTO(
                        index=1, text="Second preamble paragraph.", spans=(_span("Second"),)
                    ),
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
                ),
            ),
            SectionDTO(
                section_id="sec-conclusion",
                heading="Conclusion",
                heading_level=1,
                heading_span=_span("Conclusion"),
                classification=SectionClassificationDTO(
                    label="conclusion",
                    method="alias-map-1",
                    evidence=ClassificationEvidence.ALIAS_MATCH.value,
                ),
                paragraphs=(),
            ),
        ),
        warnings=(),
    )


def structured_empty_document() -> StructuredDocumentDTO:
    """An artifact with no sections at all: zero expected segments."""
    return StructuredDocumentDTO(
        structurer_name="heuristic-segmenter",
        structurer_version="0.1.0",
        page_count=1,
        sections=(),
        warnings=(),
    )


async def _create_document(pg_session: AsyncSession, external_id: str = "W1") -> Document:
    paper = Paper(source="openalex", external_id=external_id, title=f"Paper {external_id}")
    pg_session.add(paper)
    await pg_session.commit()
    document = Document(
        paper_id=paper.id,
        original_filename="paper.pdf",
        mime_type="application/pdf",
        file_size_bytes=12345,
        sha256_checksum=_SHA_A if external_id == "W1" else "b" * 64,
        storage_key="aa/" + _SHA_A + ".pdf",
    )
    pg_session.add(document)
    await pg_session.commit()
    return document


async def _create_artifact(
    pg_session: AsyncSession,
    document: Document,
    structured: StructuredDocumentDTO | None = None,
    structured_data: dict[str, Any] | None = None,
) -> StructuredExtraction:
    extraction = ExtractionResult(
        document_id=document.id,
        parser_name="pypdf",
        parser_version="0.0.1",
        page_count=1,
        extracted_metadata={},
        pages=[{"page_number": 1, "text": "Hello"}],
        warnings=[],
    )
    pg_session.add(extraction)
    await pg_session.commit()
    payload = (
        structured_data
        if structured_data is not None
        else structured_document_to_json(structured or _build_structured_document())
    )
    artifact = StructuredExtraction(
        source_extraction_id=extraction.id,
        structurer_name="heuristic-segmenter",
        structurer_version="0.1.0",
        input_sha256=_SHA_A,
        structured_data=payload,
        warnings=[],
    )
    pg_session.add(artifact)
    await pg_session.commit()
    return artifact


async def _translated_count(pg_session: AsyncSession, run_id: int) -> int:
    value = await pg_session.scalar(
        select(TranslationRun.translated_count).where(TranslationRun.id == run_id)
    )
    assert value is not None
    return value


def _pid(extraction_id: int, section_id: str, kind: str, index: int) -> str:
    """The §4.2 identity key of one segment of the test artifact."""
    return compute_paragraph_id(extraction_id, section_id, kind, index)


class TestEnqueue:
    async def test_enqueue_creates_new_run(self, pg_session: AsyncSession) -> None:
        document = await _create_document(pg_session)
        artifact = await _create_artifact(pg_session, document)
        provider = FakeTranslationProvider(pg_session)
        service = TranslationService(pg_session, provider)
        glossary = (
            GlossaryEntryDTO(source_term="embedding", target_term="эмбеддинг", description=None),
            GlossaryEntryDTO(source_term="accuracy", target_term="точность", description=None),
        )

        result = await service.enqueue_translation(document.id, artifact.id, glossary=glossary)
        assert result.created is True
        # preamble(2) + Methods heading + Methods paragraph + Conclusion heading = 5.
        assert result.segment_count == 5

        repo = TranslationRepository(pg_session)
        run = await repo.get_by_id(result.run_id)
        assert run is not None
        assert run.status == "pending"
        assert run.provider_name == "fake"
        assert run.provider_version == "0.0.0"
        assert run.model_name == "fake-model"
        assert run.source_language == "en" and run.target_language == "ru"
        assert run.segment_count == 5
        assert run.translated_count == 0
        # Glossary snapshot persisted in normalized (sorted) order.
        normalized = normalize_glossary(glossary)
        assert [entry["source_term"] for entry in run.glossary] == ["accuracy", "embedding"]
        assert run.glossary == [glossary_entry_to_json(entry) for entry in normalized]
        # Hashes follow the canonical encoding strictly (§8.2, §8.2.1).
        assert run.glossary_sha256 == compute_snapshot_sha256(
            [glossary_entry_to_json(entry) for entry in normalized]
        )
        assert run.provider_params == provider.generation_params()
        assert run.provider_params_sha256 == compute_snapshot_sha256(provider.generation_params())
        assert len(run.input_sha256) == 64
        assert provider.calls == []

    async def test_enqueue_reuses_active_run(self, pg_session: AsyncSession) -> None:
        document = await _create_document(pg_session)
        artifact = await _create_artifact(pg_session, document)
        provider = FakeTranslationProvider(pg_session)
        service = TranslationService(pg_session, provider)

        first = await service.enqueue_translation(document.id, artifact.id)
        second = await service.enqueue_translation(document.id, artifact.id)
        assert first.created is True
        assert second.created is False
        assert second.run_id == first.run_id

        repo = TranslationRepository(pg_session)
        assert len(await repo.list_for_extraction(artifact.source_extraction_id)) == 1

    async def test_enqueue_rejects_foreign_or_missing_artifact(
        self, pg_session: AsyncSession
    ) -> None:
        document_a = await _create_document(pg_session, "W1")
        document_b = await _create_document(pg_session, "W2")
        artifact = await _create_artifact(pg_session, document_a)
        provider = FakeTranslationProvider(pg_session)
        service = TranslationService(pg_session, provider)
        # Ids captured up front: a failed service phase rolls back the
        # session, which expires every loaded ORM instance.
        doc_a_id = document_a.id
        doc_b_id = document_b.id
        artifact_id = artifact.id
        source_extraction_id = artifact.source_extraction_id

        # The artifact belongs to document A: enqueuing it under document B
        # (or a missing document/extraction) fails identically — ownership
        # never leaks.
        with pytest.raises(SourceArtifactNotFoundError):
            await service.enqueue_translation(doc_b_id, artifact_id)
        with pytest.raises(SourceArtifactNotFoundError):
            await service.enqueue_translation(doc_a_id, 999999)
        with pytest.raises(SourceArtifactNotFoundError):
            await service.enqueue_translation(999999, artifact_id)

        repo = TranslationRepository(pg_session)
        assert await repo.list_for_extraction(source_extraction_id) == []

    async def test_enqueue_empty_document(self, pg_session: AsyncSession) -> None:
        document = await _create_document(pg_session)
        artifact = await _create_artifact(
            pg_session, document, structured=structured_empty_document()
        )
        provider = FakeTranslationProvider(pg_session)
        service = TranslationService(pg_session, provider)

        result = await service.enqueue_translation(document.id, artifact.id)
        assert result.created is True
        assert result.segment_count == 0
        repo = TranslationRepository(pg_session)
        run = await repo.get_by_id(result.run_id)
        assert run is not None and run.segment_count == 0

    async def test_enqueue_invalid_artifact_payload(self, pg_session: AsyncSession) -> None:
        document = await _create_document(pg_session)
        artifact = await _create_artifact(pg_session, document, structured_data={"bogus": True})
        provider = FakeTranslationProvider(pg_session)
        service = TranslationService(pg_session, provider)

        with pytest.raises(InvalidSourceArtifactError):
            await service.enqueue_translation(document.id, artifact.id)
        assert run_error_code(InvalidSourceArtifactError("x")) == (
            TranslationRunErrorCode.INVALID_SOURCE_ARTIFACT
        )


class TestTranslateSegment:
    async def test_successful_translation_persists(self, pg_session: AsyncSession) -> None:
        document = await _create_document(pg_session)
        artifact = await _create_artifact(pg_session, document)
        provider = FakeTranslationProvider(pg_session)
        service = TranslationService(pg_session, provider)
        enqueue = await service.enqueue_translation(document.id, artifact.id)

        methods_pid = _pid(
            artifact.source_extraction_id, "sec-methods", SegmentKind.PARAGRAPH.value, 0
        )
        result = await service.translate_segment(enqueue.run_id, methods_pid)
        assert result.inserted is True
        assert result.paragraph_id == methods_pid
        assert result.translated_text == "Перевод: We measured 42 samples."

        repo = TranslationRepository(pg_session)
        segment = await repo.get_segment(enqueue.run_id, methods_pid)
        assert segment is not None
        assert segment.source_text == "We measured 42 samples."
        assert segment.translated_text == "Перевод: We measured 42 samples."
        assert segment.section_id == "sec-methods"
        assert segment.section_position == 1
        assert segment.kind == SegmentKind.PARAGRAPH.value
        assert segment.paragraph_index == 0
        # Provenance spans carried verbatim (§4.4).
        assert segment.source_spans == [
            {"page_number": 1, "start_offset": 0, "end_offset": 11, "raw_text": "We measured"}
        ]
        assert segment.preservation_flags == {
            "numbers_preserved": True,
            "citations_preserved": True,
            "formulas_preserved": True,
            "unicode_preserved": True,
        }
        assert await repo.count_segments(enqueue.run_id) == 1
        assert await _translated_count(pg_session, enqueue.run_id) == 1

    async def test_context_and_glossary_passed_to_provider(self, pg_session: AsyncSession) -> None:
        document = await _create_document(pg_session)
        artifact = await _create_artifact(pg_session, document)
        provider = FakeTranslationProvider(pg_session)
        service = TranslationService(pg_session, provider)
        glossary = (
            GlossaryEntryDTO(source_term="embedding", target_term="эмбеддинг", description=None),
            GlossaryEntryDTO(source_term="accuracy", target_term="точность", description=None),
        )
        enqueue = await service.enqueue_translation(document.id, artifact.id, glossary=glossary)

        methods_pid = _pid(
            artifact.source_extraction_id, "sec-methods", SegmentKind.PARAGRAPH.value, 0
        )
        await service.translate_segment(enqueue.run_id, methods_pid)
        assert len(provider.calls) == 1
        request = provider.calls[0]
        assert request.paragraph_id == methods_pid
        assert request.kind == SegmentKind.PARAGRAPH.value
        assert request.text == "We measured 42 samples."
        assert request.source_language == "en" and request.target_language == "ru"
        context = request.context
        assert context is not None
        # Neighbors follow the total order of §4.3: the heading precedes its
        # paragraph, the next section's heading follows the last paragraph.
        assert context.section_heading == "Methods"
        assert context.section_label == "methods"
        assert context.previous_paragraph_text == "Methods"
        assert context.next_paragraph_text == "Conclusion"
        # First translation of the run: no rolling translation yet.
        assert context.prev_translated_text is None
        # The normalized glossary snapshot reaches the provider (§6.1).
        assert request.glossary == normalize_glossary(glossary)

    async def test_rolling_prev_translated_text_read_from_db(
        self, pg_session: AsyncSession
    ) -> None:
        document = await _create_document(pg_session)
        artifact = await _create_artifact(pg_session, document)
        provider = FakeTranslationProvider(pg_session)
        service = TranslationService(pg_session, provider)
        enqueue = await service.enqueue_translation(document.id, artifact.id)

        methods_pid = _pid(
            artifact.source_extraction_id, "sec-methods", SegmentKind.PARAGRAPH.value, 0
        )
        conclusion_pid = _pid(
            artifact.source_extraction_id, "sec-conclusion", SegmentKind.HEADING.value, -1
        )
        await service.translate_segment(enqueue.run_id, methods_pid)
        await service.translate_segment(enqueue.run_id, conclusion_pid)

        conclusion_request = provider.calls[1]
        context = conclusion_request.context
        assert context is not None
        # The neighbor is source text; the rolling translation is the
        # committed text of the preceding segment, read fresh from PostgreSQL
        # immediately before the call (§4.1).
        assert context.previous_paragraph_text == "We measured 42 samples."
        assert context.next_paragraph_text is None
        assert context.prev_translated_text == "Перевод: We measured 42 samples."

    async def test_total_order_of_persisted_segments(self, pg_session: AsyncSession) -> None:
        document = await _create_document(pg_session)
        artifact = await _create_artifact(pg_session, document)
        provider = FakeTranslationProvider(pg_session)
        service = TranslationService(pg_session, provider)
        enqueue = await service.enqueue_translation(document.id, artifact.id)

        extraction_id = artifact.source_extraction_id
        # Translated deliberately out of order; persistence must still read
        # back in the total order of §4.3.
        order = [
            ("sec-conclusion", SegmentKind.HEADING.value, -1),
            ("sec-methods", SegmentKind.PARAGRAPH.value, 0),
            ("sec-preamble", SegmentKind.PARAGRAPH.value, 1),
            ("sec-methods", SegmentKind.HEADING.value, -1),
            ("sec-preamble", SegmentKind.PARAGRAPH.value, 0),
        ]
        for section_id, kind, index in order:
            await service.translate_segment(
                enqueue.run_id, _pid(extraction_id, section_id, kind, index)
            )

        repo = TranslationRepository(pg_session)
        segments = await repo.list_segments(enqueue.run_id)
        assert [(s.section_position, s.paragraph_index) for s in segments] == [
            (0, 0),
            (0, 1),
            (1, -1),
            (1, 0),
            (2, -1),
        ]
        assert await _translated_count(pg_session, enqueue.run_id) == 5

    async def test_hard_validation_error_not_persisted(self, pg_session: AsyncSession) -> None:
        document = await _create_document(pg_session)
        artifact = await _create_artifact(pg_session, document)
        provider = FakeTranslationProvider(pg_session)
        service = TranslationService(pg_session, provider)
        enqueue = await service.enqueue_translation(document.id, artifact.id)

        methods_pid = _pid(
            artifact.source_extraction_id, "sec-methods", SegmentKind.PARAGRAPH.value, 0
        )
        # The provider echoes a foreign paragraph_id and empty text: both are
        # hard validation errors (§5.2).
        provider.responses[methods_pid] = TranslationSegmentDTO(
            paragraph_id="f" * 64,
            translated_text="",
            preservation=_flags(),
            warnings=(),
        )
        with pytest.raises(TranslationSegmentRejectedError) as exc_info:
            await service.translate_segment(enqueue.run_id, methods_pid)
        assert exc_info.value.paragraph_id == methods_pid
        assert {issue.code for issue in exc_info.value.errors} == {
            "paragraph_id_mismatch",
            "empty_translated_text",
        }
        # Nothing persisted: no segment, no counter movement.
        repo = TranslationRepository(pg_session)
        assert await repo.count_segments(enqueue.run_id) == 0
        assert await _translated_count(pg_session, enqueue.run_id) == 0
        assert run_error_code(exc_info.value) == TranslationRunErrorCode.VALIDATION_PERMANENT

    async def test_warnings_do_not_block_persistence(self, pg_session: AsyncSession) -> None:
        document = await _create_document(pg_session)
        artifact = await _create_artifact(pg_session, document)
        provider = FakeTranslationProvider(pg_session)
        service = TranslationService(pg_session, provider)
        enqueue = await service.enqueue_translation(document.id, artifact.id)

        methods_pid = _pid(
            artifact.source_extraction_id, "sec-methods", SegmentKind.PARAGRAPH.value, 0
        )
        provider.responses[methods_pid] = TranslationSegmentDTO(
            paragraph_id=methods_pid,
            translated_text="Перевод с предупреждениями",
            preservation=_flags(),
            warnings=(
                TranslationWarningDTO(
                    code=TranslationWarningCode.NUMERIC_INVARIANT_WARNING,
                    message="numeric tokens need review",
                    paragraph_id=methods_pid,
                ),
            ),
        )
        result = await service.translate_segment(enqueue.run_id, methods_pid)
        # Warnings never reject a segment (§5.2): the result persists.
        assert result.inserted is True
        assert result.warnings == provider.responses[methods_pid].warnings

        repo = TranslationRepository(pg_session)
        segment = await repo.get_segment(enqueue.run_id, methods_pid)
        assert segment is not None
        assert segment.warnings == [
            {
                "code": "numeric_invariant_warning",
                "message": "numeric tokens need review",
                "paragraph_id": methods_pid,
            }
        ]
        assert await _translated_count(pg_session, enqueue.run_id) == 1

    async def test_idempotent_reprocessing_no_http(self, pg_session: AsyncSession) -> None:
        document = await _create_document(pg_session)
        artifact = await _create_artifact(pg_session, document)
        provider = FakeTranslationProvider(pg_session)
        service = TranslationService(pg_session, provider)
        enqueue = await service.enqueue_translation(document.id, artifact.id)

        methods_pid = _pid(
            artifact.source_extraction_id, "sec-methods", SegmentKind.PARAGRAPH.value, 0
        )
        first = await service.translate_segment(enqueue.run_id, methods_pid)
        assert first.inserted is True
        assert len(provider.calls) == 1

        # A different answer is now configured, but the persisted immutable
        # result must win: no provider call, no overwrite, no counter change.
        provider.responses[methods_pid] = TranslationSegmentDTO(
            paragraph_id=methods_pid,
            translated_text="Другой текст",
            preservation=_flags(),
            warnings=(),
        )
        second = await service.translate_segment(enqueue.run_id, methods_pid)
        assert second.inserted is False
        assert second.translated_text == "Перевод: We measured 42 samples."
        assert len(provider.calls) == 1

        repo = TranslationRepository(pg_session)
        segment = await repo.get_segment(enqueue.run_id, methods_pid)
        assert segment is not None
        assert segment.translated_text == "Перевод: We measured 42 samples."
        assert await repo.count_segments(enqueue.run_id) == 1
        assert await _translated_count(pg_session, enqueue.run_id) == 1

    async def test_unknown_run_and_segment_errors(self, pg_session: AsyncSession) -> None:
        document = await _create_document(pg_session)
        artifact = await _create_artifact(pg_session, document)
        provider = FakeTranslationProvider(pg_session)
        service = TranslationService(pg_session, provider)
        enqueue = await service.enqueue_translation(document.id, artifact.id)

        with pytest.raises(TranslationRunNotFoundError):
            await service.translate_segment(999999, "a" * 64)
        with pytest.raises(TranslationSegmentNotFoundError):
            await service.translate_segment(enqueue.run_id, "f" * 64)
        assert provider.calls == []

    async def test_no_open_transaction_during_http_call(self, pg_session: AsyncSession) -> None:
        # FakeTranslationProvider already asserts ``not session.in_transaction()``
        # on every call, so a passing run proves the §9 rule for both the
        # rolling-context read and the persistence phases.
        document = await _create_document(pg_session)
        artifact = await _create_artifact(pg_session, document)
        provider = FakeTranslationProvider(pg_session)
        service = TranslationService(pg_session, provider)
        enqueue = await service.enqueue_translation(document.id, artifact.id)

        assert not pg_session.in_transaction()
        methods_pid = _pid(
            artifact.source_extraction_id, "sec-methods", SegmentKind.PARAGRAPH.value, 0
        )
        result = await service.translate_segment(enqueue.run_id, methods_pid)
        assert result.inserted is True
        # The service leaves no dangling transaction behind either.
        assert not pg_session.in_transaction()

    async def test_caller_transaction_rollback(self, pg_session: AsyncSession) -> None:
        document = await _create_document(pg_session)
        artifact = await _create_artifact(pg_session, document)
        # No session-bound fake here: this test deliberately holds a caller
        # transaction across the provider call, where the §9 no-open-transaction
        # rule is the caller's explicit choice, not the service's default path.
        provider = FakeTranslationProvider()
        service = TranslationService(pg_session, provider)
        enqueue = await service.enqueue_translation(document.id, artifact.id)
        run_id = enqueue.run_id

        methods_pid = _pid(
            artifact.source_extraction_id, "sec-methods", SegmentKind.PARAGRAPH.value, 0
        )
        # The caller holds the transaction: every service phase joins it and
        # the caller's rollback removes the segment and its counter increment
        # together (the enqueued run row, committed earlier, survives).
        with pytest.raises(RuntimeError, match="simulated"):
            async with pg_session.begin():
                await service.translate_segment(run_id, methods_pid)
                raise RuntimeError("simulated caller failure")

        repo = TranslationRepository(pg_session)
        assert await repo.count_segments(run_id) == 0
        assert await _translated_count(pg_session, run_id) == 0
        assert await repo.get_by_id(run_id) is not None

    @pytest.mark.parametrize(
        ("error", "expected"),
        [
            (
                ProviderConfigurationError("bad configuration"),
                TranslationRunErrorCode.PROVIDER_CONFIGURATION,
            ),
            (ProviderTimeoutError("timed out"), TranslationRunErrorCode.PROVIDER_TRANSIENT),
            (ProviderTransportError("unreachable"), TranslationRunErrorCode.PROVIDER_TRANSIENT),
            (ProviderRateLimitedError("rate limited"), TranslationRunErrorCode.PROVIDER_TRANSIENT),
            (
                ProviderServerError("boom", status_code=500),
                TranslationRunErrorCode.PROVIDER_TRANSIENT,
            ),
            (
                ProviderResponseError("malformed"),
                TranslationRunErrorCode.PROVIDER_RESPONSE_MALFORMED,
            ),
            (ValueError("plain error"), None),
        ],
    )
    async def test_provider_errors_map_and_do_not_persist(
        self,
        pg_session: AsyncSession,
        error: Exception,
        expected: TranslationRunErrorCode | None,
    ) -> None:
        document = await _create_document(pg_session)
        artifact = await _create_artifact(pg_session, document)
        provider = FakeTranslationProvider(pg_session)
        service = TranslationService(pg_session, provider)
        enqueue = await service.enqueue_translation(document.id, artifact.id)

        methods_pid = _pid(
            artifact.source_extraction_id, "sec-methods", SegmentKind.PARAGRAPH.value, 0
        )
        provider.errors[methods_pid] = error
        # Provider errors propagate unchanged (the worker owns retries); the
        # failed call never persists a segment or moves the counter.
        with pytest.raises(type(error)):
            await service.translate_segment(enqueue.run_id, methods_pid)
        assert run_error_code(error) == expected

        repo = TranslationRepository(pg_session)
        assert await repo.count_segments(enqueue.run_id) == 0
        assert await _translated_count(pg_session, enqueue.run_id) == 0

    async def test_no_secrets_or_document_content_in_errors_and_logs(
        self, pg_session: AsyncSession, caplog: pytest.LogCaptureFixture
    ) -> None:
        document = await _create_document(pg_session)
        artifact = await _create_artifact(pg_session, document)
        provider = FakeTranslationProvider(pg_session)
        service = TranslationService(pg_session, provider)
        enqueue = await service.enqueue_translation(document.id, artifact.id)

        methods_pid = _pid(
            artifact.source_extraction_id, "sec-methods", SegmentKind.PARAGRAPH.value, 0
        )
        provider.errors[methods_pid] = ProviderTimeoutError(
            "translation provider request timed out"
        )

        with caplog.at_level(logging.DEBUG):
            with pytest.raises(ProviderTimeoutError) as exc_info:
                await service.translate_segment(enqueue.run_id, methods_pid)
            # A hard-validation failure path with untrusted provider output.
            provider.errors.pop(methods_pid)
            provider.responses[methods_pid] = TranslationSegmentDTO(
                paragraph_id="f" * 64,
                translated_text="SECRET MODEL OUTPUT",
                preservation=_flags(),
                warnings=(),
            )
            with pytest.raises(TranslationSegmentRejectedError) as rejection:
                await service.translate_segment(enqueue.run_id, methods_pid)

        # Neither exception message nor any log record may embed document
        # text, provider output or credentials (AGENTS.md §8).
        combined = str(exc_info.value) + str(rejection.value) + caplog.text
        assert "We measured 42 samples." not in combined
        assert "SECRET MODEL OUTPUT" not in combined
        assert "sk-" not in combined
