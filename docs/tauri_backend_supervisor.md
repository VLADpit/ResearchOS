# ResearchOS Tauri Backend Supervisor (Task 07.5-E1)

Управление frozen FastAPI backend из Tauri 2 shell. Реализовано на основе
`docs/desktop_productization_design.md` (§2–§3) и результатов E0/E0.1
(`docs/backend_packaging_spike.md`, `docs/backend_packaging_verification.md`).

> Ограничения задачи соблюдены: PostgreSQL не упаковывался (используется
> отдельная тестовая конфигурация), существующие API-контракты не менялись
> (все новые backend-настройки default-off), пользовательские данные не
> затрагивались, commit/push не выполнялись.

## 1. Архитектура

```text
ResearchOS.exe (Tauri 2 shell)
 ├── single-instance lock (tauri-plugin-single-instance)
 ├── supervisor::BackendSupervisor (frontend/src-tauri/src/supervisor.rs)
 │     ├── выбор свободного loopback-порта из фиксированного диапазона
 │     ├── генерация per-run токена (OsRng, 32 байта → 64 hex)
 │     ├── spawn researchos-backend.exe с изолированным env
 │     ├── readiness-полл GET /health/ready (30 s, интервал 500 мс)
 │     ├── crash monitor: один автоперезапуск, затем стабильный failure
 │     ├── graceful shutdown через ROS_SHUTDOWN_FILE (20 s, затем kill)
 │     └── orphan guard: добор зависшего backend по backend.lock.json
 └── React UI
       └── invoke('get_runtime_config') → { baseUrl, token }
           invoke('get_backend_state')  → состояние для boot-диагностики
```

Backend запускается PyInstaller one-folder sidecar
(`frontend/src-tauri/sidecar/researchos-backend/researchos-backend.exe`,
сборка — `scripts/build_backend_sidecar.ps1`, каталог в `.gitignore`).

## 2. Изменения backend (минимальные, default-off)

Файлы: `src/researchos/core/config.py`, `src/researchos/core/auth.py` (новый),
`src/researchos/main.py`.

| Настройка | Env | Default | Назначение |
|---|---|---|---|
| `ros_host` | `ROS_HOST` | `0.0.0.0` | host uvicorn; supervisor внедряет `127.0.0.1` |
| `ros_port` | `ROS_PORT` | `8000` | порт uvicorn; supervisor внедряет свой |
| `api_token` | `ROS_API_TOKEN` | `None` | `SecretStr`; при заданном требует `X-ROS-Token` на всех `/api/*`; `/health*` открыт для readiness-полла |
| `cors_origin` | `CORS_ORIGIN` | `None` | единственный разрешённый extra origin (например `http://tauri.localhost`) |
| `shutdown_file` | `ROS_SHUTDOWN_FILE` | `None` | watcher в lifespan: при появлении файла просит uvicorn-сервер graceful exit |

Поведение dev-запуска не изменилось: без этих переменных backend слушает
`0.0.0.0:8000` без токена и без CORS (историческое поведение). Токен хранится
в `SecretStr` (не попадает в `repr`/логи), сравнение — constant-time
(`hmac.compare_digest`).

`main()` в non-debug режиме строит `uvicorn.Server` программно и прикладывает
его к `app.state.uvicorn_server`, чтобы watcher мог вызвать `should_exit` без
нового API-эндпоинта. Debug-режим сохраняет `reload=True`.

**CORS не считается защитой API**: локальный не-браузерный процесс CORS
игнорирует; фактическая защита — токен-гейт + loopback-only биндинг.

## 3. Безопасность локального API

- Backend слушает только `127.0.0.1` (инжектируется `ROS_HOST=127.0.0.1`).
- Порт выбирается из фиксированного диапазона **8765–8774** (не случайный
  ephemeral): CSP `tauri.conf.json` расширяется только перечислением этих
  десяти источников в `connect-src` — без wildcard, CSP не отключается.
  При занятости всех портов — понятная ошибка `select_port`.
- Per-run токен генерируется криптографически стойко (`rand::rngs::OsRng`,
  `try_fill_bytes`), существует только в памяти супервайзера и env ребёнка;
  в логах (`supervisor.log`, `backend.jsonl`) никогда не пишется (проверено
  smoke-тестом и Rust-тестом на редaction в `Debug`).
- Readiness-полл намеренно не несёт токен: `/health*` не раскрывают данных.
## 4. Жизненный цикл

**Старт** (`BackendSupervisor::start`, фоновый поток):
1. `%APPDATA%\ResearchOS` (данные), `%LOCALAPPDATA%\ResearchOS\logs` (логи).
2. Orphan guard: `backend.lock.json` → `taskkill /F` зависшего backend
   (worker-lease механика делает это безопасным: claim истечёт и будет
   восстановлен).
3. Конфигурация: `ROS_SUPERVISOR_CONFIG` или
   `%APPDATA%\ResearchOS\runtime-config.json`
   (`databaseUrl`, `storageRoot`, `workersEnabled`, translation provider);
   fallback — наследуемый `DATABASE_URL`. Ни того, ни другого → понятная
   ошибка с указанием, что создать.
4. Порт, токен, sidecar, изолированный env (`env_clear` + фильтровка
   `PYTHONPATH/PYTHONHOME/PYTHONSTARTUP`; внедряются `ROS_*`, `DATABASE_URL`,
   `STORAGE_ROOT`, флаги воркеров).
