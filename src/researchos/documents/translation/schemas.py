"""Public API request/response schemas for the translation module (design
contract §12).

These Pydantic models form the HTTP contract of the translation endpoints.
They are deliberately separate from ORM models: ``processing_token``,
``lease_expires_at``, ``error_message``, ``glossary``, ``provider_params``,
``input_sha256`` and the hash columns are intentionally absent — worker
ownership data, raw error text and internal generation snapshots may contain
implementation details, while ``error_code`` exposes only a stable, safe
classification of failures (same convention as
``researchos.documents.schemas``).
"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from .models import SegmentKind, TranslationRunStatus


class GlossaryEntryRequest(BaseModel):
    """One glossary entry submitted with a translation request (§6.1).

    Unknown fields are rejected (closed key set), mirroring the strict
    glossary contract: ``case_sensitive`` defaults to ``True`` and
    ``description`` is optional guidance for the provider.
    """

    model_config = ConfigDict(extra="forbid")

    source_term: str = Field(min_length=1)
    target_term: str = Field(min_length=1)
    description: str | None = None
    case_sensitive: bool = True


class TranslateRequest(BaseModel):
    """Optional JSON body of ``POST .../translate`` (§12).

    The glossary is a request-level immutable snapshot (default: empty);
    it is normalized and frozen with the run (§6.1). Conflicting duplicates
    for one ``source_term`` are rejected by the service with HTTP 422.
    """

    model_config = ConfigDict(extra="forbid")

    glossary: list[GlossaryEntryRequest] = Field(default_factory=list)


class TranslationRunResponse(BaseModel):
    """One translation run as returned by the public API (§12).

    Exposes the run status, the fixed language pair, the persisted provider/
    model metadata (§8.2.1), the progress counters (``translated_count`` /
    ``segment_count``), ``attempts``, timestamps and ``error_code`` — a
    stable, safe failure classification only. ``processing_token``,
    ``lease_expires_at``, ``error_message``, the frozen ``glossary`` /
    ``provider_params`` snapshots and the hash columns are absent by
    construction.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    source_extraction_id: int
    provider_name: str
    provider_version: str
    model_name: str
    source_language: str
    target_language: str
    status: TranslationRunStatus
    attempts: int
    segment_count: int
    translated_count: int
    error_code: str | None = None
    created_at: datetime
    updated_at: datetime


class TranslateResponse(BaseModel):
    """Response envelope of ``POST .../translate`` (§8.2, §15 #5).

    ``created`` is ``true`` exactly when this call inserted a new run
    (HTTP 202); ``false`` when an identical active run was reused (HTTP 200).
    """

    run: TranslationRunResponse
    created: bool


class TranslationRunListResponse(BaseModel):
    """Run history of one structured artifact, newest first (§12).

    Compact run summaries only — translated segment content is never
    included; each item's ``id`` identifies a run for full retrieval via
    ``GET /api/v1/documents/{document_id}/translations/{run_id}``.
    """

    items: list[TranslationRunResponse]
    total: int


class SegmentSourceSpanResponse(BaseModel):
    """One provenance span carried verbatim from the source artifact (§4.4).

    Mirrors the persisted ``source_spans`` JSON structure exactly: code-point
    offsets into the original page text, never recomputed by translation.
    """

    model_config = ConfigDict(from_attributes=True)

    page_number: int
    start_offset: int
    end_offset: int
    raw_text: str


class TranslationWarningResponse(BaseModel):
    """A structured, non-fatal translation warning (§3.7).

    Mirrors the persisted segment ``warnings`` JSON structure exactly.
    """

    model_config = ConfigDict(from_attributes=True)

    code: str
    message: str
    paragraph_id: str | None = None


class TranslationPreservationFlagsResponse(BaseModel):
    """Provider preservation claims persisted with a segment (§3.5).

    These are the provider's *claims*, re-verified independently by the
    validation layer (§10); the key set is closed by contract.
    """

    model_config = ConfigDict(from_attributes=True)

    numbers_preserved: bool
    citations_preserved: bool
    formulas_preserved: bool
    unicode_preserved: bool


class TranslatedSegmentResponse(BaseModel):
    """One immutable translated segment of a run (§8.3, §12).

    Returns the source snapshot, the Russian translation, the segment kind
    and coordinates, the verbatim provenance spans, the warnings and the
    preservation flags. Internal ORM columns are absent by construction; the
    owning run and document are reachable only through the URL path.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    paragraph_id: str
    section_position: int
    paragraph_index: int
    kind: SegmentKind
    section_id: str
    source_text: str
    source_spans: list[SegmentSourceSpanResponse]
    translated_text: str
    preservation_flags: TranslationPreservationFlagsResponse
    warnings: list[TranslationWarningResponse]
    created_at: datetime


class TranslatedSegmentListResponse(BaseModel):
    """Pagination envelope for translated-segment listings.

    Segments arrive in the deterministic total order of §4.3
    (``section_position`` then ``paragraph_index`` ascending).
    """

    items: list[TranslatedSegmentResponse]
    total: int
    page: int
    per_page: int
