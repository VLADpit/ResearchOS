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
