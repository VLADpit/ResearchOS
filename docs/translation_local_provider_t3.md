# ResearchOS T3 — Qwen3 Local Translation Provider Integration

> **Status:** implemented 2026-12-19. Unit suite, static checks and the
> no-model live lifecycle check passed. The heavy live model tests are
> **deferred**: at implementation time only 4.3 GB of the 11.9 GB visible RAM
> was free (Q8_0 peak footprint is ~6.3 GB per T2), so the model was not
> loaded; the exact re-run procedure is in §7. No commit/push was performed.
>
> **T3.1 re-run attempt (2026-12-19, later):** blocked again before any heavy
> launch — 3.75 GB free RAM (< 8 GB gate) and PostgreSQL/Docker unavailable.
> All light prerequisites were re-verified and passed; see §9.

---

## 1. Changed components

| Component | Change |
|---|---|
| `src/researchos/documents/translation/providers/local_llama.py` | **new** — `LocalModelServerManager` (process lifecycle) + `LocalLlamaServerTranslationProvider` (identity/snapshot only; all HTTP/parsing/errors inherited from the cloud provider) + application-scoped singleton with `shutdown_local_translation_server()`. |
| `src/researchos/documents/translation/providers/__init__.py` | `resolve_provider()` registry now resolves the second identity `("local_llama", "1.0.0")` with an exact model-name check; cloud identity unchanged. |
| `src/researchos/core/config.py` | New `LOCAL_TRANSLATION_*` settings block + loopback/path validators. |
| `src/researchos/api/deps.py` | Enqueue provider factory picks local vs cloud by `LOCAL_TRANSLATION_ENABLED`; API contract untouched. |
| `src/researchos/main.py` | Lifespan shutdown stops the local server (only the one this process spawned) before DB disposal. |
| `tests/test_documents/test_translation_local_provider.py` | **new** — 19 unit tests (fake subprocess + `httpx.MockTransport`). |
| `.env.example`, `README.md` | Documented the new settings (placeholders only). |

Untouched by design: `TranslationService`, `TranslationWorker`,
`TranslationRepository`, `models.py`, migrations, `validation.py`,
`openai_compatible.py`, the cloud provider and all REST contracts.

## 2. Local model architecture

- **Provider.** `LocalLlamaServerTranslationProvider` extends
  `OpenAICompatibleTranslationProvider`: same system prompt
  (`segment-translate-v1`), same strict JSON parsing, same typed error
  categories. Only `provider_name`/`provider_version`/`model_name` and
  `generation_params()` differ. The API key is pinned to `""` so a cloud key
  can never be forwarded to the loopback server.
- **Server process.** `LocalModelServerManager` owns exactly one
  `llama-server` process, spawned lazily on the first segment call inside the
  translation worker and kept alive across segments and runs. `aclose()`
  never stops it; only application shutdown does.
- **No implicit loading.** Nothing spawns unless
  `LOCAL_TRANSLATION_ENABLED=true` (explicit consent) and both paths point at
  existing files (validated in settings and at manager construction).
- **Loopback only.** The server binds `127.0.0.1` (host is validated to a
  loopback value); the only endpoints used are `/health` (readiness probe)
  and `/v1/chat/completions`.
- **No duplicates.** Before every spawn a TCP probe checks the port: a live
  listener is treated as an unknown foreign process and spawning is refused
  with `ProviderConfigurationError` (never trusted, reused or replaced);
  within one process an `asyncio.Lock` serializes start/stop.
- **Subprocess safety.** `asyncio.create_subprocess_exec` (no shell), piped
  stdout/stderr drained into a bounded 200-line ring buffer at DEBUG level,
  monitor task detects crashes of a ready server, every failure path
  terminates/kills and reaps the child (grace 10 s), readiness is bounded.
- **Failure mapping.** Server dies during startup (typical OOM signature) →
  `ProviderConfigurationError`; readiness timeout → `ProviderTimeoutError`;
  server unreachable at request time → retryable `ProviderTransportError`
  from the inherited path — the existing worker retry/resume machinery
  handles all of it unchanged (persisted segments are never re-translated).

## 3. Pinned checkpoint and runtime (T2-verified)

- Weights: `Qwen/Qwen3-1.7B-GGUF` (official HF repo, Apache-2.0), file
  `Qwen3-1.7B-Q8_0.gguf`, 1,834,426,016 bytes,
  SHA256 `061b54daade076b5d3362dac252678d17da8c68f07560be70818cace6590cb1a`
  (re-hashed on disk during T3; matches the T2 record).
- Runtime: llama.cpp **b13467** (1.2.0-dev, commit `ef5421c58`, win-cpu-x64).
  A different build must be re-validated before reuse.
