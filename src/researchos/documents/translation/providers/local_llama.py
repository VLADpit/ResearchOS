"""Local llama-server translation provider (Task T3).

Runs the hash-verified Qwen3-1.7B Q8_0 checkpoint behind a long-lived,
loopback-only ``llama-server`` process and speaks the existing
OpenAI-compatible contract through :class:`OpenAICompatibleTranslationProvider`
вЂ” every byte of request building, strict answer parsing and typed error
mapping is inherited, so ``TranslationRun``/``TranslatedSegment`` semantics,
validation, retry and resume stay untouched.

Process lifecycle (:class:`LocalModelServerManager`):

- the server is spawned lazily on the first segment call and stays alive
  across segments and runs вЂ” ``aclose()`` never stops it; only application
  shutdown does (:func:`shutdown_local_translation_server` in ``main.py``);
- nothing spawns automatically unless ``LOCAL_TRANSLATION_ENABLED=true`` вЂ”
  the model is never loaded without the operator's explicit opt-in;
- the server binds to loopback only and exposes exactly one probe endpoint
  (``/health``) plus the OpenAI-compatible chat route;
- a foreign listener on the configured port is never trusted nor reused:
  spawning is refused with a configuration error;
- the spawned process is monitored: a crash is detected, its bounded output
  tail is retained for diagnostics, and the next segment call spawns a fresh
  server;
- subprocesses are spawned without a shell, with piped stdout/stderr drained
  into bounded debug logs, and every start path has a timeout plus guaranteed
  termination/cleanup (no orphan processes on any failure path).

Pinned runtime facts (T2 benchmark, ``docs/translation_quality_validation.md``
В§0.2/В§2.3): checkpoint ``Qwen/Qwen3-1.7B-GGUF`` (official HF repo,
Apache-2.0), file ``Qwen3-1.7B-Q8_0.gguf`` (1,834,426,016 bytes, SHA256
below), llama.cpp b13467 (1.2.0-dev, commit ef5421c58). Non-thinking mode is
enforced with ``--reasoning off`` (verified against the b13467 ``--help``).
"""

from __future__ import annotations

import asyncio
import logging
import socket
import time
from collections import deque
from pathlib import Path
from typing import Any, Awaitable, Callable, ClassVar, Final

import httpx

from researchos.core.config import get_settings

from ..dto import TranslationSegmentDTO
from ..exceptions import (
    ProviderConfigurationError,
    ProviderTimeoutError,
)
from .base import TranslationSegmentRequest
from .openai_compatible import OpenAICompatibleTranslationProvider

logger = logging.getLogger(__name__)

#: Stable provider identity persisted in ``translation_runs``.
LOCAL_PROVIDER_NAME: Final = "local_llama"
#: Exact implementation version (resolved without fallback, В§7.1).
LOCAL_PROVIDER_VERSION: Final = "1.0.0"
#: Effective model name persisted per run (single frozen checkpoint).
LOCAL_MODEL_NAME: Final = "qwen3-1.7b-q8_0"

#: Pinned checkpoint provenance (never configurable at runtime).
CHECKPOINT_SOURCE: Final = "Qwen/Qwen3-1.7B-GGUF (official HF repo, Apache-2.0)"
CHECKPOINT_FILENAME: Final = "Qwen3-1.7B-Q8_0.gguf"
CHECKPOINT_SHA256: Final = "061b54daade076b5d3362dac252678d17da8c68f07560be70818cace6590cb1a"
CHECKPOINT_SIZE_BYTES: Final = 1_834_426_016
#: Pinned runtime; a different llama.cpp build must be re-validated (T3 В§1).
LLAMA_CPP_BUILD: Final = "b13467 (1.2.0-dev, commit ef5421c58, win-cpu-x64)"

#: Deterministic greedy sampling pinned by the T2 benchmark.
_SAMPLING_SEED: Final = 13
_SAMPLING_TOP_K: Final = 1

