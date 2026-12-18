# ResearchOS Desktop Supervisor E2E (Task 07.5-E2.1)

Реальная проверка Tauri 2 shell + frozen backend (`researchos-backend.exe`)
на Windows по девяти сценариям жизненного цикла супервайзера
(реализация E1 — `docs/tauri_backend_supervisor.md`). Архитектура и
API-контракты не изменялись; исправлены только обнаруженные дефекты.

## 1. Стенд

- ОС: Windows, PowerShell; backend — PyInstaller one-folder sidecar
  (`frontend/src-tauri/sidecar/researchos-backend/`, сборка E0.1).
- Приложение: packaged-сборка `npm run build:desktop` (`tauri build`,
  release, `custom-protocol`), exe `frontend/src-tauri/target/release/
  researchos-desktop.exe` + NSIS-инсталлятор.
- Изоляция данных: отдельная тестовая БД `researchos_e2e` (тот же Docker
  PostgreSQL, схема промигрирована `alembic upgrade head`),
  `storageRoot` и конфиг супервайзера — scratch-каталог `%TEMP%\ros_e2e`
  через `ROS_SUPERVISOR_CONFIG` (`databaseUrl`, `storageRoot`,
  `workersEnabled: true`). Пользовательская БД и данные не затрагивались;
  тестовая БД удалена после прогона (`DROP DATABASE`).
- Логи: `%LOCALAPPDATA%\ResearchOS\logs\{supervisor.log, backend.jsonl}`,
  данные — `%APPDATA%\ResearchOS` (чистое состояние перед прогоном).
- Наблюдение за UI: журнал доступа backend (uvicorn access log) — в
  packaged-режиме UI получает origin+токен через `get_runtime_config` и
  сам делает запросы; preflight/GET/401 в `backend.jsonl` фиксируют
  фактическое поведение WebView.

## 2. Результаты сценариев

| # | Сценарий | Статус | Доказательство |
|---|---|---|---|
| 1 | Запуск Tauri + автостарт backend | PASS | `supervisor prepared: port 8765, sidecar …, workers true` → `backend ready` через ~2 с; backend слушает только `127.0.0.1:8765`; `backend.lock.json` записан |
| 2 | Readiness → рабочий интерфейс | PASS | Окно «ResearchOS» (1280×800); UI после readiness выполнил `GET /api/v1/papers?page=1&per_page=20` → 200 (Библиотека загрузилась на тестовой БД) |
| 3 | Успешный API-запрос с токеном | PASS (после фикса D2) | `backend.jsonl`: `OPTIONS /api/v1/papers…` → 200 (preflight), `GET /api/v1/papers…` → **200** с per-run токеном из `get_runtime_config`; дополнительно smoke frozen backend с известным токеном: гейт пройден (не 401) |
| 4 | Отказ без токена и с неверным токеном | PASS | `no-token: 401`, `wrong-token: 401` (и к supervised-экз., и в smoke); `/health/ready` открыт (200) — by design для readiness-полла |
| 5 | Закрытие приложения → завершение backend | PASS (после фикса D1) | WM_CLOSE → `backend exited gracefully` в `supervisor.log`; backend-процесс завершён штатным lifespan; `backend.lock.json` и `backend.shutdown` удалены |
| 6 | Повторный запуск | PASS | 4 успешных подряд перезапуска; после abnormal-завершения shell orphan guard добил зависший backend (`orphan guard: backend pid … cleanup: Ok(0)`) и поднял новый |
| 7 | Принудительное завершение backend → recovery | PASS | `taskkill /F` backend → `backend process exited unexpectedly` → `restarting backend after failure` → новый pid, `health/ready` 200 через ~3 с; lock-файл обновлён на новый pid |
| 8 | Занятый порт | PASS | 10 слушателей на 8765–8774 → `supervisor prepare failed: no free loopback port in the configured range (8765-8774)`; backend не спавнился; окно открывается (UI деградирует с ошибкой API); после освобождения портов запуск нормальный |
| 9 | Нет orphan-процессов | PASS | После каждого graceful-закрытия: `Get-Process researchos-desktop,researchos-backend` → пусто; порт освобождён; orphan guard срабатывает при abnormal-завершении |

Проверка логов на отсутствие токена: `Select-String '[0-9a-f]{64}'` по
`supervisor.log` и `backend.jsonl` за все прогоны — совпадений нет; токен
отсутствует также в captured-выводе frozen backend (smoke) и в `Debug`-выводе
`RuntimeConfig` (Rust-тест E1).

## 3. Обнаруженные дефекты и исправления