- Launch argv (fixed in code): `-m <gguf> --host 127.0.0.1 --port <port>
  --reasoning off --temp 0 --top-k 1 --seed 13 -c 4096 -np 1 --no-webui`.
  `--reasoning off` is the b13467 non-thinking switch (verified via
  `llama-server --help`, same convention T2 used with `llama-cli`).
- All of the above except port/context live in the persisted
  `provider_params` snapshot (`generation_params()`); runtime-only material
  (local paths, port) is never persisted.
## 4. Configuration

```dotenv
LOCAL_TRANSLATION_ENABLED=false              # explicit consent gate (default off)
LOCAL_TRANSLATION_SERVER_PATH=<llama-server.exe>
LOCAL_TRANSLATION_MODEL_PATH=<Qwen3-1.7B-Q8_0.gguf>
LOCAL_TRANSLATION_HOST=127.0.0.1             # loopback-only validator
LOCAL_TRANSLATION_PORT=8765
LOCAL_TRANSLATION_CONTEXT_SIZE=4096
LOCAL_TRANSLATION_REQUEST_TIMEOUT_SECONDS=900.0
LOCAL_TRANSLATION_READINESS_TIMEOUT_SECONDS=300.0
```

With `LOCAL_TRANSLATION_ENABLED=true`, enqueue uses the local provider and
the worker resolves `("local_llama","1.0.0","qwen3-1.7b-q8_0")` runs back to
it. The cloud provider stays the default; MADLAD is not wired anywhere.

## 5. Test results (actually executed)

| Check | Result |
|---|---|
| `uv run ruff check .` | passed |
| `uv run ruff format --check .` | passed (221 files) |
| `uv run mypy src` | passed (101 files) |
| `pytest tests/test_documents/test_translation_local_provider.py` | **19 passed** in 10.7 s |
| Full `pytest` | **994 passed, 488 skipped** (skips = DB-dependent integration tests; Docker Desktop was not running) — no regressions |
| Light live check (real `llama-server.exe`, invalid weights — no model load) | startup crash → typed `ProviderConfigurationError`, **no orphan process**, clean `stop()` |

Unit coverage: spawn argv pinning, model reuse across calls, foreign-listener
refusal, startup crash typing + cleanup, readiness timeout + termination,
crash-after-ready respawn, graceful stop, provider identity/snapshot (no
paths/keys leaked), `/v1/chat/completions` call without Authorization,
retryable transport error, `aclose()` does not stop the server, registry
resolution (exact version + model), settings validators, singleton shutdown.

**Deferred (blocked by RAM, not by code):** the heavy live matrix — real
short/long translation, formula/number/citation preservation, mid-run process
kill + resume, end-to-end worker run with the local provider, leak check
after full runs. Reason: 4.3 GB free RAM at test time vs ~6.3 GB peak
footprint; per the task constraint the run was not forced through paging/OOM
and no user applications were closed.

## 6. Comparison with the isolated T2 benchmark

Expected parity anchors (to be confirmed by the deferred live run):

- T2 gate fragments (Q8_0, `llama-cli -st`): integrity 3/3, 33.6–57.5 s per
  fragment, 2.6–4.3 gen tok/s, peak RSS 6,265–6,334 MB
  (`docs/translation_quality_validation.md` §2.3,
  `results/qwen3_gguf_q8_0.json`).
- Differences to expect in production: the server route adds the JSON
  envelope of the shared system prompt (identical `segment-translate-v1`
  template) and `-np 1`/`--no-webui`; `--temp 0 --top-k 1 --seed 13` match
  T2 greedy settings. Per-segment latency budget in config is 900 s (T2
  worst stress outlier was 245 s on a slower runtime).

## 7. Re-run procedure for the heavy live tests (Windows PowerShell)

Prerequisite: free ≥ 8 GB RAM (check `Get-CimInstance Win32_OperatingSystem`
`FreePhysicalMemory`; do not close applications automatically).

```powershell
# .env (or session env):
# LOCAL_TRANSLATION_ENABLED=true
# LOCAL_TRANSLATION_SERVER_PATH=C:\Users\vladp\.researchos-spike\t1d\llama\llama-server.exe
# LOCAL_TRANSLATION_MODEL_PATH=C:\Users\vladp\.researchos-spike\t2\models\Qwen3-1.7B-Q8_0.gguf

# 1. Unit + static gates (must stay green):
uv run ruff check . ; uv run ruff format --check . ; uv run mypy src
uv run pytest tests/test_documents/test_translation_local_provider.py -q

# 2. Heavy matrix (after RAM is free): start the app with the worker enabled,
#    enqueue a translation of a structured artifact, then verify:
#    - first segment pays the model load; later segments reuse it
#      (single llama-server.exe in tasklist throughout);
#    - short and long fragments translate; formulas/numbers/citations survive
#      (production validation.py gate + spot check vs T2 fragments);
#    - kill llama-server.exe mid-run: the segment fails retryably, the run
#      resumes from the first missing segment after respawn;
#    - stop the app: llama-server.exe is gone (no orphan);
#    - cloud provider path still works with LOCAL_TRANSLATION_ENABLED=false.
```

