"""Application service of the EN→RU translation engine (Task 06.5).

:class:`TranslationService` ties together the existing layers — the
``StructuredExtraction`` artifact and its strict deserialization, the
translation DTO/hashing contract (``dto.py``), the pure domain validation
(``validation.py``), the :class:`TranslationProvider` abstraction and
:class:`TranslationRepository` persistence — without duplicating any of their
logic. It is independent of FastAPI and never creates sessions itself.

Two operations are implemented (design contract §9):

- :meth:`TranslationService.enqueue_translation` (Phase A): verify the
  document/artifact chain, deserialize the artifact, build the ordered
  translatable segments, normalize the glossary, compute the canonical hashes,
  and enqueue-or-reuse the run through the repository's race-safe dedupe (the
  service never deduplicates with its own SQL).
- :meth:`TranslationService.translate_segment` (one segment of Phase B): read
  the run and artifact snapshot, short-circuit an already-persisted segment
  (idempotent: no provider call, no counter change), build the provider
  request with the rolling context of §3.4/§4.1, call the provider, validate
  the result with :func:`validate_segment_result` and persist a valid result
  through the repository (segment + counter atomic by construction).

Read-only API queries (Task 06.7, design contract §12) —
:meth:`get_run_for_document`, :meth:`list_runs_for_extraction` and
:meth:`get_segments_page_for_document` — implement the scoped retrievals of
the translation routes. They never call a provider, which is why the
constructor accepts ``provider=None`` for those paths; every provider-backed
operation fails with :class:`ProviderConfigurationError` when no provider was
injected.

Transaction rules: the service never calls ``commit()``/``rollback()`` and
never commits partial state. Each database phase runs under ``_phase()``:
when the caller already holds a transaction the phase joins it and the caller
keeps full commit/rollback control; otherwise the service opens and closes its
own short transaction so **no transaction is open while a provider HTTP call
is in flight** (the rolling ``prev_translated_text`` is read fresh from
PostgreSQL in a short transaction immediately before every provider call,
§4.1). The caller must not hold a transaction it intends to roll back across
the provider call unless it explicitly accepts that the read phases join it.

Not implemented here (Task 06.6 owns them): the worker loop, claim/lease,
retry/resume orchestration and the completeness gate transitions. The
service also never touches ``attempts``, ``processing_token`` or
``lease_expires_at`` itself; a ``processing_token`` passed to
:meth:`translate_segment` is only used as the persistence ownership guard.
"""

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from sqlalchemy.ext.asyncio import AsyncSession

from researchos.documents.models import StructuredExtraction
from researchos.documents.repository import DocumentRepository, ExtractionResultRepository
from researchos.documents.structuring.dto import SourceSpan, StructuredDocumentDTO
from researchos.documents.structuring.exceptions import StructuringSerializationError
from researchos.documents.structuring.repository import StructuredExtractionRepository
from researchos.documents.structuring.serialization import (
    source_span_to_json,
    structured_document_from_json,
)

from .dto import (
    SOURCE_LANGUAGE,
    TARGET_LANGUAGE,
    ParagraphContextDTO,
    TranslationParagraphDTO,
    TranslationRequestDTO,
    TranslationSectionDTO,
    TranslationWarningDTO,
    compute_input_sha256,
    compute_paragraph_id,
    compute_snapshot_sha256,
    preservation_flags_to_json,
    translation_warning_to_json,
)
from .exceptions import (
    InvalidSourceArtifactError,
    ProviderConfigurationError,
    SourceArtifactNotFoundError,
    TranslationRunNotFoundError,
    TranslationSegmentNotFoundError,
    TranslationSegmentRejectedError,
)
from .glossary import (
    GlossaryEntryDTO,
    glossary_entry_from_json,
    glossary_entry_to_json,
    normalize_glossary,
)
from .models import SegmentKind, TranslatedSegment, TranslationRun
from .providers.base import TranslationProvider, TranslationSegmentRequest
from .repository import TranslatedSegmentInput, TranslationRepository, TranslationRunInput
from .validation import (
    ExpectedSegment,
    compute_expected_segments,
    validate_request_dto,
    validate_segment_result,
)

_HEADING_KIND: str = SegmentKind.HEADING.value
_PARAGRAPH_KIND: str = SegmentKind.PARAGRAPH.value
_HEADING_INDEX: int = -1

