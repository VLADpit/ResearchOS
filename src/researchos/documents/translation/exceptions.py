"""Exceptions of the EN→RU translation engine.

Contract-level errors (JSON serialization, domain validation of DTOs and the
glossary snapshot) derive from :class:`TranslationError`. The input-validation
ones also derive from :class:`ValueError` so callers may treat them as
ordinary validation failures. Messages are deliberately generic and never
embed untrusted document content (paragraph text, provider output).

Provider errors (Task 06.3) derive from :class:`TranslationProviderError` and
are split into typed categories: configuration, transport, timeout, HTTP
status, malformed response and missing content. Each category carries a
``retryable`` class attribute recording whether the failure may be retried
within the run lifecycle's bounded budget — the retry/resume orchestration
itself belongs to the worker, never to the provider. Service and worker
workflow failures belong to their own milestone steps and are out of scope
for this module.
"""

from enum import StrEnum
from typing import TYPE_CHECKING, ClassVar

if TYPE_CHECKING:
    from collections.abc import Sequence

    from .dto import ValidationIssueDTO


class TranslationError(Exception):
    """Base class for all translation-engine contract errors."""


class TranslationSerializationError(TranslationError, ValueError):
    """Base class for translation DTO serialization payload errors.

    Derives from :class:`ValueError` like the other input validation errors:
    a serialized payload is untrusted input and must fail loudly instead of
    being silently coerced, discarded or repaired.
    """


class InvalidPayloadError(TranslationSerializationError):
    """Raised for malformed payloads: missing fields, wrong types, unknown
    keys or structurally invalid objects."""


class InvalidEnumValueError(TranslationSerializationError):
    """Raised when a payload field carries a value outside its stable enum
    contract (segment kind, section label)."""


class InvalidTranslationRequestError(TranslationError, ValueError):
    """Raised when a :class:`~researchos.documents.translation.dto.
    TranslationRequestDTO` violates a domain invariant: fixed language pair,
    hash format, segment identity, kind/index coherence or glossary
    normalization."""


class InvalidGlossaryError(TranslationError, ValueError):
    """Raised when a glossary snapshot cannot be normalized: conflicting
    duplicate entries for the same ``source_term`` (§6.1)."""


# ---------------------------------------------------------------------------
# Provider errors (Task 06.3, design contract §7.1)
# ---------------------------------------------------------------------------
#
# Providers raise only subclasses of ``TranslationProviderError`` and never
# let raw HTTP client exceptions escape. Messages never embed the API key,
# raw response bodies or untrusted document content.


class TranslationProviderError(TranslationError):
    """Base class of all ``TranslationProvider`` implementation errors.

    ``retryable`` records whether the failure may succeed on a later attempt
    within the run lifecycle's bounded per-segment budget. The provider never
    retries by itself: retry/resume orchestration belongs to the worker and
    the run state machine (§8.4, §11).
    """

    retryable: ClassVar[bool] = False


class ProviderConfigurationError(TranslationProviderError):
    """Missing or invalid provider configuration (base URL, model, timeout).

    Non-retryable: the same configuration would fail identically on every
    attempt (run error code ``provider_configuration``, §11.2).
    """


class ProviderTransientError(TranslationProviderError):
    """Transient upstream failure that may succeed on a later attempt.

    Retryable within the bounded budget (run error code ``provider_transient``,
    §11.2).
    """

    retryable: ClassVar[bool] = True


class ProviderTransportError(ProviderTransientError):
    """Endpoint unreachable or network-level failure (DNS, connection, TLS).

    The message never embeds the original exception text because upstream
    error strings may contain request details.
    """


class ProviderTimeoutError(ProviderTransientError):
    """The provider request did not complete within the configured timeout."""