_HEALTH_PATH: Final = "/health"
_HEALTH_POLL_INTERVAL_SECONDS: Final = 2.0
_PORT_PROBE_TIMEOUT_SECONDS: Final = 1.0
#: Grace period for a graceful ``terminate()`` before ``kill()``.
_TERMINATE_GRACE_SECONDS: Final = 10.0
#: Bounded per-stream tail of server output kept for crash diagnostics.
_RECENT_LOG_LINES: Final = 200

_LOOPBACK_HOSTS: Final = frozenset({"127.0.0.1", "::1", "localhost"})

SpawnProcess = Callable[..., Awaitable[asyncio.subprocess.Process]]


async def _spawn_server_process(program: str, *args: str) -> asyncio.subprocess.Process:
    """Spawn ``llama-server`` without a shell, with piped output streams.

    The streams are drained by the manager into bounded debug logs; nothing
    here interprets server output.
    """
    return await asyncio.create_subprocess_exec(
        program,
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )


def _port_is_open(host: str, port: int) -> bool:
    """Cheap TCP connect probe used before every spawn."""
    try:
        with socket.create_connection((host, port), timeout=_PORT_PROBE_TIMEOUT_SECONDS):
            return True
    except OSError:
        return False


class LocalModelServerManager:
    """Owns exactly one long-lived loopback ``llama-server`` process.

    Lifecycle guarantees:

    - ``ensure_ready()`` spawns the server on first use and reuses the loaded
      model on every later call (across segments and runs); it never returns
      while the process is dead вЂ” a crashed server is cleaned up and a fresh
      one is spawned under the same lock;
    - a listener already occupying the configured port is treated as an
      unknown foreign process: it is never trusted, reused or replaced, and
      spawning is refused with :class:`ProviderConfigurationError`;
    - readiness is a bounded ``/health`` poll; a process that exits during
      startup (the typical out-of-memory signature) and a readiness timeout
      both fail loudly and terminate the child, so no orphan survives;
    - ``stop()`` terminates (then kills after a grace period) only the
      process this manager spawned, drains its monitor/drain tasks and is a
      no-op when nothing was started.
    """

    def __init__(
        self,
        *,
        server_path: Path,
        model_path: Path,
        host: str,
        port: int,
        context_size: int,
        readiness_timeout_seconds: float,
        health_client: httpx.AsyncClient | None = None,
        spawn: SpawnProcess | None = None,
    ) -> None:
        if host not in _LOOPBACK_HOSTS:
            raise ProviderConfigurationError(
                "the local model server must bind to a loopback address"
            )
        if not server_path.is_file():
            raise ProviderConfigurationError(
                "the configured llama-server executable does not exist "
                "(LOCAL_TRANSLATION_SERVER_PATH)"
            )
        if not model_path.is_file():
            raise ProviderConfigurationError(
                "the configured model weights file does not exist (LOCAL_TRANSLATION_MODEL_PATH)"
            )
        self._server_path = server_path
        self._model_path = model_path
        self._host = host
        self._port = port
        self._context_size = context_size
        self._readiness_timeout_seconds = readiness_timeout_seconds
        self._health_client = health_client or httpx.AsyncClient(
            base_url=f"http://{host}:{port}",
            timeout=httpx.Timeout(_HEALTH_POLL_INTERVAL_SECONDS * 2),
        )
        self._owns_health_client = health_client is None
        self._spawn: SpawnProcess = spawn or _spawn_server_process
        self._lock = asyncio.Lock()
        self._process: asyncio.subprocess.Process | None = None
        self._ready = False
        self._owns_server = False
        self._monitor_task: asyncio.Task[None] | None = None
        self._drain_tasks: list[asyncio.Task[None]] = []
        self._recent_stderr: deque[str] = deque(maxlen=_RECENT_LOG_LINES)

    @property
    def running(self) -> bool:
        """Whether this manager currently owns a live, ready server."""
        return self._ready and self._process is not None and self._process.returncode is None

    @property
    def owns_server(self) -> bool:
        """Whether the current server process was spawned by this manager."""
        return self._owns_server

    @property
    def recent_stderr_tail(self) -> tuple[str, ...]:
        """Bounded tail of server output kept for crash diagnostics."""
        return tuple(self._recent_stderr)

    # ------------------------------------------------------------------
    # Readiness / lifecycle
    # ------------------------------------------------------------------

    async def ensure_ready(self) -> None:
        """Return once the local server is healthy, spawning it if needed.

        Raises only ``TranslationProviderError`` subclasses: configuration
        errors for a refused spawn (foreign listener, missing executable) or
        a server that dies during startup, and a timeout error when the model
        does not load within the readiness budget.
        """
        async with self._lock:
            if self.running:
                return
            if self._process is not None:
                # A previous server died: surface the crash and clean it up
                # before spawning a fresh one under the same lock.
                await self._discard_dead_process()
            if await asyncio.to_thread(_port_is_open, self._host, self._port):
                # An unknown process owns the port. Never trust or reuse it
                # (T3): refuse to spawn a second server or hijack the port.
                raise ProviderConfigurationError(
                    "the local model server port is already occupied by another "
                    "process; refusing to share or replace it"
                )
            await self._spawn_and_wait_ready()

    def _server_args(self) -> list[str]:
        """Exact ``llama-server`` argv: loopback bind, pinned greedy sampling
        and non-thinking mode (``--reasoning off``, verified for b13467)."""
        return [
            str(self._server_path),
            "-m",
            str(self._model_path),
            "--host",
            self._host,
            "--port",
            str(self._port),
            "--reasoning",
            "off",
            "--temp",
            "0",
            "--top-k",
            str(_SAMPLING_TOP_K),
            "--seed",
            str(_SAMPLING_SEED),
            "-c",
            str(self._context_size),
            "-np",
            "1",
            "--no-webui",
        ]

    async def _spawn_and_wait_ready(self) -> None:
        try:
            process = await self._spawn(*self._server_args())
        except FileNotFoundError as exc:
            raise ProviderConfigurationError(
                "the configured llama-server executable cannot be started"
            ) from exc
        except OSError as exc:
            raise ProviderConfigurationError(
                "the local model server process could not be spawned"
            ) from exc
        logger.info(
            "starting local model server (port=%s, context=%s tokens)",
            self._port,
            self._context_size,
        )
        self._process = process
        self._start_output_drain(process)
        try:
            await self._wait_for_health(process)
        except BaseException:
            # Any failure (startup crash, readiness timeout, cancellation):
            # never leave the child behind вЂ” terminate it and reset state.
            await self._terminate_process(process)
            await self._cancel_aux_tasks()
            self._process = None
            raise
        self._owns_server = True
        self._ready = True
        self._monitor_task = asyncio.create_task(self._monitor_process(process))
        logger.info("local model server is ready (pid=%s)", process.pid)

    async def _wait_for_health(self, process: asyncio.subprocess.Process) -> None:
        """Bounded ``/health`` poll that also watches the child process.

        A process exit during startup is reported as a configuration error вЂ”
        the dominant cause on this 16 GB machine is insufficient free RAM for
        the ~6.3 GB peak footprint of the Q8_0 checkpoint.
        """
        wait_task = asyncio.create_task(process.wait())
        deadline = time.monotonic() + self._readiness_timeout_seconds
        try:
            while True:
                # Let the child watcher make progress before checking it: a
                # failing health probe can complete without ever suspending
                # the loop, which would otherwise spin ``wait_task`` forever.
                await asyncio.sleep(0)
                if wait_task.done():
                    code = process.returncode
                    raise ProviderConfigurationError(
                        "the local model server exited during startup "
                        f"(exit code {code}); check free RAM for the model load"
                    )
                ready = False
                try:
                    response = await asyncio.wait_for(
                        self._health_client.get(_HEALTH_PATH),
                        timeout=_HEALTH_POLL_INTERVAL_SECONDS,
                    )
                    ready = response.status_code == 200
                except (httpx.HTTPError, TimeoutError):
                    pass
                if ready:
                    return
                if wait_task.done():
                    code = process.returncode
                    raise ProviderConfigurationError(
                        "the local model server exited during startup "
                        f"(exit code {code}); check free RAM for the model load"
                    )
                if time.monotonic() > deadline:
                    raise ProviderTimeoutError(
                        "the local model server did not become ready within the "
                        "configured readiness timeout"
                    )
                # Pace the poll: a probe that fails without I/O must not
                # busy-spin the event loop until the deadline.
                await asyncio.sleep(_HEALTH_POLL_INTERVAL_SECONDS)
        finally:
            if not wait_task.done():
                wait_task.cancel()
                await asyncio.gather(wait_task, return_exceptions=True)

    async def _monitor_process(self, process: asyncio.subprocess.Process) -> None:
        """Detect a crash of the already-ready server and mark it dead."""
        await process.wait()
        if self._process is process:
            self._ready = False
            logger.warning(
                "local model server process exited unexpectedly (exit code %s)",
                process.returncode,
            )
            for line in self.recent_stderr_tail[-20:]:
                logger.debug("llama-server output tail: %s", line)

    async def _discard_dead_process(self) -> None:
        """Reap and clean up a server process this manager no longer uses."""
        process = self._process
        self._process = None
        self._ready = False
        self._owns_server = False
        if process is None:
            return
        if process.returncode is None:
            logger.warning("terminating leftover local model server process (pid=%s)", process.pid)
            await self._terminate_process(process)
        else:
            logger.warning(
                "local model server crashed before reuse (exit code %s); "
                "a fresh server will be spawned on demand",
                process.returncode,
            )
        await self._cancel_aux_tasks()

    async def stop(self) -> None:
        """Stop the server this manager spawned; a no-op otherwise.

        Terminates gracefully, kills after the grace period, cancels the
        monitor/drain tasks and closes the owned health client. Called only
        from application shutdown вЂ” never between segments.
        """
        async with self._lock:
            process = self._process
            self._process = None
            self._ready = False
            owned = self._owns_server
            self._owns_server = False
            if process is not None:
                if owned:
                    logger.info("stopping local model server (pid=%s)", process.pid)
                await self._terminate_process(process)
            await self._cancel_aux_tasks()
            self._recent_stderr.clear()
            if self._owns_health_client:
                await self._health_client.aclose()

    # ------------------------------------------------------------------
    # Process plumbing
    # ------------------------------------------------------------------

    def _start_output_drain(self, process: asyncio.subprocess.Process) -> None:
        """Attach bounded stdout/stderr drainers to the child streams."""
        for stream, label in ((process.stdout, "stdout"), (process.stderr, "stderr")):
            if stream is None:
                continue
            self._drain_tasks.append(asyncio.create_task(self._drain_stream(stream, label)))

    async def _drain_stream(self, stream: Any, label: str) -> None:
        """Read child output lines into a bounded ring buffer at DEBUG level.

        Server output never contains API secrets (loopback, no auth); it is
        kept out of normal log volume and retained only as a crash tail.
        """
        try:
            while True:
                line = await stream.readline()
                if not line:
                    return
                text = line.decode("utf-8", errors="replace").rstrip()
                self._recent_stderr.append(text)
                logger.debug("llama-server %s: %s", label, text)
        except (OSError, ValueError):
            # The stream was closed with the process; draining is over.
            return

    async def _terminate_process(self, process: asyncio.subprocess.Process) -> None:
        """Terminate then kill, always reaping the child (no orphans)."""
        if process.returncode is not None:
            return
        try:
            process.terminate()
        except ProcessLookupError:
            return
        try:
            await asyncio.wait_for(process.wait(), timeout=_TERMINATE_GRACE_SECONDS)
            return
        except TimeoutError:
            pass
        try:
            process.kill()
        except ProcessLookupError:
            return
        await process.wait()

    async def _cancel_aux_tasks(self) -> None:
        tasks = [task for task in (self._monitor_task, *self._drain_tasks) if task is not None]
        self._monitor_task = None
        self._drain_tasks = []
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