#: Atomicity guard of the enqueue path: called inside the run-creation
#: transaction (before the run INSERT) with the session and the provider
#: identity being enqueued. The enqueue dependency injects
#: :func:`~researchos.documents.translation.active_provider.
#: assert_active_provider`, which re-verifies under a ``SELECT ... FOR
#: UPDATE`` row lock that the frozen provider is still the persisted active
#: provider — serializing the run creation against concurrent
#: activate/delete of provider settings. No network I/O happens inside it.
EnqueueGuard = Callable[[AsyncSession, str], Awaitable[None]]


@runtime_checkable
class _GenerationSnapshotProvider(Protocol):
    """A provider exposing its complete output-affecting parameter snapshot.

    §8.2.1 requires the enqueue to persist the full generation configuration;
    providers that can snapshot it (e.g. the OpenAI-compatible provider's
    ``generation_params()``) satisfy this protocol structurally. Runtime-only
    material (API keys, endpoints) is never part of the snapshot.
    """

    def generation_params(self) -> Mapping[str, Any]: ...


# ---------------------------------------------------------------------------
# Typed results (§9)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TranslationEnqueueResult:
    """Outcome of one enqueue operation.

    Attributes:
        run_id: PK of the created or reused ``TranslationRun``.
        created: ``True`` when this call inserted the run, ``False`` when an
            identical active run already existed (repository dedupe, §8.2).
        segment_count: Size of the expected segment set of this run (§4.3).
    """

    run_id: int
    created: bool
    segment_count: int


@dataclass(frozen=True, slots=True)
class SegmentTranslationResult:
    """Outcome of processing exactly one segment.

    Attributes:
        run_id: The run the segment belongs to.
        paragraph_id: Identity key of the processed segment (§4.2).
        inserted: ``True`` when this call persisted a new segment row;
            ``False`` when the segment was already persisted by an earlier
            call (idempotent reprocessing: the stored immutable result is
            returned unchanged and the counter never moved).
        translated_text: The committed Russian translation of the segment.
        warnings: Non-fatal warnings carried by this segment's result (§3.7).
    """

    run_id: int
    paragraph_id: str
    inserted: bool
    translated_text: str
    warnings: tuple[TranslationWarningDTO, ...]


# ---------------------------------------------------------------------------
# Pure helpers over the reconstructed segment order (§4.3)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _FlatSegment:
    """One segment of the total order with everything the service needs.

    Carries the source text and provenance verbatim (§4.4), the owning
    section coordinates and the section context fields (heading + label) so
    both the provider request and the persisted row derive from one object.
    """

    paragraph_id: str
    kind: str
    section_position: int
    paragraph_index: int
    section_id: str
    text: str
    spans: tuple[SourceSpan, ...]
    section_heading: str | None
    section_label: str


def _sections_from_artifact(
    source_extraction_id: int, document: StructuredDocumentDTO
) -> tuple[TranslationSectionDTO, ...]:
    """Build the translation sections of one deserialized artifact.

    Paragraph identity keys are computed with :func:`compute_paragraph_id`
    from the artifact coordinates (§4.2); the heading lives in the section's
    ``heading``/``heading_span`` fields exactly as the structurer produced it.
    Text and spans pass through verbatim.
    """
    return tuple(
        TranslationSectionDTO(
            section_id=section.section_id,
            heading=section.heading,
            heading_span=section.heading_span,
            label=section.classification.label,
            paragraphs=tuple(
                TranslationParagraphDTO(
                    paragraph_id=compute_paragraph_id(
                        source_extraction_id, section.section_id, _PARAGRAPH_KIND, p.index
                    ),
                    kind=_PARAGRAPH_KIND,
                    index=p.index,
                    text=p.text,
                    spans=p.spans,
                    context=None,
                )
                for p in section.paragraphs
            ),
        )
        for section in document.sections
    )


