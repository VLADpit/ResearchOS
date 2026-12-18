"""Tests for the desktop supervisor runtime settings (Task 07.5-E1).

Covers the new default-off Settings fields (ROS_HOST/ROS_PORT/ROS_API_TOKEN/
CORS_ORIGIN/ROS_SHUTDOWN_FILE), the API token middleware and the extra CORS
origin. All existing development defaults must remain untouched.
"""

from collections.abc import AsyncGenerator
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.api.deps import get_paper_service
from researchos.core.auth import TOKEN_HEADER
from researchos.core.config import Settings, get_settings
from researchos.core.database import get_session
from researchos.main import create_app
from researchos.papers.dto import PaperSearchResult

_DESKTOP_ENV_VARS = (
    "ROS_HOST",
    "ROS_PORT",
    "ROS_API_TOKEN",
    "CORS_ORIGIN",
    "ROS_SHUTDOWN_FILE",
)


@pytest.fixture(autouse=True)
def _clear_settings_cache() -> AsyncGenerator[None, None]:
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


class _StubPaperService:
    """Minimal service double: the papers list route only needs list_papers."""

    async def list_papers(
        self,
        page: int,
        per_page: int,
        *,
        search: str | None = None,
        is_favorite: bool | None = None,
        read_status: str | None = None,
        sort: object = None,
    ) -> PaperSearchResult:
        return PaperSearchResult(papers=[], total=0, page=page, per_page=per_page)


def _fresh_client() -> AsyncClient:
    """Build an ASGI client with the DB dependency mocked out.

    Settings (including ROS_API_TOKEN / CORS_ORIGIN) are read from the
    current environment; set them via ``monkeypatch`` before calling.
    """
    mock_session = AsyncMock(spec=AsyncSession)
    mock_session.execute = AsyncMock()

    async def override_get_session() -> AsyncGenerator[AsyncSession, None]:
        yield mock_session  # type: ignore[misc]

    async def override_get_paper_service() -> AsyncGenerator[object, None]:
        yield _StubPaperService()

    app = create_app()
    app.dependency_overrides[get_session] = override_get_session
    app.dependency_overrides[get_paper_service] = override_get_paper_service
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


class TestDesktopSettings:
    def test_defaults_preserve_dev_behaviour(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for name in _DESKTOP_ENV_VARS:
            monkeypatch.delenv(name, raising=False)
        settings = Settings(_env_file=None)
        assert settings.ros_host == "0.0.0.0"
        assert settings.ros_port == 8000
        assert settings.api_token is None
        assert settings.cors_origin is None
        assert settings.shutdown_file is None

    def test_desktop_env_overrides(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("ROS_HOST", "127.0.0.1")
        monkeypatch.setenv("ROS_PORT", "8765")
        monkeypatch.setenv("ROS_API_TOKEN", "secret-token-value")
        monkeypatch.setenv("CORS_ORIGIN", "http://tauri.localhost")
        monkeypatch.setenv("ROS_SHUTDOWN_FILE", str(tmp_path / "shutdown.signal"))
        settings = get_settings()
        assert settings.ros_host == "127.0.0.1"
        assert settings.ros_port == 8765
        assert isinstance(settings.api_token, SecretStr)
        assert settings.api_token.get_secret_value() == "secret-token-value"
        assert settings.cors_origin == "http://tauri.localhost"
        assert settings.shutdown_file == tmp_path / "shutdown.signal"

    def test_token_never_appears_in_settings_repr(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ROS_API_TOKEN", "super-secret-token-xyz")
        settings = get_settings()
        assert "super-secret-token-xyz" not in repr(settings)

    def test_invalid_port_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ROS_PORT", "0")
        with pytest.raises(ValueError):
            Settings(_env_file=None)


class TestApiTokenMiddleware:
    async def test_health_stays_open_without_token(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ROS_API_TOKEN", "t0k")
        async with _fresh_client() as client:
            response = await client.get("/health")
        assert response.status_code == 200

    async def test_api_request_without_token_is_rejected(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ROS_API_TOKEN", "t0k")
        async with _fresh_client() as client:
            response = await client.get("/api/v1/papers")
        assert response.status_code == 401

    async def test_api_request_with_wrong_token_is_rejected(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ROS_API_TOKEN", "t0k")
        async with _fresh_client() as client:
            response = await client.get("/api/v1/papers", headers={TOKEN_HEADER: "wrong"})
        assert response.status_code == 401

    async def test_api_request_with_correct_token_passes(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ROS_API_TOKEN", "good-token")
        async with _fresh_client() as client:
            response = await client.get("/api/v1/papers", headers={TOKEN_HEADER: "good-token"})
        # Reaches the (mocked) route handler instead of the auth gate.
        assert response.status_code == 200

    async def test_no_token_configured_keeps_open_api(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("ROS_API_TOKEN", raising=False)
        async with _fresh_client() as client:
            response = await client.get("/api/v1/papers")
        assert response.status_code == 200


class TestCorsOrigin:
    async def test_preflight_allows_configured_tauri_origin(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("CORS_ORIGIN", "http://tauri.localhost")
        async with _fresh_client() as client:
            response = await client.options(
                "/api/v1/papers",
                headers={
                    "Origin": "http://tauri.localhost",
                    "Access-Control-Request-Method": "GET",
                },
            )
        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == "http://tauri.localhost"

    async def test_no_cors_headers_without_configuration(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("CORS_ORIGIN", raising=False)
        async with _fresh_client() as client:
            response = await client.get("/api/v1/papers", headers={"Origin": "http://evil.example"})
        assert "access-control-allow-origin" not in response.headers
