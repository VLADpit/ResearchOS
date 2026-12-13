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

from researchos.papers.service import ServiceValidationError
from researchos.providers.openalex import (
    ProviderAuthError,
    ProviderClientError,
    ProviderError,
    ProviderRateLimitError,
    ProviderServerError,
    ProviderUnavailableError,
)

logger = logging.getLogger(__name__)

_SERVICE_VALIDATION_DETAIL = "Invalid request parameters."
_PROVIDER_UNAVAILABLE_DETAIL = "Upstream provider is currently unavailable."
_PROVIDER_RATE_LIMIT_DETAIL = "Upstream provider rate limit exceeded; please retry later."
_PROVIDER_ERROR_DETAIL = "Upstream provider request failed."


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


def register_exception_handlers(app: FastAPI) -> None:
    """Register all domain exception handlers on the application."""
    app.add_exception_handler(ServiceValidationError, handle_service_validation_error)
    app.add_exception_handler(ProviderRateLimitError, handle_provider_rate_limit_error)
    app.add_exception_handler(ProviderUnavailableError, handle_provider_unavailable_error)
    app.add_exception_handler(ProviderServerError, handle_provider_gateway_error)
    app.add_exception_handler(ProviderClientError, handle_provider_gateway_error)
    app.add_exception_handler(ProviderAuthError, handle_provider_gateway_error)
    app.add_exception_handler(ProviderError, handle_provider_gateway_error)