def _flat_segments(
    source_extraction_id: int, sections: Sequence[TranslationSectionDTO]
) -> list[_FlatSegment]:
    """Flatten the sections into the total segment order of §4.3.

    For every section: its heading segment first (iff it carries one), then
    its paragraphs in index order. The construction order is the total order
    (sections linear, heading ``-1`` before ``0..n-1``), so neighbor lookup
    is a plain index step — including heading segments as neighbors (§4.1).
    """
    flat: list[_FlatSegment] = []
    for position, section in enumerate(sections):
        if section.heading is not None:
            flat.append(
                _FlatSegment(
                    paragraph_id=compute_paragraph_id(
                        source_extraction_id, section.section_id, _HEADING_KIND, -1
                    ),
                    kind=_HEADING_KIND,
                    section_position=position,
                    paragraph_index=_HEADING_INDEX,
                    section_id=section.section_id,
                    text=section.heading,
                    spans=() if section.heading_span is None else (section.heading_span,),
                    section_heading=section.heading,
                    section_label=section.label,
                )
            )
        for paragraph in section.paragraphs:
            flat.append(
                _FlatSegment(
                    paragraph_id=paragraph.paragraph_id,
                    kind=paragraph.kind,
                    section_position=position,
                    paragraph_index=paragraph.index,
                    section_id=section.section_id,
                    text=paragraph.text,
                    spans=paragraph.spans,
                    section_heading=section.heading,
                    section_label=section.label,
                )
            )
    return flat


def _warnings_from_json(rows: Sequence[Mapping[str, Any]]) -> tuple[TranslationWarningDTO, ...]:
    """Reconstruct persisted warning rows into DTOs for an idempotent return."""
    return tuple(
        TranslationWarningDTO(
            code=str(row["code"]),
            message=str(row["message"]),
            paragraph_id=row.get("paragraph_id"),
        )
        for row in rows
    )


