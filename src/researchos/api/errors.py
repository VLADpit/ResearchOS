"""Centralized exception handlers for the Paper Discovery API.

Maps domain-level exceptions to stable HTTP responses. Handlers return
fixed, safe messages and never expose raw exception strings, provider
response bodies, credentials or stack traces; the original error is
logged server-side instead. Unexpected exceptions keep FastAPI's default
handling and logging.

Each provider exception subclass is registered explicitly so that
subclass-specific mappings are not resolved through the base
``ProviderError`` handler.
"""

from __future__ import annotations

import logging
import math

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse

from researchos.documents.openaccess.exceptions import (
    OADownloadError,
    OAUrlNotAllowedError,
    UnsafeUrlError,
)
from researchos.documents.service import (
    DocumentNotFoundError,
    DocumentNotReprocessableError,
    DuplicateDocumentError,
    FileTooLargeError,
    InvalidDocumentError,
    PaperNotFoundError,
    UnsupportedFileTypeError,
)
from researchos.documents.storage.base import StorageError
from researchos.documents.structuring.exceptions import (
    ExtractionResultNotFoundError,
    InvalidExtractionPagesError,
    StructuringRunError,
)
from researchos.documents.translation.exceptions import (
    ActiveProviderSettingsProtectedError,
    InvalidGlossaryError,
    InvalidProviderSettingsInputError,
    InvalidSourceArtifactError,
    InvalidTranslationRequestError,
    ProviderConfigurationError,
    ProviderSettingsInUseError,
    ProviderSettingsNotFoundError,
    ProviderSettingsSecretError,
    SourceArtifactNotFoundError,
    TranslationRunNotFoundError,
)
from researchos.documents.visuals.exceptions import (
    VisualDocumentNotFoundError,
    VisualRunConflictError,
    VisualSourceExtractionMismatchError,
)
from researchos.papers.service import ServiceValidationError
from researchos.providers.openalex import (
    ProviderAuthError,
    ProviderClientError,
    ProviderError,
    ProviderRateLimitError,
    ProviderServerError,
    ProviderUnavailableError,
)
from researchos.workspace.exceptions import DocumentNotFoundError as WorkspaceDocumentNotFoundError
from researchos.workspace.exceptions import (
    InvalidReadingPositionError,
    StructuredExtractionNotFoundError,
)
from researchos.workspace.exceptions import PaperNotFoundError as WorkspacePaperNotFoundError

logger = logging.getLogger(__name__)

_SERVICE_VALIDATION_DETAIL = "Invalid request parameters."
_PROVIDER_UNAVAILABLE_DETAIL = "Upstream provider is currently unavailable."
_PROVIDER_RATE_LIMIT_DETAIL = "Upstream provider rate limit exceeded; please retry later."
_PROVIDER_ERROR_DETAIL = "Upstream provider request failed."
_DUPLICATE_DOCUMENT_DETAIL = "A document with this file is already attached to the paper."
_PAPER_NOT_FOUND_DETAIL = "Paper not found."
_FILE_TOO_LARGE_DETAIL = "Uploaded file exceeds the maximum allowed size."
_UNSUPPORTED_FILE_TYPE_DETAIL = "Uploaded file is not a supported PDF document."
_INVALID_DOCUMENT_DETAIL = "Invalid document upload."
_STORAGE_UNAVAILABLE_DETAIL = "Document storage is currently unavailable."
_EXTRACTION_RESULT_NOT_FOUND_DETAIL = "Extraction result not found."
_INVALID_EXTRACTION_PAGES_DETAIL = "Stored extraction pages are invalid."
_STRUCTURING_FAILED_DETAIL = "Document structuring failed."
_SOURCE_ARTIFACT_NOT_FOUND_DETAIL = "Structured extraction not found for this document."
_TRANSLATION_RUN_NOT_FOUND_DETAIL = "Translation run not found."
_INVALID_SOURCE_ARTIFACT_DETAIL = "Stored structured artifact is invalid."
_INVALID_GLOSSARY_DETAIL = "Invalid glossary entries."
_INVALID_TRANSLATION_REQUEST_DETAIL = "Invalid translation request."
_TRANSLATION_PROVIDER_UNAVAILABLE_DETAIL = (
    "Translation provider is not configured or currently unavailable."
)
_PROVIDER_SETTINGS_NOT_FOUND_DETAIL = "Translation provider settings not found."
_ACTIVE_PROVIDER_SETTINGS_DETAIL = (
    "The settings of the currently active translation provider cannot be deleted."
)
_PROVIDER_SETTINGS_IN_USE_DETAIL = (
    "Translation provider settings cannot be deleted while pending or "
    "processing translation runs reference the provider."
)
_INVALID_PROVIDER_SETTINGS_DETAIL = "Invalid translation provider settings."
_PROVIDER_SETTINGS_SECRET_DETAIL = "Translation provider secret store is unavailable."
_OA_URL_NOT_ALLOWED_DETAIL = (
    "The requested URL is not a discovered Open Access location of this paper."
)
_OA_UNSAFE_URL_DETAIL = "The requested URL was rejected by the safety policy."
_OA_DOWNLOAD_FAILED_DETAIL = "Open Access PDF source could not be downloaded."
_DOCUMENT_NOT_FOUND_DETAIL = "Document not found."
_DOCUMENT_NOT_REPROCESSABLE_DETAIL = (
    "Document cannot be reprocessed: only failed documents can be requeued."
)
_READING_POSITION_INVALID_DETAIL = (
    "Invalid reading position for the referenced structured extraction."
)
_VISUAL_RUN_CONFLICT_DETAIL = "Visual extraction run is currently owned by another attempt."


