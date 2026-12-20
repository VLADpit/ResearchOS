"""Unit tests for the local llama-server translation provider (Task T3).

No database, no real llama-server, no model: the server process is a fake
injected spawn callable, the health probe and the chat completions call go
through ``httpx.MockTransport``, and the port probe uses real loopback
sockets on ephemeral ports. Covers the process lifecycle (spawn args, reuse,
foreign listener refusal, startup crash, readiness timeout, crash-restart,
graceful stop), the provider identity/generation snapshot, transport errors
and the provider registry resolution.
"""

from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path
from typing import Any

import httpx
import pytest

import researchos.documents.translation.providers.local_llama as local_llama_module
from researchos.core.config import Settings, get_settings
from researchos.documents.translation.dto import TranslationSegmentDTO
from researchos.documents.translation.exceptions import (
    ProviderConfigurationError,
    ProviderTimeoutError,
    ProviderTransportError,
)
from researchos.documents.translation.providers import resolve_provider
from researchos.documents.translation.providers.base import TranslationSegmentRequest
from researchos.documents.translation.providers.local_llama import (
    LOCAL_MODEL_NAME,
    LOCAL_PROVIDER_NAME,
    LOCAL_PROVIDER_VERSION,
    LocalLlamaServerTranslationProvider,
    LocalModelServerManager,
    shutdown_local_translation_server,
)

SOURCE_ID = 42
PARAGRAPH_ID = "a" * 64

ALL_FLAGS: dict[str, bool] = {
    "numbers_preserved": True,
    "citations_preserved": True,
    "formulas_preserved": True,
    "unicode_preserved": True,
}
VALID_ANSWER: dict[str, Any] = {
    "translated_text": "РџРµСЂРµРІРµРґС‘РЅРЅС‹Р№ С‚РµРєСЃС‚.",
    "preservation": ALL_FLAGS,
    "warnings": [],
}


class FakeStream:
    """A child output stream that is already at EOF."""

    async def readline(self) -> bytes:
        return b""


class FakeProcess:
    """Stand-in for ``asyncio.subprocess.Process``."""

    def __init__(self) -> None:
        self.pid = 4242
        self.returncode: int | None = None
        self.terminated = False
        self.killed = False
        self.stdout: Any = FakeStream()
        self.stderr: Any = FakeStream()
        self._waiters: list[asyncio.Future[int]] = []

    async def wait(self) -> int:
        if self.returncode is not None:
            return self.returncode
        future = asyncio.get_running_loop().create_future()
        self._waiters.append(future)
        return await future

    def terminate(self) -> None:
        self.terminated = True
        self._finish(0)

    def kill(self) -> None:
        self.killed = True
        self._finish(-9)

    def _finish(self, code: int) -> None:
        if self.returncode is None:
            self.returncode = code
        for future in self._waiters:
            if not future.done():
                future.set_result(code)

    def crash(self, code: int = 1) -> None:
        """Externally mark the process as dead (crash simulation)."""
        self._finish(code)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _completion_response() -> httpx.Response:
    content = json.dumps(VALID_ANSWER, ensure_ascii=False)
    return httpx.Response(
        200,
        json={"choices": [{"message": {"role": "assistant", "content": content}}]},
    )


def _health_ok_handler(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"status": "ok"})