class TranslationService:
    """Coordinates translation enqueue, single-segment processing and reads.

    The session is injected; the provider is injected only for provider-
    backed operations (enqueue snapshots its generation identity, segment
    processing calls it) and may be omitted for the read-only API queries.
    The repositories are constructed internally following the project
    convention
    (:class:`~researchos.documents.structuring.service.StructuringService`).
    The service never commits partial state and never keeps a transaction
    open across a provider HTTP call (see the module docstring).
    """

    def __init__(
        self,
        session: AsyncSession,
        provider: TranslationProvider | None = None,
        *,
        enqueue_guard: EnqueueGuard | None = None,
    ) -> None:
        self._session = session
        self._provider = provider
        self._enqueue_guard = enqueue_guard
        self._documents = DocumentRepository(session)
        self._extractions = ExtractionResultRepository(session)
        self._structured = StructuredExtractionRepository(session)
        self._runs = TranslationRepository(session)

    def _require_provider(self) -> TranslationProvider:
        """Return the injected provider or fail as a configuration error.

        Read-only API operations (run retrieval, listings) never call a
        provider, so the service may be built without one; any operation that
        needs a provider (enqueue snapshots its generation identity, §8.2.1)
        fails with :class:`ProviderConfigurationError` instead of an
        ``AttributeError`` when none was injected.
        """
        if self._provider is None:
            raise ProviderConfigurationError(
                "no translation provider is configured for this request"
            )
        return self._provider

    # ------------------------------------------------------------------
    # Phase A: enqueue
    # ------------------------------------------------------------------

    async def enqueue_translation(
        self,
        document_id: int,
        structured_extraction_id: int,
        *,
        glossary: Sequence[GlossaryEntryDTO] = (),
    ) -> TranslationEnqueueResult:
        """Enqueue one translation run over one structured artifact.

        Verifies the document/artifact chain, deserializes the artifact with
        the strict structuring mechanism, builds the ordered translatable
        segments, normalizes the glossary, computes the canonical hashes and
        delegates enqueue deduplication entirely to
        :meth:`TranslationRepository.create_or_reuse_active` (the service
        never issues its own dedupe SQL).

        Raises:
            SourceArtifactNotFoundError: the artifact does not exist, is not
                owned by *document_id*, or the document is missing (all
                reported identically so ownership never leaks).
            InvalidSourceArtifactError: the stored artifact cannot be
                deserialized (§11.2 ``invalid_source_artifact``).
            InvalidGlossaryError: conflicting glossary duplicates (§6.1).
            InvalidTranslationRequestError: a domain invariant is violated.
            ProviderConfigurationError: the provider exposes no generation
                parameter snapshot (§8.2.1).
        """
        request = await self._load_request(document_id, structured_extraction_id, glossary)
        provider = self._require_provider()
        params = self._generation_params_snapshot(provider)
        glossary_json = [glossary_entry_to_json(entry) for entry in request.glossary]
        run_input = TranslationRunInput(
            # The run's foreign key targets ``structured_extractions.id`` —
            # one concrete artifact (design contract §8): the request's own
            # ``source_extraction_id`` is the source *extraction result* id
            # used for paragraph identity keys and hashing, never the run's
            # artifact reference.
            source_extraction_id=structured_extraction_id,
            provider_name=provider.provider_name,
            provider_version=provider.provider_version,
            model_name=provider.model_name,
            input_sha256=request.input_sha256,
            glossary_sha256=compute_snapshot_sha256(glossary_json),
            provider_params_sha256=compute_snapshot_sha256(params),
            segment_count=len(compute_expected_segments(request)),
            glossary=glossary_json,
            provider_params=params,
        )
        async with self._phase():
            if self._enqueue_guard is not None:
                # Atomicity guard (injected by the enqueue dependency): the
                # active settings row is locked and re-verified inside this
                # same transaction, so a concurrent activate/delete of the
                # provider settings cannot strand the new run with a deleted
                # configuration (residual enqueue/delete race, T4.2-B).
                await self._enqueue_guard(self._session, provider.provider_name)
            run, inserted = await self._runs.create_or_reuse_active(run_input)
        return TranslationEnqueueResult(
            run_id=run.id, created=inserted, segment_count=run_input.segment_count
        )

    @asynccontextmanager
    async def _phase(self) -> AsyncIterator[None]:
        """Run one database phase under an explicit transaction boundary.

        When the caller already holds a transaction (autobegin or an explicit
        ``session.begin()``), the phase joins it and the caller keeps full
        commit/rollback control. Otherwise the service opens and closes its
        own short transaction, so no transaction stays open across a provider
        HTTP call. The service never calls ``commit()``/``rollback()`` itself
        and never commits partial state: every phase is one complete unit.
        """
        if self._session.in_transaction():
            yield
        else:
            async with self._session.begin():
                yield

    def _generation_params_snapshot(self, provider: TranslationProvider) -> Mapping[str, Any]:
        """Persisted generation config snapshot of *provider* (§8.2.1).

        Runtime-only material (base URL, API key) is never part of the
        snapshot; a provider that cannot expose one fails as a configuration
        error (run code ``provider_configuration``), never with a fallback.
        """
        if not isinstance(provider, _GenerationSnapshotProvider):
            raise ProviderConfigurationError(
                "translation provider does not expose its generation parameter snapshot"
            )
        return provider.generation_params()

    async def _load_request(
        self,
        document_id: int,
        structured_extraction_id: int,
        glossary: Sequence[GlossaryEntryDTO],
    ) -> TranslationRequestDTO:
        """Phase A read + pure reconstruction: artifact → validated request.

        The document scope check runs inside a short transaction (identical to
        ``StructuringService._load_source_pages``); deserialization, glossary
        normalization, hashing and domain validation are pure CPU work and run
        outside any transaction. Offending payload content is never echoed:
        messages carry stable ids only.
        """
        async with self._phase():
            artifact = await self._structured.get_by_id(structured_extraction_id)
            if artifact is None:
                raise SourceArtifactNotFoundError(
                    f"structured extraction {structured_extraction_id} does not exist"
                )
            source = await self._extractions.get_by_id_and_document_id(
                document_id, artifact.source_extraction_id
            )
            if source is None:
                # The artifact exists but is not owned by this document (or the
                # chain is broken): the caller must not learn which document
                # owns it.
                raise SourceArtifactNotFoundError(
                    f"structured extraction {structured_extraction_id} is not available "
                    f"for the requested document"
                )
            document = await self._documents.get_by_id(document_id)
            if document is None:
                raise SourceArtifactNotFoundError(f"document {document_id} does not exist")
            # Plain JSON payloads are captured inside the transaction so no
            # ORM attribute is touched after it closes.
            source_extraction_id = artifact.source_extraction_id
            structured_payload = artifact.structured_data
            warnings_payload = artifact.warnings

        try:
            structured = structured_document_from_json(structured_payload, warnings_payload)
        except StructuringSerializationError as exc:
            raise InvalidSourceArtifactError(
                f"structured extraction {structured_extraction_id} cannot be deserialized"
            ) from exc

        normalized = normalize_glossary(glossary)
        sections = _sections_from_artifact(source_extraction_id, structured)
        request = TranslationRequestDTO(
            source_extraction_id=source_extraction_id,
            source_language=SOURCE_LANGUAGE,
            target_language=TARGET_LANGUAGE,
            sections=sections,
            glossary=normalized,
            input_sha256=compute_input_sha256(source_extraction_id, sections, normalized),
        )
        validate_request_dto(request)
        return request

    # ------------------------------------------------------------------
    # Read-only API queries (Task 06.7, design contract §12)
    # ------------------------------------------------------------------

    async def get_run_for_document(self, document_id: int, run_id: int) -> TranslationRun | None:
        """Return the run only if its chain belongs to *document_id*.

        Scoped lookup for the API (§12): the run → artifact → extraction →
        document chain is verified in one short transaction. A run that
        exists under a different document (or a missing run) is reported
        exactly like a missing run (``None``), so ownership never leaks.
        Does not require a provider.
        """
        async with self._phase():
            # ``populate_existing`` forces a fresh read even when the run row
            # is already in the session's identity map. Without it, an instance
            # whose ``updated_at`` (a server-side ``onupdate`` column) was
            # expired by an earlier bulk UPDATE in the same session would be
            # returned with an expired attribute; serializing it outside the
            # greenlet context would then trigger lazy IO and fail with
            # MissingGreenlet. The fresh load keeps every attribute populated
            # inside this awaited (greenlet) session call.
            run = await self._session.get(TranslationRun, run_id, populate_existing=True)
            if run is None:
                return None
            artifact = await self._session.get(StructuredExtraction, run.source_extraction_id)
            if artifact is None:
                return None
            source = await self._extractions.get_by_id_and_document_id(
                document_id, artifact.source_extraction_id
            )
            if source is None:
                return None
            return run

    async def list_runs_for_extraction(
        self, document_id: int, structured_extraction_id: int
    ) -> list[TranslationRun]:
        """Return all runs of one artifact scoped to *document_id*, newest first.

        Verifies the document/artifact chain identically to
        :meth:`enqueue_translation` (a foreign or missing artifact is
        reported the same way), then lists the artifact's runs. The API
        listing is newest first (§12); the repository returns the stable
        chronological order, which is simply reversed here. Does not require
        a provider.

        Raises:
            SourceArtifactNotFoundError: the artifact does not exist or is
                not owned by *document_id*.
        """
        async with self._phase():
            artifact = await self._structured.get_by_id(structured_extraction_id)
            if artifact is None:
                raise SourceArtifactNotFoundError(
                    f"structured extraction {structured_extraction_id} does not exist"
                )
            source = await self._extractions.get_by_id_and_document_id(
                document_id, artifact.source_extraction_id
            )
            if source is None:
                raise SourceArtifactNotFoundError(
                    f"structured extraction {structured_extraction_id} is not available "
                    f"for the requested document"
                )
            runs = await self._runs.list_for_extraction(structured_extraction_id)
        return list(reversed(runs))

    async def get_segments_page_for_document(
        self,
        document_id: int,
        run_id: int,
        *,
        page: int,
        per_page: int,
    ) -> tuple[list[TranslatedSegment], int] | None:
        """Return one page of a run's segments in the total order of §4.3.

        Scoped like :meth:`get_run_for_document`: returns ``None`` when the
        run does not exist or belongs to a different document. Pagination is
        delegated to the repository (validated there: ``page >= 1``,
        ``1 <= per_page <= 100``). Does not require a provider.

        Raises:
            ValueError: *page*/*per_page* are outside the allowed bounds.
        """
        run = await self.get_run_for_document(document_id, run_id)
        if run is None:
            return None
        async with self._phase():
            items, total = await self._runs.list_segments_page(run_id, page=page, per_page=per_page)
        return items, total

    # ------------------------------------------------------------------
    # Expected segment set (resume & completeness gate support, §4.3)
    # ------------------------------------------------------------------

    async def load_expected_segments(self, run_id: int) -> tuple[ExpectedSegment, ...]:
        """Return the expected segment set of one run in total order (§4.3).

        Loads the run's source artifact, deserializes it with the strict
        structuring mechanism and applies the pure expected-set function —
        the same function used at enqueue, during resume and at the
        completeness gate, so all three agree by construction. The worker
        uses this to resume from the first missing segment and to verify
        completion without reaching into the service's private helpers.

        Raises:
            TranslationRunNotFoundError: no run with *run_id* exists.
            SourceArtifactNotFoundError: the run's source artifact is
                missing (unreachable under the RESTRICT foreign key).
            InvalidSourceArtifactError: the artifact cannot be deserialized
                (§11.2 ``invalid_source_artifact``).
        """
        async with self._phase():
            run = await self._session.get(TranslationRun, run_id)
            if run is None:
                raise TranslationRunNotFoundError(f"translation run {run_id} does not exist")
            artifact = await self._session.get(StructuredExtraction, run.source_extraction_id)
            if artifact is None:
                raise SourceArtifactNotFoundError(
                    f"source artifact of translation run {run_id} does not exist"
                )
            # Plain values are captured inside the transaction so no ORM
            # attribute is touched after it closes.
            source_extraction_id = artifact.source_extraction_id
            input_sha256 = run.input_sha256
            structured_payload = artifact.structured_data
            warnings_payload = artifact.warnings

        try:
            structured = structured_document_from_json(structured_payload, warnings_payload)
        except StructuringSerializationError as exc:
            raise InvalidSourceArtifactError(
                f"structured extraction {source_extraction_id} cannot be deserialized"
            ) from exc
        sections = _sections_from_artifact(source_extraction_id, structured)
        request = TranslationRequestDTO(
            source_extraction_id=source_extraction_id,
            source_language=SOURCE_LANGUAGE,
            target_language=TARGET_LANGUAGE,
            sections=sections,
            glossary=(),
            input_sha256=input_sha256,
        )
        return compute_expected_segments(request)

    # ------------------------------------------------------------------
    # Phase B (single segment): translate + persist
    # ------------------------------------------------------------------

    async def translate_segment(
        self,
        run_id: int,
        paragraph_id: str,
        *,
        processing_token: str | None = None,
    ) -> SegmentTranslationResult:
        """Translate exactly one segment of one run and persist its result.

        Phased so no transaction is open while the provider HTTP call is in
        flight (§9): a short read transaction loads the run, the artifact
        snapshot and any already-persisted segment; the artifact is
        deserialized as pure CPU work; a second short transaction reads the
        rolling ``prev_translated_text`` of the preceding segment fresh from
        PostgreSQL immediately before the provider call (§4.1); the provider
        runs outside any transaction; a valid result is persisted through the
        repository (segment row + counter increment atomic by construction).

        Idempotency: when the segment is already persisted, the stored
        immutable result is returned as-is — the provider is never called and
        the counter never moves.

        ``processing_token`` (worker path, §11.4.3): when supplied, the
        persistence transaction probes run ownership (``id +
        status='processing' + token`` under ``FOR UPDATE``) before inserting
        the segment, so a stale worker commits nothing. ``None`` keeps the
        service-level path unguarded.

        Raises:
            TranslationRunNotFoundError: no run with *run_id* exists.
            SourceArtifactNotFoundError: the run's source artifact is missing
                (a broken chain, unreachable under the RESTRICT foreign key).
            InvalidSourceArtifactError: the artifact cannot be deserialized.
            TranslationSegmentNotFoundError: *paragraph_id* is not part of
                the artifact's expected segment set (§4.3).
            TranslationSegmentRejectedError: hard per-segment validation
                rejected the provider result; nothing is persisted (§5.2).
            TranslationProviderError subclasses: propagate unchanged (their
                run-level codes map via :func:`run_error_code`); the worker
                owns the retry decision.
        """
        async with self._phase():
            run = await self._session.get(TranslationRun, run_id)
            if run is None:
                raise TranslationRunNotFoundError(f"translation run {run_id} does not exist")
            artifact = await self._session.get(StructuredExtraction, run.source_extraction_id)
            if artifact is None:
                raise SourceArtifactNotFoundError(
                    f"source artifact of translation run {run_id} does not exist"
                )
            existing = await self._runs.get_segment(run_id, paragraph_id)
            # Plain values are captured inside the transaction so no ORM
            # attribute is touched after it closes.
            source_extraction_id = artifact.source_extraction_id
            structured_payload = artifact.structured_data
            warnings_payload = artifact.warnings
            run_glossary_json = list(run.glossary)
            existing_snapshot = (
                None if existing is None else (existing.translated_text, list(existing.warnings))
            )

        if existing_snapshot is not None:
            # Idempotent reprocessing: the persisted immutable result wins;
            # no provider call, no overwrite, no counter change (§8.3).
            translated_text, warnings_rows = existing_snapshot
            return SegmentTranslationResult(
                run_id=run_id,
                paragraph_id=paragraph_id,
                inserted=False,
                translated_text=translated_text,
                warnings=_warnings_from_json(warnings_rows),
            )

        try:
            structured = structured_document_from_json(structured_payload, warnings_payload)
        except StructuringSerializationError as exc:
            raise InvalidSourceArtifactError(
                f"structured extraction {source_extraction_id} cannot be deserialized"
            ) from exc
        sections = _sections_from_artifact(source_extraction_id, structured)
        run_glossary = tuple(glossary_entry_from_json(entry) for entry in run_glossary_json)
        flat = _flat_segments(source_extraction_id, sections)
        index = next(
            (i for i, segment in enumerate(flat) if segment.paragraph_id == paragraph_id),
            None,
        )
        if index is None:
            raise TranslationSegmentNotFoundError(
                f"paragraph_id {paragraph_id} is not part of the source artifact "
                f"of translation run {run_id}"
            )
        target = flat[index]

        # Rolling context: the preceding segment's committed translation is
        # read fresh from PostgreSQL in a short transaction immediately before
        # the provider call (§4.1); attempt-local history is never used. The
        # neighbor texts themselves come from the artifact (source text only,
        # never a translation).
        previous_translated_text: str | None = None
        if index > 0:
            async with self._phase():
                previous_row = await self._runs.get_segment(run_id, flat[index - 1].paragraph_id)
                previous_translated_text = (
                    None if previous_row is None else previous_row.translated_text
                )
        context = ParagraphContextDTO(
            section_heading=target.section_heading,
            section_label=target.section_label,
            previous_paragraph_text=None if index == 0 else flat[index - 1].text,
            next_paragraph_text=(None if index + 1 >= len(flat) else flat[index + 1].text),
            prev_translated_text=previous_translated_text,
        )
        provider_request = TranslationSegmentRequest(
            paragraph_id=target.paragraph_id,
            kind=target.kind,
            text=target.text,
            source_language=SOURCE_LANGUAGE,
            target_language=TARGET_LANGUAGE,
            context=context,
            glossary=run_glossary,
        )

        # Provider call: no database transaction is open at this point.
        provider = self._require_provider()
        result = await provider.translate_segment(provider_request)

        # Hard validation gate (§5.2, §10): an invalid result is never
        # persisted; the worker owns any retry decision.
        source_paragraph = TranslationParagraphDTO(
            paragraph_id=target.paragraph_id,
            kind=target.kind,
            index=target.paragraph_index,
            text=target.text,
            spans=target.spans,
            context=None,
        )
        validation = validate_segment_result(source_paragraph, result)
        if not validation.valid:
            raise TranslationSegmentRejectedError(
                f"provider result for paragraph_id {target.paragraph_id} "
                f"failed hard per-segment validation",
                paragraph_id=target.paragraph_id,
                errors=validation.errors,
            )

        segment_input = TranslatedSegmentInput(
            paragraph_id=target.paragraph_id,
            section_position=target.section_position,
            kind=target.kind,
            paragraph_index=target.paragraph_index,
            source_text=target.text,
            source_spans=[source_span_to_json(span) for span in target.spans],
            section_id=target.section_id,
            translated_text=result.translated_text,
            preservation_flags=preservation_flags_to_json(result.preservation),
            warnings=[translation_warning_to_json(warning) for warning in result.warnings],
        )
        async with self._phase():
            _, inserted = await self._runs.insert_segment(
                run_id, segment_input, ownership_token=processing_token
            )
        return SegmentTranslationResult(
            run_id=run_id,
            paragraph_id=target.paragraph_id,
            inserted=inserted,
            translated_text=result.translated_text,
            warnings=result.warnings,
        )
