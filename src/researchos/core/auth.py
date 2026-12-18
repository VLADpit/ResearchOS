"""Per-run API token authentication for packaged desktop builds (Task 07.5-E1).

The middleware is inert unless the application was started with an explicit
``ROS_API_TOKEN``. When active, every request under ``/api/`` must carry a
matching ``X-ROS-Token`` header; health endpoints (``/health``) stay open so
the desktop supervisor can probe readiness without holding the token.

Security notes:

- The comparison is constant-time (``hmac.compare_digest``) to avoid timing
  leaks of the token value.
- The token is never logged, never included in error responses and never
  echoed back by any endpoint.
- CORS is *not* part of this protection: a non-browser local process ignores
  CORS entirely, so the token gate is the actual local-API protection.
"""

from __future__ import annotations

import hmac

from pydantic import SecretStr
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp

TOKEN_HEADER = "X-ROS-Token"
_PROTECTED_PREFIX = "/api/"


class ApiTokenAuthMiddleware(BaseHTTPMiddleware):
    """Reject ``/api/`` requests whose ``X-ROS-Token`` header does not match."""

    def __init__(self, app: ASGIApp, token: SecretStr) -> None:
        super().__init__(app)
        self._token = token

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        if not request.url.path.startswith(_PROTECTED_PREFIX):
            return await call_next(request)
        provided = request.headers.get(TOKEN_HEADER, "")
        expected = self._token.get_secret_value()
        if not provided or not hmac.compare_digest(provided, expected):
            # The response never reveals the expected token or its length.
            return JSONResponse({"detail": "Not authenticated"}, status_code=401)
        return await call_next(request)