# ---------------------------------------------------------------------------
# Process-wide singleton (one server per application process)
# ---------------------------------------------------------------------------

_manager: LocalModelServerManager | None = None


def get_local_server_manager() -> LocalModelServerManager:
    """Return the application-scoped server manager, building it on demand.

    Construction reads the settings and fails with a configuration error when
    local translation is disabled or the configured paths are unusable вЂ” the
    model is never loaded implicitly.
    """
    global _manager
    if _manager is None:
        settings = get_settings()
        if not settings.local_translation_enabled:
            raise ProviderConfigurationError(
                "local translation provider is disabled (LOCAL_TRANSLATION_ENABLED)"
            )
        server_path = settings.local_translation_server_path
        model_path = settings.local_translation_model_path
        if server_path is None or model_path is None:
            raise ProviderConfigurationError(
                "local translation paths are not configured "
                "(LOCAL_TRANSLATION_SERVER_PATH / LOCAL_TRANSLATION_MODEL_PATH)"
            )
        _manager = LocalModelServerManager(
            server_path=server_path,
            model_path=model_path,
            host=settings.local_translation_host,
            port=settings.local_translation_port,
            context_size=settings.local_translation_context_size,
            readiness_timeout_seconds=settings.local_translation_readiness_timeout_seconds,
        )
    return _manager