def _log_domain_error(source: str, exc: BaseException) -> None:
    """Record the original error server-side for diagnostics."""
    logger.warning("%s: %s: %s", source, type(exc).__name__, exc)


async def handle_service_validation_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`ServiceValidationError` to HTTP 422 with a safe message."""
    _log_domain_error("Service validation error", exc)
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={"detail": _SERVICE_VALIDATION_DETAIL},
    )


async def handle_provider_rate_limit_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`ProviderRateLimitError` to HTTP 503.

    Adds a ``Retry-After`` header only when the provider supplied a valid
    positive delay.
    """
    _log_domain_error("Provider rate limit error", exc)
    headers: dict[str, str] = {}
    retry_after = exc.retry_after if isinstance(exc, ProviderRateLimitError) else None
    if isinstance(retry_after, (int, float)) and not isinstance(retry_after, bool):
        if retry_after > 0:
            headers["Retry-After"] = str(int(math.ceil(retry_after)))
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": _PROVIDER_RATE_LIMIT_DETAIL},
        headers=headers,
    )


async def handle_provider_unavailable_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`ProviderUnavailableError` to HTTP 503."""
    _log_domain_error("Provider unavailable error", exc)
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": _PROVIDER_UNAVAILABLE_DETAIL},
    )


async def handle_provider_gateway_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map upstream provider failures to HTTP 502.

    Registered for ``ProviderServerError``, ``ProviderClientError``,
    ``ProviderAuthError`` and the base ``ProviderError``.
    """
    _log_domain_error("Provider gateway error", exc)
    return JSONResponse(
        status_code=status.HTTP_502_BAD_GATEWAY,
        content={"detail": _PROVIDER_ERROR_DETAIL},
    )


async def handle_paper_not_found_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`PaperNotFoundError` to HTTP 404.

    Raised by :meth:`DocumentService.upload` when the referenced paper does
    not exist; the check runs inside the service's own transaction so the
    router never autobegins one on the shared request session.
    """
    _log_domain_error("Paper not found error", exc)
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content={"detail": _PAPER_NOT_FOUND_DETAIL},
    )


async def handle_duplicate_document_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`DuplicateDocumentError` to HTTP 409."""
    _log_domain_error("Duplicate document error", exc)
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content={"detail": _DUPLICATE_DOCUMENT_DETAIL},
    )


async def handle_file_too_large_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`FileTooLargeError` to HTTP 413."""
    _log_domain_error("File too large error", exc)
    return JSONResponse(
        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
        content={"detail": _FILE_TOO_LARGE_DETAIL},
    )


async def handle_unsupported_file_type_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`UnsupportedFileTypeError` to HTTP 415."""
    _log_domain_error("Unsupported file type error", exc)
    return JSONResponse(
        status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
        content={"detail": _UNSUPPORTED_FILE_TYPE_DETAIL},
    )


