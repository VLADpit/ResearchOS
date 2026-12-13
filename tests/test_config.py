import os

import pytest

from researchos.core.config import Settings, get_settings


def test_settings_defaults() -> None:
    """Settings load with expected defaults when env vars are absent."""
    os.environ.pop("APP_NAME", None)
    os.environ.pop("APP_ENV", None)
    os.environ.pop("DEBUG", None)
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.app_name == "researchos"
    assert settings.app_env == "development"
    assert settings.debug is False


def test_settings_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Settings override values from environment variables."""
    monkeypatch.setenv("APP_NAME", "test-researchos")
    monkeypatch.setenv("APP_ENV", "testing")
    monkeypatch.setenv("DEBUG", "true")
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.app_name == "test-researchos"
    assert settings.app_env == "testing"
    assert settings.debug is True


def test_settings_returns_settings_instance() -> None:
    """get_settings returns a Settings instance."""
    settings = get_settings()
    assert isinstance(settings, Settings)


def test_openalex_api_key_default_none() -> None:
    """OPENALEX_API_KEY defaults to None when not set."""
    os.environ.pop("OPENALEX_API_KEY", None)
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.openalex_api_key is None


def test_openalex_api_key_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """OPENALEX_API_KEY is loaded from environment variable."""
    monkeypatch.setenv("OPENALEX_API_KEY", "test-secret-key-123")
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.openalex_api_key == "test-secret-key-123"