## 8. Limitations

- Heavy live model validation is pending (RAM-gated, §5/§7); the integration
  is code-complete and unit-verified, but real Qwen3 output through the new
  provider has not yet been observed end-to-end.
- Integration tests (PostgreSQL) were skipped in this environment (Docker
  Desktop not running); no DB schema changed, so no migration risk.
- The port-occupancy guard refuses to start when *any* process listens on the
  configured port — deliberate (never trust unknown processes), but it means
  a stale server from a crashed session must be killed manually before
  restarting.
- `LOCAL_TRANSLATION_ENABLED=true` selects the local provider for *all*
  enqueues; running cloud and local providers simultaneously requires two
  app instances with different settings (dedupe index keeps runs separate).
- llama.cpp version is pinned by constant, not enforced at runtime: running
  with a newer `llama-server.exe` is possible but must be re-validated
  (T2 conclusions are build-specific).

## 9. T3.1 live-validation attempt — prerequisite re-check (2026-12-19)

A full live E2E run (llama-server readiness, real scientific translation,
formula/number preservation, mid-run kill + resume, graceful shutdown,
cloud-provider regression) was attempted and **stopped before the heavy
launch** because the prerequisites of §7 were not met. No user applications
were closed. No code, DB schema, API contract, `.env` or dependencies were
changed. No commit/push was performed.

### 9.1 Prerequisite results (actually executed)

| Prerequisite | Method | Result |
|---|---|---|
| Free RAM ≥ 8 GB | `Win32_OperatingSystem.FreePhysicalMemory` | **FAILED — 3.75 GB free of 11.9 GB** (gate per §7; Q8_0 peak is ~6.3 GB per T2, so loading would page/OOM) |
| GGUF file present | `Test-Path` `C:\Users\vladp\.researchos-spike\t2\models\Qwen3-1.7B-Q8_0.gguf` | passed |
| GGUF size | file length | passed — 1,834,426,016 bytes (matches the pinned constant) |
| GGUF SHA256 | `Get-FileHash -Algorithm SHA256` | passed — `061B54DA…CB1A`, identical to the pinned/T2 record |
| llama-server present | `Test-Path` `C:\Users\vladp\.researchos-spike\t1d\llama\llama-server.exe` | passed |
| Runtime version | `llama-server.exe --version` | passed — 1.2.0-dev, build 13467, commit `ef5421c58`, win x86_64 (the pinned T2 build) |
| PostgreSQL reachable | TCP probe `127.0.0.1:5432` | **FAILED — no listener** |
| Docker daemon (hosts the test DB) | `docker ps` | **FAILED — Docker Desktop daemon not running** (`researchos_test` unreachable, so the skipped integration suite cannot run either) |
| `LOCAL_TRANSLATION_*` configured | `Select-String` over `.env` | **not set** — local translation is disabled in the current `.env`; the block must be added per §4 before the heavy run (deliberately not done here: no consent-gate flip without a runnable environment) |
| Unit suite still green | `uv run pytest tests/test_documents/test_translation_local_provider.py -q` | **19 passed in 10.6 s** |

### 9.2 What was NOT run, and why

- Live items 1–8 (server readiness, real EN→RU translation, integrity gate
  on formulas/numbers/citations, multi-segment run, server reuse,
  artificial crash + retry/resume, graceful shutdown / orphan check): blocked
  by the RAM gate (3.75 GB < 8 GB). Per the task constraint the run was not
  forced through paging/OOM.
- PostgreSQL integration tests: blocked — no PostgreSQL listener on :5432 and
  the Docker daemon is down; starting Docker Desktop + WSL2 was not done
  (it would consume additional RAM and was outside the task's constraints).
- Item 9 (cloud provider regression): not exercised — no live translation run
  was possible; the cloud path is untouched by the current working tree
  changes (only additive local-provider code) and its unit tests are part of
  the passing suite.

No T2 comparison (integrity/latency/RSS/completeness) could be produced — no
model output was observed. No quality conclusions are drawn.

### 9.3 What must change before the next attempt

1. Free ≥ 8 GB RAM (close/restart memory-heavy apps manually — the agent must
   not close them automatically), then verify
   `FreePhysicalMemory ≥ 8 GB` immediately before launch.
2. Start Docker Desktop (WSL2) and confirm `researchos_test` is reachable so
   the integration suite un-skips (`TEST_DATABASE_URL` is already present in
   `.env`; it must not point at the development database — the fixtures
   enforce this).
3. Add the `LOCAL_TRANSLATION_*` block from §4 to `.env` with
   `LOCAL_TRANSLATION_ENABLED=true` and the two verified paths from §7
   (explicit operator consent), then follow §7.