5. Spawn (cwd = каталог sidecar — пути не зависят от CWD запуска), лог
   ребёнка → `backend.jsonl`, readiness-полл `/health/ready` (30 s).
6. Успех → `Ready` + crash monitor; провал → один автоперезапуск, затем
   `Failed` с текстом ошибки и путями к логам.

**Закрытие окна**: запись shutdown-файла → backend выполняет штатный
lifespan shutdown (воркеры drain, engine dispose) → супервайзер ждёт до 20 s
→ при необходимости kill → очистка lock/shutdown файлов.

**Пути при запуске не из каталога проекта**: sidecar ищется как
`ROS_BACKEND_DIR` → `%TAURI_RESOURCE_DIR%/researchos-backend/` →
`<каталог exe>/researchos-backend/`; данные — только `%APPDATA%`.

## 5. Frontend-интеграция (минимальная)

`frontend/src/api/client.ts`: в packaged-режиме origin и токен берутся из
`invoke('get_runtime_config')` (кэш промиса, ретрай при отказе), заголовок
`X-ROS-Token` добавляется к запросам; при недоступности IPC — деградация к
историческому поведению. Browser/dev-режимы не тронуты. Полноценный boot-экран
и reconnect-баннер — отдельный этап E3.

## 6. Проверки (фактически выполнено)

| Проверка | Способ | Результат |
|---|---|---|
| Backend-тесты (settings, токен-гейт, CORS) | `uv run pytest tests/test_desktop_runtime.py` | 11 passed |
| Полный backend-набор | `uv run pytest` | 956 passed, 476 skipped (PG-интеграционные без `TEST_DATABASE_URL`) |
| Линт/типы backend | `uv run ruff check`, `ruff format --check`, `uv run mypy src` | без ошибок |
| Rust-сборка | `cargo check` | без ошибок |
| Rust-тесты (токен, редaction, порт, probe) | `cargo test --lib` | 4 passed |
| Frontend | `npm run typecheck`, `npm test` | typecheck OK; 62 passed (включая новый packaged-тест с токеном) |
| Сборка sidecar | `scripts/build_backend_sidecar.ps1` | exe + `_internal` собраны |
| Запуск frozen backend | smoke (`scripts/smoke_backend_sidecar.ps1`) | `/health` → 200; биндинг только `127.0.0.1:8790` |
| Защита API от посторонних | smoke | без токена → 401; неверный → 401; верный → проходит гейт (500 из-за намеренно фиктивной БД — контракт не изменён) |
| Graceful shutdown | Python-харнесс против frozen exe | exit code 0, «Shutting down → Application shutdown complete» |
| Нет утечки токенов в логах | smoke + Rust-тест | токен отсутствует в выводе backend и в `Debug`-выводе |
| Недоступность порта / readiness timeout | `select_port` (ошибка с перечислением диапазона), `wait_until_ready`/`READINESS_TIMEOUT` (bounded) | код покрыт; live-сценарии занятого порта и зависшей БД — ручной прогон |

## 7. Ограничения и Known issues

- GUI-level сценарии (закрытие окна приложения, повторный запуск shell,
  crash под управлением Tauri) не автоматизированы в этой среде; механизм
  проверен на уровне frozen-процесса и Rust-юнит-тестов. Рекомендуется
  ручной прогон `npm run dev:desktop` с `ROS_BACKEND_DIR`.
- PostgreSQL не упакован: для packaged-сценария требуется
  `runtime-config.json` с `databaseUrl` (отдельная тестовая БД) — это
  осознанное ограничение этапа (E2/E5 закрывают embedded PG).
- При отладочном прогоне dev-конфигурации (repo `.env`, `WORKER_ENABLED=true`)
  воркер выполнил штатную lease-рекавери уже истёкшей claim-попытки в dev-БД
  (document id 3 → `failed/processing_interrupted`). Это существующее
  поведение механики lease, данные пользователей не затрагивались.
- `taskkill /F` в orphan guard — force-завершение; безопасно благодаря
  lease/fencing воркеров, но окно между kill и новым стартом существует
  (acceptable per design §3.2).
- CSP перечисляет 10 портов явно; расширение диапазона требует синхронной
  правки `supervisor.rs` (`CANDIDATE_PORTS`) и `tauri.conf.json`.

## 8. Изменённые файлы

- `src/researchos/core/config.py` — новые default-off настройки.
- `src/researchos/core/auth.py` — токен-middleware (новый).
- `src/researchos/main.py` — host/port из Settings, CORS, middleware,
  shutdown-watcher, программный `uvicorn.Server`.
- `tests/test_desktop_runtime.py` — тесты (новый).
- `frontend/src-tauri/Cargo.toml`, `Cargo.lock` — single-instance, rand,
  serde, serde_json.
- `frontend/src-tauri/src/supervisor.rs` — супервайзер (новый).
- `frontend/src-tauri/src/lib.rs` — lifecycle shell + команды.
- `frontend/src-tauri/tauri.conf.json` — CSP `connect-src` (диапазон портов).
- `frontend/src/api/client.ts`, `client.test.ts` — runtime config + токен.
- `scripts/freeze_entry.py`, `scripts/build_backend_sidecar.ps1`,
  `scripts/smoke_backend_sidecar.ps1` — сборка и smoke-проверка sidecar.
- `.gitignore`, `README.md` — sidecar-каталог, документация desktop-режима.
- Единственный consumer токена — WebView через `get_runtime_config`.