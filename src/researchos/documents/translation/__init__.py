"""EN→RU translation engine: persistence layer (Task 06.1), DTO contract
layer (Task 06.2), the translation provider contract with its first
OpenAI-compatible HTTP implementation (Task 06.3), the persistence
repository (Task 06.4), the application service (Task 06.5), the
persistent PostgreSQL-backed worker (Task 06.6) and the public REST API
(Task 06.7).

Owns the ``translation_runs`` and ``translated_segments`` tables per
``docs/translation_design.md`` §8 and the internal DTO/serialization/domain-
validation contract of §3–§4, §6, plus the ``TranslationProvider`` abstraction
of §7 and its ``httpx``-based OpenAI-compatible provider (no vendor SDK), the
:class:`~researchos.documents.translation.repository.TranslationRepository`
with its atomic enqueue-dedupe, segment-persistence and worker-lifecycle
primitives, :class:`~researchos.documents.translation.service.TranslationService`
with its phased enqueue and single-segment processing workflow (§9),
:class:`~researchos.documents.translation.worker.TranslationWorker` with its
claim/lease/heartbeat/resume/completeness-gate lifecycle (§11) and the
:class:`~researchos.documents.translation.router.translation_router` with the
four public endpoints of §12 (enqueue, run history, run status and paginated
translated segments).
"""

from .dto import (
    SEGMENT_KINDS,
    SHA256_HEX_PATTERN,
    SOURCE_LANGUAGE,
    TARGET_LANGUAGE,
    ParagraphContextDTO,
    PreservationFlagsDTO,
    SegmentValidationErrorCode,
    SegmentValidationResultDTO,
    TranslationParagraphDTO,
    TranslationRequestDTO,
    TranslationResultDTO,
    TranslationSectionDTO,
    TranslationSegmentDTO,
    TranslationWarningCode,
    TranslationWarningDTO,
    ValidationIssueDTO,
    compute_input_sha256,
    compute_paragraph_id,
    compute_snapshot_sha256,
    translation_request_from_json,
    translation_request_to_json,
    translation_result_from_json,
    translation_result_to_json,
    translation_segment_from_json,
    translation_segment_to_json,
    translation_warning_to_json,
)
from .exceptions import (
    InvalidEnumValueError,
    InvalidGlossaryError,
    InvalidPayloadError,
    InvalidSourceArtifactError,
    InvalidTranslationRequestError,
    ProviderClientError,
    ProviderConfigurationError,
    ProviderMissingContentError,
    ProviderRateLimitedError,
    ProviderResponseError,
    ProviderServerError,
    ProviderTimeoutError,
    ProviderTransientError,
    ProviderTransportError,
    SourceArtifactNotFoundError,
    TranslationError,
    TranslationOwnershipLostError,
    TranslationProviderError,
    TranslationRunErrorCode,
    TranslationRunNotFoundError,
    TranslationSegmentNotFoundError,
    TranslationSegmentRejectedError,
    TranslationSerializationError,
    TranslationServiceError,
    run_error_code,
)
from .glossary import (
    GlossaryEntryDTO,
    glossary_entry_from_json,
    glossary_entry_to_json,
    normalize_glossary,
)
from .models import (
    SegmentKind,
    TranslatedSegment,
    TranslationRun,
    TranslationRunStatus,
)
from .providers import (
    PROMPT_TEMPLATE_VERSION,
    PROVIDER_NAME,
    PROVIDER_VERSION,
    OpenAICompatibleTranslationProvider,
    TranslationProvider,
    TranslationSegmentRequest,
    resolve_provider,
)
from .repository import (
    TranslatedSegmentInput,
    TranslationRepository,
    TranslationRunInput,
)
from .service import (
    SegmentTranslationResult,
    TranslationEnqueueResult,
    TranslationService,
)
from .validation import (
    ExpectedSegment,
    compute_expected_segments,
    validate_request_dto,
    validate_segment_result,
)
from .worker import RETRYABLE_TRANSLATION_ERROR_CODES, TranslationWorker

__all__ = [
    "PROMPT_TEMPLATE_VERSION",
    "PROVIDER_NAME",
    "PROVIDER_VERSION",
    "SHA256_HEX_PATTERN",
    "SEGMENT_KINDS",
    "SOURCE_LANGUAGE",
    "TARGET_LANGUAGE",
    "OpenAICompatibleTranslationProvider",
    "ExpectedSegment",
    "GlossaryEntryDTO",
    "InvalidEnumValueError",
    "InvalidGlossaryError",
    "InvalidPayloadError",
    "InvalidSourceArtifactError",
    "InvalidTranslationRequestError",
    "ParagraphContextDTO",
    "PreservationFlagsDTO",
    "RETRYABLE_TRANSLATION_ERROR_CODES",
    "ProviderClientError",
    "ProviderConfigurationError",
    "ProviderMissingContentError",
    "ProviderRateLimitedError",
    "ProviderResponseError",
    "ProviderServerError",
    "ProviderTimeoutError",
    "ProviderTransportError",
    "ProviderTransientError",
    "SegmentKind",
    "SegmentTranslationResult",
    "SegmentValidationErrorCode",
    "SegmentValidationResultDTO",
    "SourceArtifactNotFoundError",
    "TranslatedSegment",
    "TranslatedSegmentInput",
    "TranslationEnqueueResult",
    "TranslationError",
    "TranslationOwnershipLostError",
    "TranslationParagraphDTO",
    "TranslationProvider",
    "TranslationProviderError",
    "TranslationRepository",
    "TranslationRequestDTO",
    "TranslationResultDTO",
    "TranslationRun",
    "TranslationRunErrorCode",
    "TranslationRunInput",
    "TranslationRunNotFoundError",
    "TranslationRunStatus",
    "TranslationSectionDTO",
    "TranslationSegmentDTO",
    "TranslationSegmentNotFoundError",
    "TranslationSegmentRejectedError",
    "TranslationSegmentRequest",
    "TranslationSerializationError",
    "TranslationService",
    "TranslationServiceError",
    "TranslationWarningCode",
    "TranslationWarningDTO",
    "TranslationWorker",
    "ValidationIssueDTO",
    "compute_expected_segments",
    "compute_input_sha256",
    "compute_paragraph_id",
    "compute_snapshot_sha256",
    "glossary_entry_from_json",
    "glossary_entry_to_json",
    "normalize_glossary",
    "resolve_provider",
    "run_error_code",
    "translation_request_from_json",
    "translation_request_to_json",
    "translation_result_from_json",
    "translation_result_to_json",
    "translation_segment_from_json",
    "translation_segment_to_json",
    "translation_warning_to_json",
    "validate_request_dto",
    "validate_segment_result",
]
