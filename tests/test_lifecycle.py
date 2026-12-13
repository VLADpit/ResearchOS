"""Lifecycle tests for the application startup/shutdown sequence.

Verifies that database disposal is guaranteed even when provider cleanup
fails, and that the original shutdown error is not masked.
"""

import sys
from typing import Any

import pytest

import researchos.main  # noqa: F401  (ensures the module is imported)
from researchos.main import create_app

# ``researchos.main`` resolves to the console-script function exported by
# the package __init__; the module object must be fetched from sys.modules.
main_module = sys.modules["researchos.main"]


class FakeProvider:
    """Provider double that records aclose calls and can fail."""

    def __init__(self, aclose_error: Exception | None = None) -> None:
        self._aclose_error = aclose_error
        self.aclose_calls = 0

    async def aclose(self) -> None:
        self.aclose_calls += 1
        if self._aclose_error is not None:
            raise self._aclose_error


def _run_lifespan(
    monkeypatch: pytest.MonkeyPatch,
    provider: FakeProvider,
) -> tuple[Any, list[int]]:
    """Build the app with patched provider and DB hooks; return dispose calls."""
    dispose_calls: list[int] = []

    async def fake_init_db() -> None:
        return None

    async def fake_dispose_db() -> None:
        dispose_calls.append(1)

    monkeypatch.setattr(main_module, "OpenAlexProvider", lambda: provider)
    monkeypatch.setattr(main_module, "init_db", fake_init_db)
    monkeypatch.setattr(main_module, "dispose_db", fake_dispose_db)
    return create_app(), dispose_calls


class TestShutdownLifecycle:
    async def test_provider_aclose_called_on_shutdown(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        provider = FakeProvider()
        app, dispose_calls = _run_lifespan(monkeypatch, provider)

        async with app.router.lifespan_context(app):
            assert app.state.provider is provider

        assert provider.aclose_calls == 1
        assert len(dispose_calls) == 1

    async def test_dispose_db_runs_even_when_aclose_raises(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        original = RuntimeError("aclose failed")
        provider = FakeProvider(aclose_error=original)
        app, dispose_calls = _run_lifespan(monkeypatch, provider)

        with pytest.raises(RuntimeError) as exc_info:
            async with app.router.lifespan_context(app):
                pass

        # The original shutdown error propagates and is not masked.
        assert exc_info.value is original
        assert provider.aclose_calls == 1
        # Database disposal still ran despite the failing provider cleanup.
        assert len(dispose_calls) == 1