### D1 (критичный). Orphan backend при закрытии окна — `lib.rs`
`App::run` в Tauri 2 **не возвращает управление**: при завершении event
loop процесс напрямую вызывает `std::process::exit` (подтверждено в
документации/исходниках tauri 2.13.1). Код `supervisor.shutdown()` после
`app.run(...)` был мёртвым: закрытие окна убивало shell, оставляя backend
живым (воспроизведено 3 раза: backend переживал WM_CLOSE, lock-файл не
удалялся).
**Фикс**: `app.run_return(...)` → `supervisor.shutdown()` →
`std::process::exit(exit_code)`. Проверено: `backend exited gracefully`,
нулевые orphan-процессы.

### D2 (критичный). UI не может обращаться к API — `supervisor.rs`
Супервайзер не инжектировал `CORS_ORIGIN`, поэтому backend не монтировал
`CORSMiddleware`; CORS-preflight WebView (`OPTIONS /api/v1/papers…` с
`Origin: http://tauri.localhost`) попадал в токен-middleware без токена и
получал 401 — ни один API-запрос UI не проходил (зафиксировано в
`backend.jsonl`: серия `OPTIONS … 401`).
**Фикс**: супервайзер инжектирует `CORS_ORIGIN=http://tauri.localhost`.
`CORSMiddleware` (внешний слой) отвечает на preflight до auth; токен-гейт
остаётся фактической защитой для не-браузерных локальных процессов
(архитектура безопасности E1 не изменилась). Проверено: preflight → 200 +
`Access-Control-Allow-Origin: http://tauri.localhost` + `X-ROS-Token` в
allow-headers; реальный `GET` от UI → 200.

### D3. Deadlock пайпов в `scripts/smoke_backend_sidecar.ps1`
Скрипт перенаправлял stdout/stderr в пайпы, но вычитывал их только **после**
завершения процесса. Буфер пайпа Windows ~4 КБ; после первого 5xx backend
пишет многкилобайтный traceback, блокируется на записи в полный пайп — и
весь event loop замирает (сервер перестаёт отвечать даже на `/health`;
graceful shutdown невозможен, срабатывает kill-fallback). Механизм
подтвердён бинарным поиском: без API-запросов shutdown проходит за ~1 с, с
запросом, дающим 500 — висит >60 с; при редиректе в **файл** (как у
супервайзера) всё работает.
**Фикс**: `ReadToEndAsync()`-задачи запускаются сразу после старта
процесса. Проверено: smoke полностью зелёный (401/401/500-гейт, graceful
shutdown exit 0, токен не в выводе).
**Замечание**: сам супервайзер не затронут (редирект в файл `backend.jsonl`),
но поведение «frozen backend блокируется при заполнении stdout-пайпа» —
свойство синхронного логирования в Python/Windows; задокументировано здесь
как ограничение при внешнем запуске sidecar с пайп-редиректом.

### D4 (методологическое). Инкрементальный `cargo build --release` без `custom-protocol`
Сборка без feature `custom-protocol` (её включает только `tauri build`)
не регистрирует asset-протокол — packaged-окно остаётся пустым и UI не
делает запросов. Не дефект кода; зафиксировано как требование: проверочные
сборки выполнять только через `npm run build:desktop`.

## 4. Прочие наблюдения

- Readiness-полл и worker-старт (processing/translation/visual) штатные;
  при graceful shutdown воркеры drain'ятся до завершения lifespan.
- Orphan guard (`taskkill /F` по lock-файлу) отрабатывает стабильно,
  включая несколько подряд аномальных завершений; worker-lease механика
  делает это безопасным.
- GUI-наблюдение на живой машине пользователя: состояние UI косвенно
  верифицировано журналом доступа backend (preflight/GET-статусы), что
  является надёжным доказательством прохождения CSP + CORS + token-гейта.

## 5. Изменённые файлы

- `frontend/src-tauri/src/lib.rs` — `run` → `run_return` + shutdown +
  явный exit (фикс D1).
- `frontend/src-tauri/src/supervisor.rs` — инжекция `CORS_ORIGIN`
  (фикс D2).
- `scripts/smoke_backend_sidecar.ps1` — drain пайпов с момента старта
  (фикс D3).

Backend-код, API-контракты, CSP и архитектура супервайзера не менялись.

## 6. Качество

- `cargo test --lib` (frontend/src-tauri): 4 passed.
- `tauri build` (release + NSIS bundle): успешно.
- Smoke frozen backend после фикса D3: все проверки зелёные.
- commit/push не выполнялись; тестовая БД `researchos_e2e` удалена.

## 7. Итоговый статус

**Все 9 сценариев — PASS** после исправления дефектов D1–D3. Tauri shell
корректно управляет жизненным циклом frozen backend на Windows: старт,
readiness, токен-авторизация API, отказ неавторизованным запросам,
graceful-закрытие, перезапуск, crash-recovery, обработка занятых портов и
отсутствие orphan-процессов. Токен ни в одном логе не присутствует.