async def shutdown_local_translation_server() -> None:
    """Stop the application-scoped server at shutdown, if this app spawned it.

    Idempotent and safe to call unconditionally from the lifespan teardown;
    a manager that never spawned anything is simply discarded.
    """
    global _manager
    manager, _manager = _manager, None
    if manager is not None:
        await manager.stop()


class LocalLlamaServerTranslationProvider(OpenAICompatibleTranslationProvider):
    """``TranslationProvider`` over the local loopback ``llama-server``.

    Inherits the entire OpenAI-compatible contract (request building, strict
    JSON answer parsing, typed retryable errors) and overrides only the
    generation identity and the parameter snapshot. The server process is
    ensured ready before every segment call, but ``aclose()`` never stops it:
    the loaded model is reused across segments and runs, and only
    :func:`shutdown_local_translation_server` (application shutdown) tears
    the process down.

    The API key is pinned to an empty value so a cloud
    ``TRANSLATION_PROVIDER_API_KEY`` can never be forwarded to the loopback
    server.
    """

    #: The SSRF public-IP policy rejects loopback by design, but this
    #: provider's endpoint is the operator-configured loopback
    #: ``llama-server`` and is never user-supplied through any API (same
    #: rationale as the local test-connection probe in ``settings_service``).
    _ssrf_enforced: ClassVar[bool] = False

    def __init__(
        self,
        *,
        manager: LocalModelServerManager | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        settings = get_settings()
        resolved_manager = manager if manager is not None else get_local_server_manager()
        base_url = f"http://{settings.local_translation_host}:{settings.local_translation_port}/v1"
        super().__init__(
            base_url=base_url,
            api_key="",
            model=LOCAL_MODEL_NAME,
            timeout_seconds=settings.local_translation_request_timeout_seconds,
            temperature=0.0,
            client=client,
        )
        self._manager = resolved_manager

    @property
    def provider_name(self) -> str:
        return LOCAL_PROVIDER_NAME

    @property
    def provider_version(self) -> str:
        return LOCAL_PROVIDER_VERSION

    @property
    def model_name(self) -> str:
        return LOCAL_MODEL_NAME

    def generation_params(self) -> dict[str, Any]:
        """Persisted snapshot (В§8.2.1): the inherited model/sampling keys plus
        the pinned checkpoint provenance and server runtime. Runtime-only
        material (local paths, port) is never included."""
        params = dict(super().generation_params())
        params.update(
            {
                "quantization": "Q8_0",
                "checkpoint_source": CHECKPOINT_SOURCE,
                "checkpoint_sha256": CHECKPOINT_SHA256,
                "checkpoint_size_bytes": CHECKPOINT_SIZE_BYTES,
                "llama_cpp_build": LLAMA_CPP_BUILD,
                "reasoning": "off",
                "sampling_seed": _SAMPLING_SEED,
                "sampling_top_k": _SAMPLING_TOP_K,
            }
        )
        return params

    async def translate_segment(self, request: TranslationSegmentRequest) -> TranslationSegmentDTO:
        """Ensure the local server is ready, then translate via the inherited
        OpenAI-compatible path. A server that dies between readiness and the
        call surfaces as a retryable ``ProviderTransportError`` from the base
        class; the worker's retry/resume machinery handles it unchanged."""
        await self._manager.ensure_ready()
        return await super().translate_segment(request)