async def handle_invalid_document_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`InvalidDocumentError` to HTTP 422."""
    _log_domain_error("Invalid document error", exc)
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={"detail": _INVALID_DOCUMENT_DETAIL},
    )


async def handle_storage_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map storage infrastructure failures to HTTP 503.

    Storage errors are infrastructure problems, not user input problems,
    so they must not be masked as validation errors; the original exception
    is logged server-side instead of being exposed.
    """
    _log_domain_error("Storage error", exc)
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": _STORAGE_UNAVAILABLE_DETAIL},
    )


async def handle_extraction_result_not_found_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`ExtractionResultNotFoundError` to HTTP 404."""
    _log_domain_error("Extraction result not found error", exc)
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content={"detail": _EXTRACTION_RESULT_NOT_FOUND_DETAIL},
    )


async def handle_invalid_extraction_pages_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`InvalidExtractionPagesError` to HTTP 422.

    Malformed stored page data is a content problem, not an availability
    problem; the message stays generic because page text is untrusted.
    """
    _log_domain_error("Invalid extraction pages error", exc)
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={"detail": _INVALID_EXTRACTION_PAGES_DETAIL},
    )


async def handle_structuring_run_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`StructuringRunError` to HTTP 500.

    Segmentation or serialization failures are internal errors: the original
    exception is logged server-side and only a fixed, safe message is
    returned.
    """
    _log_domain_error("Structuring run error", exc)
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": _STRUCTURING_FAILED_DETAIL},
    )


async def handle_source_artifact_not_found_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`SourceArtifactNotFoundError` to HTTP 404.

    A missing or foreign artifact (and a missing document in the same chain)
    is reported identically so ownership never leaks.
    """
    _log_domain_error("Source artifact not found error", exc)
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content={"detail": _SOURCE_ARTIFACT_NOT_FOUND_DETAIL},
    )


async def handle_translation_run_not_found_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`TranslationRunNotFoundError` to HTTP 404."""
    _log_domain_error("Translation run not found error", exc)
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content={"detail": _TRANSLATION_RUN_NOT_FOUND_DETAIL},
    )


async def handle_invalid_source_artifact_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`InvalidSourceArtifactError` to HTTP 422.

    An undeserializable stored artifact is a content problem, not an
    availability problem; the message stays generic because artifact payloads
    are untrusted.
    """
    _log_domain_error("Invalid source artifact error", exc)
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={"detail": _INVALID_SOURCE_ARTIFACT_DETAIL},
    )


async def handle_invalid_glossary_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`InvalidGlossaryError` to HTTP 422 (conflicting glossary
    duplicates, §6.1)."""
    _log_domain_error("Invalid glossary error", exc)
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={"detail": _INVALID_GLOSSARY_DETAIL},
    )


async def handle_invalid_translation_request_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`InvalidTranslationRequestError` to HTTP 422."""
    _log_domain_error("Invalid translation request error", exc)
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={"detail": _INVALID_TRANSLATION_REQUEST_DETAIL},
    )


async def handle_translation_provider_configuration_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`ProviderConfigurationError` to HTTP 503.

    Missing or invalid translation provider settings are an availability
    problem, not a user input problem; the original exception (which never
    embeds credentials or endpoints) is logged server-side instead of being
    exposed.
    """
    _log_domain_error("Translation provider configuration error", exc)
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": _TRANSLATION_PROVIDER_UNAVAILABLE_DETAIL},
    )


async def handle_provider_settings_not_found_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`ProviderSettingsNotFoundError` to HTTP 404 (Task T4.2-A).

    Unknown provider names and missing settings rows are reported identically
    so the API cannot be used to enumerate beyond the fixed registry.
    """
    _log_domain_error("Provider settings not found error", exc)
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content={"detail": _PROVIDER_SETTINGS_NOT_FOUND_DETAIL},
    )


async def handle_active_provider_settings_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`ActiveProviderSettingsProtectedError` to HTTP 409."""
    _log_domain_error("Active provider settings protection error", exc)
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content={"detail": _ACTIVE_PROVIDER_SETTINGS_DETAIL},
    )


async def handle_provider_settings_in_use_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`ProviderSettingsInUseError` to HTTP 409 (Task T4.2-B audit).

    Deleting a provider whose settings queued/running ``translation_runs``
    still resolve from is a conflict with live work, never a client input
    problem; the fixed safe message carries no run ids or endpoints.
    """
    _log_domain_error("Provider settings in-use error", exc)
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content={"detail": _PROVIDER_SETTINGS_IN_USE_DETAIL},
    )