class ProviderRateLimitedError(ProviderTransientError):
    """HTTP 429 from the provider.

    ``retry_after_seconds`` carries the bounded ``Retry-After`` value parsed
    from the response (delta-seconds or HTTP-date, capped), or ``None`` when
    the header is absent or unparsable. The provider itself never sleeps or
    retries: honoring the delay is the worker's decision.
    """

    def __init__(self, message: str, retry_after_seconds: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class ProviderServerError(ProviderTransientError):
    """HTTP 5xx from the provider."""

    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


class ProviderClientError(TranslationProviderError):
    """Non-retryable HTTP 4xx (other than 429) from the provider.

    A permanent client error never succeeds on retry (AGENTS.md: permanent
    client errors are not retried; run error code
    ``provider_client_permanent``, §11.2). The response body is never embedded
    in the message because provider error bodies are untrusted content.
    """

    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


class ProviderResponseError(TranslationProviderError):
    """Malformed or unparseable provider output.

    Retryable within the bounded budget (run error code
    ``provider_response_malformed``, §11.2): a nondeterministic model may
    produce a well-formed answer on a later attempt.
    """

    retryable: ClassVar[bool] = True


class ProviderMissingContentError(ProviderResponseError):
    """The response carried no usable content (no choices, empty message
    content or a non-success status without a payload)."""


# ---------------------------------------------------------------------------
# Persisted provider settings secret errors (Task T4.1)
# ---------------------------------------------------------------------------
#
# Raised while encrypting/decrypting the API key of persisted provider
# settings. Messages never embed key material, ciphertext or master-key
# provenance details (AGENTS.md §8).


class ProviderSettingsSecretError(TranslationError):
    """Base class of persisted-provider-settings secret handling failures."""


class MasterKeyUnavailableError(ProviderSettingsSecretError):
    """No usable settings master key could be resolved.

    Raised when neither the environment variable nor the platform-protected
    (DPAPI on Windows) master-key store yields a key, or when reading/
    decrypting the protected store fails. Non-recoverable at runtime: the
    operator must provision a master key.
    """


class InvalidMasterKeyError(ProviderSettingsSecretError):
    """A resolved master key is not a valid Fernet key.

    Raised for malformed key material so a wrong key fails loudly at cipher
    construction instead of silently producing undecryptable ciphertext.
    """


class SecretDecryptError(ProviderSettingsSecretError):
    """A persisted ciphertext could not be decrypted.

    Raised for a wrong master key, a corrupted or tampered token. The
    underlying ``InvalidToken`` exception stays attached as context.
    """


class MasterKeyAlreadyExistsError(ProviderSettingsSecretError):
    """Master-key initialization was refused because a key file exists.

    Initialization is create-only: an existing (possibly corrupt) key file is
    never silently replaced, so a failed start can never destroy access to
    previously stored secrets. Delete or rotate the file explicitly to
    re-initialize.
    """


# ---------------------------------------------------------------------------
# Provider settings API workflow errors (Task T4.2-A)
# ---------------------------------------------------------------------------
#
# Raised by ``ProviderSettingsService`` only. Messages never embed API keys,
# ciphertext, master-key provenance or raw endpoint URLs that may carry
# credentials (AGENTS.md §8): offending providers are identified by their
# stable registry name, never by secret material.


class ProviderSettingsServiceError(TranslationError):
    """Base class of ``ProviderSettingsService`` workflow failures."""


class ProviderSettingsNotFoundError(ProviderSettingsServiceError):
    """The requested provider name is unknown or has no stored settings row.

    An unknown provider name and a missing settings row are reported
    identically so the caller cannot enumerate anything beyond the fixed
    registry vocabulary.
    """


class ActiveProviderSettingsProtectedError(ProviderSettingsServiceError):
    """Deletion of the currently active provider's settings was refused.

    The active provider is the persisted ``is_active`` choice (Task T4.2-B)
    and must keep its runtime configuration; switching providers is an
    explicit reconfiguration (activate another provider), never an accidental
    delete.
    """


class ProviderSettingsInUseError(ProviderSettingsServiceError):
    """Deletion was refused because non-terminal translation runs need it.

    Queued (``pending``) or running (``processing``) ``translation_runs`` rows
    resolve their runtime material from the provider's settings row at claim
    time, so deleting the row while such runs exist would strand them with a
    terminal configuration failure. Switching providers does not help: the
    runs keep their frozen ``provider_name`` until they reach a terminal state.
    """


class InvalidProviderSettingsInputError(ProviderSettingsServiceError, ValueError):
    """A settings payload violates a domain rule.

    Covers per-provider field requirements (``openai_compatible`` needs a
    base URL and a model; ``local_llama`` rejects user-supplied endpoints and
    keys and pins its model), URL shape rules beyond the SSRF policy and
    missing runtime material for a test-connection probe. URL safety policy
    violations raise ``UnsafeUrlError`` instead and are mapped separately.
    """


# ---------------------------------------------------------------------------
# Service workflow errors (Task 06.5, design contract §9, §11.2)
# ---------------------------------------------------------------------------
#
# Raised by ``TranslationService`` only. Messages never embed document text,
# provider output, credentials or endpoints (AGENTS.md §8): offending values
# are identified by stable ids (run/extraction ids, paragraph_id), never by
# their content.


class TranslationRunErrorCode(StrEnum):
    """Stable run-level error codes persisted in ``error_code`` (§11.2).

    The code set is part of the persisted contract: existing values must never
    be renamed or repurposed. ``translation_incomplete`` and
    ``translation_interrupted`` are produced by the worker's completeness gate
    and lease-recovery paths; they are enumerated here because §11.2 defines
    the full table in one place and the worker imports this contract.
    """

    PROVIDER_CONFIGURATION = "provider_configuration"
    PROVIDER_TRANSIENT = "provider_transient"
    PROVIDER_CLIENT_PERMANENT = "provider_client_permanent"
    PROVIDER_RESPONSE_MALFORMED = "provider_response_malformed"
    VALIDATION_PERMANENT = "validation_permanent"
    TRANSLATION_INCOMPLETE = "translation_incomplete"
    INVALID_SOURCE_ARTIFACT = "invalid_source_artifact"
    TRANSLATION_INTERRUPTED = "translation_interrupted"


class TranslationServiceError(TranslationError):
    """Base class of ``TranslationService`` workflow failures."""


class SourceArtifactNotFoundError(TranslationServiceError):
    """The requested document/artifact chain does not exist or is out of scope.

    A foreign or missing artifact is reported identically so the caller cannot
    learn which document owns another artifact (same convention as
    ``ExtractionResultNotFoundError`` in the structuring layer).
    """


class TranslationRunNotFoundError(TranslationServiceError):
    """No translation run exists with the requested id."""


class InvalidSourceArtifactError(TranslationServiceError):
    """The stored ``StructuredExtraction`` cannot be deserialized (§11.2).

    The underlying serialization exception stays attached as context; its
    message is never re-raised verbatim because artifact payloads are untrusted
    input.
    """


class TranslationSegmentNotFoundError(TranslationServiceError):
    """The requested ``paragraph_id`` is not part of the artifact's expected set."""


class TranslationSegmentRejectedError(TranslationServiceError):
    """Hard per-segment validation rejected the provider result (§5.2, §10).

    Attributes:
        paragraph_id: Identity key of the rejected segment.
        errors: The structured hard validation issues; their messages are
            generic and never embed untrusted provider output verbatim.
    """

    def __init__(
        self,
        message: str,
        paragraph_id: str,
        errors: "Sequence[ValidationIssueDTO]",
    ) -> None:
        super().__init__(message)
        self.paragraph_id = paragraph_id
        self.errors: tuple["ValidationIssueDTO", ...] = tuple(errors)


class TranslationOwnershipLostError(TranslationError):
    """The worker's claim on a run was lost while an attempt was in flight.

    Raised when a token-guarded persistence primitive (for example the
    ownership probe inside :meth:`TranslationRepository.insert_segment`)
    matches zero rows: another worker owns the run now, or the lease was
    recovered. This is control flow, never a persisted ``error_code``:
    :func:`run_error_code` deliberately has no mapping for it, and the
    worker abandons the attempt without writing anything.
    """


def run_error_code(exc: BaseException) -> "TranslationRunErrorCode | None":
    """Map a lower-layer exception to its stable §11.2 run-level error code.

    Provider categories map as: configuration → ``provider_configuration``,
    transient HTTP (429/5xx)/timeout/transport → ``provider_transient``,
    permanent client HTTP 4xx (other than 429) → ``provider_client_permanent``,
    malformed response → ``provider_response_malformed``. Service failures map
    as: undeserializable artifact → ``invalid_source_artifact``, hard segment
    validation rejection → ``validation_permanent``.

    Returns ``None`` for exceptions without a run-level mapping (caller-side
    control-flow errors, persistence failures, programming errors): those never
    become a persisted ``error_code``. The retry/reschedule decision for the
    returned code belongs to the worker (§11.1), not to this function.
    """
    if isinstance(exc, ProviderConfigurationError):
        return TranslationRunErrorCode.PROVIDER_CONFIGURATION
    if isinstance(exc, ProviderTransientError):
        return TranslationRunErrorCode.PROVIDER_TRANSIENT
    if isinstance(exc, ProviderClientError):
        return TranslationRunErrorCode.PROVIDER_CLIENT_PERMANENT
    if isinstance(exc, ProviderResponseError):
        return TranslationRunErrorCode.PROVIDER_RESPONSE_MALFORMED
    if isinstance(exc, InvalidSourceArtifactError):
        return TranslationRunErrorCode.INVALID_SOURCE_ARTIFACT
    if isinstance(exc, TranslationSegmentRejectedError):
        return TranslationRunErrorCode.VALIDATION_PERMANENT
    return None
