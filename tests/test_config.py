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


_TRANSLATION_PROVIDER_ENV_VARS = (
    "TRANSLATION_PROVIDER_BASE_URL",
    "TRANSLATION_PROVIDER_API_KEY",
    "TRANSLATION_PROVIDER_MODEL",
)


def test_translation_provider_settings_defaults() -> None:
    """Translation provider settings default to unset (runtime-only values)."""
    for var in _TRANSLATION_PROVIDER_ENV_VARS:
        os.environ.pop(var, None)
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.translation_provider_base_url is None
    assert settings.translation_provider_api_key is None
    assert settings.translation_provider_model is None
    assert settings.translation_provider_timeout_seconds == 60.0


def test_translation_provider_settings_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Translation provider settings are loaded from environment variables."""
    monkeypatch.setenv("TRANSLATION_PROVIDER_BASE_URL", "https://llm.example.test/v1")
    monkeypatch.setenv("TRANSLATION_PROVIDER_API_KEY", "test-provider-key")
    monkeypatch.setenv("TRANSLATION_PROVIDER_MODEL", "test-model")
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.translation_provider_base_url == "https://llm.example.test/v1"
    assert settings.translation_provider_api_key == "test-provider-key"
    assert settings.translation_provider_model == "test-model"


_TRANSLATION_WORKER_ENV_VARS = (
    "TRANSLATION_WORKER_ENABLED",
    "TRANSLATION_WORKER_POLL_INTERVAL_SECONDS",
    "TRANSLATION_WORKER_LEASE_DURATION_SECONDS",
    "TRANSLATION_WORKER_HEARTBEAT_INTERVAL_SECONDS",
    "TRANSLATION_WORKER_MAX_ATTEMPTS",
    "TRANSLATION_WORKER_DRAIN_TIMEOUT_SECONDS",
)


def test_translation_worker_settings_defaults() -> None:
    """Translation worker settings default to disabled with sane values."""
    for var in _TRANSLATION_WORKER_ENV_VARS:
        os.environ.pop(var, None)
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.translation_worker_enabled is False
    assert settings.translation_worker_poll_interval_seconds == 5.0
    assert settings.translation_worker_lease_duration_seconds == 60.0
    assert settings.translation_worker_heartbeat_interval_seconds == 20.0
    assert settings.translation_worker_max_attempts == 3
    assert settings.translation_worker_drain_timeout_seconds == 30.0


def test_translation_worker_settings_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Translation worker settings are loaded from environment variables."""
    monkeypatch.setenv("TRANSLATION_WORKER_ENABLED", "true")
    monkeypatch.setenv("TRANSLATION_WORKER_POLL_INTERVAL_SECONDS", "1.5")
    monkeypatch.setenv("TRANSLATION_WORKER_LEASE_DURATION_SECONDS", "30")
    monkeypatch.setenv("TRANSLATION_WORKER_HEARTBEAT_INTERVAL_SECONDS", "5")
    monkeypatch.setenv("TRANSLATION_WORKER_MAX_ATTEMPTS", "5")
    monkeypatch.setenv("TRANSLATION_WORKER_DRAIN_TIMEOUT_SECONDS", "10")
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.translation_worker_enabled is True
    assert settings.translation_worker_poll_interval_seconds == 1.5
    assert settings.translation_worker_lease_duration_seconds == 30.0
    assert settings.translation_worker_heartbeat_interval_seconds == 5.0
    assert settings.translation_worker_max_attempts == 5
    assert settings.translation_worker_drain_timeout_seconds == 10.0


def test_translation_worker_heartbeat_must_be_smaller_than_lease(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An invalid heartbeat/lease combination fails settings validation."""
    from pydantic import ValidationError

    monkeypatch.setenv("TRANSLATION_WORKER_LEASE_DURATION_SECONDS", "60")
    monkeypatch.setenv("TRANSLATION_WORKER_HEARTBEAT_INTERVAL_SECONDS", "60")
    with pytest.raises(ValidationError, match="HEARTBEAT_INTERVAL"):
        Settings()