def _health_dead_handler(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("connection refused", request=request)


def _segment_request(**overrides: Any) -> TranslationSegmentRequest:
    data: dict[str, Any] = {
        "paragraph_id": PARAGRAPH_ID,
        "kind": "paragraph",
        "text": "The sample size was 12 [12].",
        "source_language": "en",
        "target_language": "ru",
        "context": None,
        "glossary": (),
    }
    data.update(overrides)
    return TranslationSegmentRequest(**data)


@pytest.fixture
def local_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    """Settings with local translation enabled on existing dummy paths."""
    server = tmp_path / "llama-server.exe"
    model = tmp_path / "Qwen3-1.7B-Q8_0.gguf"
    server.write_bytes(b"x")
    model.write_bytes(b"x")
    settings = Settings(
        local_translation_enabled=True,
        local_translation_server_path=server,
        local_translation_model_path=model,
        local_translation_port=_free_port(),
    )
    monkeypatch.setattr(local_llama_module, "get_settings", lambda: settings)
    return settings


# -- Manager lifecycle -------------------------------------------------------


def _make_manager(
    settings: Settings,
    spawn_calls: list[list[str]],
    processes: list[FakeProcess],
    *,
    health_handler: Any = _health_ok_handler,
    port: int | None = None,
) -> LocalModelServerManager:
    port = port if port is not None else settings.local_translation_port
    health_client = httpx.AsyncClient(
        base_url=f"http://{settings.local_translation_host}:{port}",
        transport=httpx.MockTransport(health_handler),
    )

    async def fake_spawn(*args: str) -> FakeProcess:
        spawn_calls.append(list(args))
        process = FakeProcess()
        processes.append(process)
        return process

    return LocalModelServerManager(
        server_path=settings.local_translation_server_path,  # type: ignore[arg-type]
        model_path=settings.local_translation_model_path,  # type: ignore[arg-type]
        host=settings.local_translation_host,
        port=port,
        context_size=settings.local_translation_context_size,
        readiness_timeout_seconds=settings.local_translation_readiness_timeout_seconds,
        health_client=health_client,
        spawn=fake_spawn,
    )


async def test_ensure_ready_spawns_with_pinned_loopback_args(local_settings: Settings) -> None:
    spawn_calls: list[list[str]] = []
    processes: list[FakeProcess] = []
    manager = _make_manager(local_settings, spawn_calls, processes)
    try:
        await manager.ensure_ready()
        assert manager.running
        assert manager.owns_server
        args = spawn_calls[0]
        assert args[0] == str(local_settings.local_translation_server_path)
        assert "--host" in args and args[args.index("--host") + 1] == "127.0.0.1"
        assert args[args.index("--reasoning") + 1] == "off"
        assert args[args.index("--temp") + 1] == "0"
        assert "--no-webui" in args
    finally:
        await manager.stop()


async def test_ensure_ready_reuses_loaded_model(local_settings: Settings) -> None:
    spawn_calls: list[list[str]] = []
    processes: list[FakeProcess] = []
    manager = _make_manager(local_settings, spawn_calls, processes)
    try:
        await manager.ensure_ready()
        await manager.ensure_ready()
        await manager.ensure_ready()
        assert len(spawn_calls) == 1
        assert manager.running
    finally:
        await manager.stop()


async def test_foreign_listener_on_port_refuses_spawn(local_settings: Settings) -> None:
    spawn_calls: list[list[str]] = []
    processes: list[FakeProcess] = []
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", local_settings.local_translation_port))
    blocker.listen(1)
    manager = _make_manager(local_settings, spawn_calls, processes)
    try:
        with pytest.raises(ProviderConfigurationError, match="occupied"):
            await manager.ensure_ready()
        assert spawn_calls == []
        assert not manager.running
    finally:
        blocker.close()
        await manager.stop()


async def test_startup_crash_is_typed_and_cleaned(local_settings: Settings) -> None:
    spawn_calls: list[list[str]] = []
    processes: list[FakeProcess] = []
    manager = _make_manager(
        local_settings, spawn_calls, processes, health_handler=_health_dead_handler
    )
    processes_hook: list[FakeProcess] = processes
    try:
        # The fake child must actually die for the startup-crash path: make
        # its wait() complete as soon as the readiness poll starts.
        async def kill_early(*args: str) -> FakeProcess:
            spawn_calls.append(list(args))
            process = FakeProcess()
            process.crash(1)
            processes_hook.append(process)
            return process

        manager._spawn = kill_early
        with pytest.raises(ProviderConfigurationError, match="exited during startup"):
            await manager.ensure_ready()
        assert len(spawn_calls) == 1
        assert not manager.running
        assert not manager.owns_server
        assert manager._process is None
    finally:
        await manager.stop()


async def test_readiness_timeout_terminates_child(local_settings: Settings) -> None:
    spawn_calls: list[list[str]] = []
    processes: list[FakeProcess] = []

    def never_ready(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    manager = _make_manager(local_settings, spawn_calls, processes, health_handler=never_ready)
    manager._readiness_timeout_seconds = 0.0
    try:
        with pytest.raises(ProviderTimeoutError, match="readiness timeout"):
            await manager.ensure_ready()
        assert len(spawn_calls) == 1
        assert processes[0].terminated
        assert manager._process is None
    finally:
        await manager.stop()


async def test_crash_after_ready_respawns_on_next_call(local_settings: Settings) -> None:
    spawn_calls: list[list[str]] = []
    processes: list[FakeProcess] = []
    manager = _make_manager(local_settings, spawn_calls, processes)
    try:
        await manager.ensure_ready()
        first = processes[0]
        first.crash(1)
        await asyncio.sleep(0)  # let the monitor task observe the exit
        assert not manager.running
        await manager.ensure_ready()
        assert len(spawn_calls) == 2
        assert manager.running
        assert processes[1] is not first
    finally:
        await manager.stop()


async def test_stop_terminates_owned_process_only(local_settings: Settings) -> None:
    spawn_calls: list[list[str]] = []
    processes: list[FakeProcess] = []
    manager = _make_manager(local_settings, spawn_calls, processes)
    await manager.stop()  # no-op when nothing was started
    assert not manager.running
    await manager.ensure_ready()
    await manager.stop()
    assert processes[0].terminated
    assert not manager.running


# -- Provider ----------------------------------------------------------------


class RecordingManager:
    """Manager stub that records ensure_ready calls."""

    def __init__(self, error: Exception | None = None) -> None:
        self.calls = 0
        self.error = error

    async def ensure_ready(self) -> None:
        self.calls += 1
        if self.error is not None:
            raise self.error


def _make_provider(manager: RecordingManager, handler: Any) -> LocalLlamaServerTranslationProvider:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return LocalLlamaServerTranslationProvider(manager=manager, client=client)


async def test_provider_identity_and_snapshot(local_settings: Settings) -> None:
    provider = _make_provider(RecordingManager(), _health_ok_handler)
    assert provider.provider_name == LOCAL_PROVIDER_NAME
    assert provider.provider_version == LOCAL_PROVIDER_VERSION
    assert provider.model_name == LOCAL_MODEL_NAME
    params = provider.generation_params()
    assert params["model"] == LOCAL_MODEL_NAME
    assert params["quantization"] == "Q8_0"
    assert params["checkpoint_sha256"].startswith("061b54da")
    assert params["reasoning"] == "off"
    assert params["prompt_template_version"] == "segment-translate-v1"
    # Runtime-only material never enters the persisted snapshot.
    serialized = json.dumps(params)
    assert str(local_settings.local_translation_model_path) not in serialized
    assert "api_key" not in serialized


async def test_translate_segment_ensures_server_then_parses() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return _completion_response()

    manager = RecordingManager()
    async with _make_provider(manager, handler) as provider:
        result = await provider.translate_segment(_segment_request())
    assert isinstance(result, TranslationSegmentDTO)
    assert result.paragraph_id == PARAGRAPH_ID
    assert manager.calls == 1
    # The chat call went to the loopback endpoint without any Authorization.
    assert captured[0].url.path == "/v1/chat/completions"
    assert captured[0].headers.get("Authorization") is None


async def test_translate_segment_propagates_manager_errors() -> None:
    manager = RecordingManager(error=ProviderConfigurationError("port occupied"))
    async with _make_provider(manager, _health_ok_handler) as provider:
        with pytest.raises(ProviderConfigurationError):
            await provider.translate_segment(_segment_request())


async def test_unreachable_server_maps_to_retryable_transport_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    async with _make_provider(RecordingManager(), handler) as provider:
        with pytest.raises(ProviderTransportError) as excinfo:
            await provider.translate_segment(_segment_request())
    assert excinfo.value.retryable is True


async def test_provider_aclose_does_not_stop_the_server(local_settings: Settings) -> None:
    spawn_calls: list[list[str]] = []
    processes: list[FakeProcess] = []
    manager = _make_manager(local_settings, spawn_calls, processes)
    provider = LocalLlamaServerTranslationProvider(
        manager=manager, client=httpx.AsyncClient(transport=httpx.MockTransport(_health_ok_handler))
    )
    await manager.ensure_ready()
    await provider.aclose()
    assert manager.running  # the loaded model survives provider teardown
    await manager.stop()


# -- Registry ----------------------------------------------------------------


async def test_resolve_provider_local_identity(local_settings: Settings) -> None:
    provider = resolve_provider(LOCAL_PROVIDER_NAME, LOCAL_PROVIDER_VERSION, LOCAL_MODEL_NAME, {})
    assert isinstance(provider, LocalLlamaServerTranslationProvider)


async def test_resolve_provider_rejects_wrong_version_and_model(local_settings: Settings) -> None:
    with pytest.raises(ProviderConfigurationError):
        resolve_provider(LOCAL_PROVIDER_NAME, "0.9.0", LOCAL_MODEL_NAME, {})
    with pytest.raises(ProviderConfigurationError):
        resolve_provider(LOCAL_PROVIDER_NAME, LOCAL_PROVIDER_VERSION, "other-model", {})


async def test_get_local_server_manager_requires_explicit_enable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(local_llama_module, "get_settings", lambda: Settings())
    monkeypatch.setattr(local_llama_module, "_manager", None)
    with pytest.raises(ProviderConfigurationError, match="disabled"):
        local_llama_module.get_local_server_manager()


async def test_shutdown_stops_manager_and_resets_singleton(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = RecordingManager()
    stopped: list[str] = []

    async def stop() -> None:
        stopped.append("stop")

    manager.stop = stop  # type: ignore[method-assign]
    monkeypatch.setattr(local_llama_module, "_manager", manager)
    await shutdown_local_translation_server()
    assert stopped == ["stop"]
    assert local_llama_module._manager is None


def test_settings_reject_non_loopback_host() -> None:
    with pytest.raises(ValueError, match="loopback"):
        Settings(local_translation_host="0.0.0.0")


def test_settings_require_paths_when_enabled(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="LOCAL_TRANSLATION_SERVER_PATH"):
        Settings(local_translation_enabled=True)
    server = tmp_path / "server.exe"
    server.write_bytes(b"x")
    with pytest.raises(ValueError, match="LOCAL_TRANSLATION_MODEL_PATH"):
        Settings(local_translation_enabled=True, local_translation_server_path=server)


def test_get_settings_default_has_local_disabled() -> None:
    get_settings.cache_clear()
    try:
        assert get_settings().local_translation_enabled is False
        assert get_settings().local_translation_host == "127.0.0.1"
    finally:
        get_settings.cache_clear()