async def handle_invalid_provider_settings_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`InvalidProviderSettingsInputError` to HTTP 422.

    The message stays generic: settings payloads may carry endpoint URLs that
    could embed credentials, so the concrete reason is logged server-side.
    """
    _log_domain_error("Invalid provider settings error", exc)
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={"detail": _INVALID_PROVIDER_SETTINGS_DETAIL},
    )


async def handle_provider_settings_secret_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`ProviderSettingsSecretError` to HTTP 503.

    An unavailable/invalid master key or an undecryptable token is an
    infrastructure problem; the original exception never carries key material
    and is logged server-side instead of being exposed (AGENTS.md §8).
    """
    _log_domain_error("Provider settings secret error", exc)
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": _PROVIDER_SETTINGS_SECRET_DETAIL},
    )


def handle_oa_url_not_allowed_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`OAUrlNotAllowedError` to HTTP 422.

    An arbitrary client-provided URL that is not a discovered Open Access
    location is a rejected input, never a server problem.
    """
    _log_domain_error("OA URL not allowed error", exc)
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={"detail": _OA_URL_NOT_ALLOWED_DETAIL},
    )


def handle_oa_unsafe_url_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`UnsafeUrlError` to HTTP 400.

    The safety validator rejected the URL (scheme, credentials or resolved
    IP policy); the concrete reason is logged server-side, never exposed.
    """
    _log_domain_error("OA unsafe URL error", exc)
    return JSONResponse(
        status_code=status.HTTP_400_BAD_REQUEST,
        content={"detail": _OA_UNSAFE_URL_DETAIL},
    )


def handle_oa_download_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`OADownloadError` to HTTP 502.

    Remote-source failures are upstream problems, not client input problems.
    """
    _log_domain_error("OA download error", exc)
    return JSONResponse(
        status_code=status.HTTP_502_BAD_GATEWAY,
        content={"detail": _OA_DOWNLOAD_FAILED_DETAIL},
    )


def handle_document_not_found_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map the documents-domain :class:`DocumentNotFoundError` to HTTP 404."""
    _log_domain_error("Document not found error", exc)
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content={"detail": _DOCUMENT_NOT_FOUND_DETAIL},
    )


def handle_document_not_reprocessable_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`DocumentNotReprocessableError` to HTTP 409."""
    _log_domain_error("Document not reprocessable error", exc)
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content={"detail": _DOCUMENT_NOT_REPROCESSABLE_DETAIL},
    )


def handle_workspace_document_not_found_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map the workspace-domain :class:`DocumentNotFoundError` to HTTP 404."""
    _log_domain_error("Workspace document not found error", exc)
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content={"detail": _DOCUMENT_NOT_FOUND_DETAIL},
    )


def handle_structured_extraction_not_found_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map the workspace-domain structured-extraction error to HTTP 404."""
    _log_domain_error("Structured extraction not found error", exc)
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content={"detail": _SOURCE_ARTIFACT_NOT_FOUND_DETAIL},
    )


def handle_invalid_reading_position_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`InvalidReadingPositionError` to HTTP 422.

    A position that conflicts with the referenced paper/document/artifact
    chain (foreign document, unknown section, out-of-range paragraph) is a
    rejected input, never a server problem.
    """
    _log_domain_error("Invalid reading position error", exc)
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={"detail": _READING_POSITION_INVALID_DETAIL},
    )


def handle_visual_document_not_found_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map the visuals-domain :class:`VisualDocumentNotFoundError` to HTTP 404."""
    _log_domain_error("Visual document not found error", exc)
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content={"detail": _DOCUMENT_NOT_FOUND_DETAIL},
    )


def handle_visual_source_extraction_mismatch_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`VisualSourceExtractionMismatchError` to HTTP 404.

    A missing or foreign extraction result (and a missing document in the
    same chain) is reported identically so ownership never leaks.
    """
    _log_domain_error("Visual source extraction mismatch error", exc)
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content={"detail": _EXTRACTION_RESULT_NOT_FOUND_DETAIL},
    )


def handle_visual_run_conflict_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Map :class:`VisualRunConflictError` to HTTP 409.

    The synchronous run path reports an actively owned run as a conflict;
    worker ownership internals (token, lease) are never exposed.
    """
    _log_domain_error("Visual run conflict error", exc)
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content={"detail": _VISUAL_RUN_CONFLICT_DETAIL},
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Register all domain exception handlers on the application."""
    app.add_exception_handler(ServiceValidationError, handle_service_validation_error)
    app.add_exception_handler(ProviderRateLimitError, handle_provider_rate_limit_error)
    app.add_exception_handler(ProviderUnavailableError, handle_provider_unavailable_error)
    app.add_exception_handler(ProviderServerError, handle_provider_gateway_error)
    app.add_exception_handler(ProviderClientError, handle_provider_gateway_error)
    app.add_exception_handler(ProviderAuthError, handle_provider_gateway_error)
    app.add_exception_handler(ProviderError, handle_provider_gateway_error)
    app.add_exception_handler(PaperNotFoundError, handle_paper_not_found_error)
    app.add_exception_handler(DuplicateDocumentError, handle_duplicate_document_error)
    app.add_exception_handler(FileTooLargeError, handle_file_too_large_error)
    app.add_exception_handler(UnsupportedFileTypeError, handle_unsupported_file_type_error)
    app.add_exception_handler(InvalidDocumentError, handle_invalid_document_error)
    app.add_exception_handler(StorageError, handle_storage_error)
    app.add_exception_handler(
        ExtractionResultNotFoundError, handle_extraction_result_not_found_error
    )
    app.add_exception_handler(InvalidExtractionPagesError, handle_invalid_extraction_pages_error)
    app.add_exception_handler(StructuringRunError, handle_structuring_run_error)
    app.add_exception_handler(SourceArtifactNotFoundError, handle_source_artifact_not_found_error)
    app.add_exception_handler(TranslationRunNotFoundError, handle_translation_run_not_found_error)
    app.add_exception_handler(InvalidSourceArtifactError, handle_invalid_source_artifact_error)
    app.add_exception_handler(InvalidGlossaryError, handle_invalid_glossary_error)
    app.add_exception_handler(
        InvalidTranslationRequestError, handle_invalid_translation_request_error
    )
    app.add_exception_handler(
        ProviderConfigurationError, handle_translation_provider_configuration_error
    )
    app.add_exception_handler(
        ProviderSettingsNotFoundError, handle_provider_settings_not_found_error
    )
    app.add_exception_handler(
        ActiveProviderSettingsProtectedError, handle_active_provider_settings_error
    )
    app.add_exception_handler(ProviderSettingsInUseError, handle_provider_settings_in_use_error)
    app.add_exception_handler(
        InvalidProviderSettingsInputError, handle_invalid_provider_settings_error
    )
    app.add_exception_handler(ProviderSettingsSecretError, handle_provider_settings_secret_error)
    app.add_exception_handler(OAUrlNotAllowedError, handle_oa_url_not_allowed_error)
    app.add_exception_handler(UnsafeUrlError, handle_oa_unsafe_url_error)
    app.add_exception_handler(OADownloadError, handle_oa_download_error)
    app.add_exception_handler(DocumentNotFoundError, handle_document_not_found_error)
    app.add_exception_handler(
        DocumentNotReprocessableError, handle_document_not_reprocessable_error
    )
    app.add_exception_handler(WorkspacePaperNotFoundError, handle_paper_not_found_error)
    app.add_exception_handler(
        WorkspaceDocumentNotFoundError, handle_workspace_document_not_found_error
    )
    app.add_exception_handler(
        StructuredExtractionNotFoundError, handle_structured_extraction_not_found_error
    )
    app.add_exception_handler(InvalidReadingPositionError, handle_invalid_reading_position_error)
    app.add_exception_handler(VisualDocumentNotFoundError, handle_visual_document_not_found_error)
    app.add_exception_handler(
        VisualSourceExtractionMismatchError, handle_visual_source_extraction_mismatch_error
    )
    app.add_exception_handler(VisualRunConflictError, handle_visual_run_conflict_error)
