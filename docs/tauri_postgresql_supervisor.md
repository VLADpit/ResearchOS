# ResearchOS Embedded PostgreSQL Supervisor (Task 07.5-E2.3)

Реализация PgSupervisor в Tauri-оболочке на основе
`docs/embedded_postgresql_design.md` и результатов spike
`docs/postgresql_packaging_spike.md`. Существующий backend-супервайзер (E1)
сохранён без изменений поведения; добавлен только порядок запуска.

> Ограничения соблюдены: API-контракты и CSP не менялись; dev-БД и
> пользовательские данные не затрагивались (live-тесты используют временный
> datadir и отдельный тестовый vault в `%TEMP%`); commit/push не выполнялись.

## 1. Архитектура

```text
ResearchOS.exe (Tauri 2 shell)
 ├── single-instance lock (без изменений, E1)
 ├── pg_supervisor::PgSupervisor (новый, src/pg_supervisor.rs)
 │     ├── resolve_pg_bin_dir: ROS_POSTGRES_DIR → TAURI_RESOURCE_DIR\postgresql
 │     │   → <каталог exe>\postgresql  (принимает и корень, и bin\)
 │     ├── отказ при внешнем databaseUrl в runtime-config.json (legacy E1 mode)
 │     ├── отказ при vault внутри OneDrive / install dir (sync-детекция)
 │     ├── ensure_datadir:
 │     │     пустой  → disk preflight (≥1 GiB) → initdb (SCRAM, --pwfile,
 │     │               временный файл удаляется сразу) → пароль OsRng 64-hex
 │     │     готовый → проверка PG_VERSION major, stale postmaster.pid,
 │     │               пароль из pg-runtime.json; НИКОГДА не реинициализируется
 │     ├── write_server_conf: researchos.conf + researchos_hba.conf
 │     │   (127.0.0.1, SCRAM, fsync=on) — перезаписываются перед каждым спавном
 │     ├── select_pg_port: первый свободный из 8790–8799 (отдельно от backend)
 │     ├── spawn postgres.exe (stdout/stderr → postgres.log, файл, не пайп)
 │     ├── readiness: pg_isready-полл (30 с) + auth-проба psql SELECT 1
 │     ├── bootstrap: CREATE DATABASE researchos (идемпотентно; роль
 │     │   researchos создана initdb -U)
 │     ├── миграции: researchos-backend.exe --migrate (alembic upgrade head,
 │     │   DATABASE_URL из env, лог → postgres-migrate.log)
 │     └── pg-runtime.json: пароль + порт + dataDir, restricted ACL (icacls)
 ├── BackendSupervisor (без изменений): получает DATABASE_URL через env
 └── React UI (без изменений)
```

**Порядок запуска** (lib.rs): PostgreSQL → миграции → backend.
**Порядок остановки**: backend (ROS_SHUTDOWN_FILE, drain воркеров, ≤20 с) →
PostgreSQL (`pg_ctl stop -m fast -w -t 30`, fallback kill ≤5 с — безопасен
благодаря WAL crash recovery).

Если бандл PostgreSQL не найден или задан внешний `databaseUrl`, PgSupervisor
возвращает ошибку, она пишется в `supervisor.log`
("embedded PostgreSQL skipped: …"), и работает прежний путь E1 — dev/E2E-
сценарии не сломаны.

## 2. Безопасность и надёжность (требования задачи)

| Требование | Реализация |
|---|---|
| Только loopback | `listen_addresses='127.0.0.1'` в генерируемом `researchos.conf`; юнит-тест на отсутствие `trust`/`0.0.0.0` |
| `pg_hba.conf`: только `127.0.0.1/32`, SCRAM | Генерируемый файл с двумя host-правилами; юнит-тест каждой строки |
| Datadir/storage вне install dir и OneDrive | Отказ при компоненте пути `onedrive` (case-insensitive) и при vault внутри каталога exe |
| Не удалять/не реинициализировать datadir | initdb только при отсутствии `PG_VERSION`; ненулевой каталог без PG_VERSION → ошибка; потерянный `pg-runtime.json` → диагностика, не реинит; повреждение → экран ошибки (E2.4/UI) |
| Не завершать чужие PostgreSQL | Orphan guard сверяет **полный путь образа процесса** (PowerShell `Get-Process.Path`) с путём нашего `postgres.exe`; при несовпадении/невозможности проверки — процесс не трогается |
| Свободное место перед initdb | Preflight ≥1 GiB через `Win32_LogicalDisk.FreeSpace`; недоступность проверки не блокирует |
| Ошибки → диагностика, не удаление | Все ветки отказов возвращают текстовые ошибки с путями к логам (`postgres.log`, `postgres-migrate.log`, `supervisor.log`); datadir не удаляется нигде |
| Секрет | Пароль 64-hex из OsRNG; в `pg-runtime.json` с `icacls /inheritance:r` (CurrentUser+SYSTEM); `PGPASSWORD` только через env дочерних утилит; `Debug` для `PgRuntime` редает URL; в логах — ни токена, ни пароля (проверено live-тестом) |
| Мажор-версии | `PG_VERSION` vs `postgres --version`: несовпадение → отказ со ссылкой на `pg_upgrade`-процедуру (E8) |

## 3. Изменённые файлы

| Файл | Изменение |
|---|---|
| `frontend/src-tauri/src/pg_supervisor.rs` | Новый модуль: PgSupervisor, хелперы, 10 юнит-тестов + live-тест (env-гейт `ROS_PG_TEST_BINDIR`) |
| `frontend/src-tauri/src/lib.rs` | Оркестрация PG → backend в startup-потоке; инъекция `DATABASE_URL`; остановка backend → PG после `run_return` |
| `frontend/src-tauri/src/supervisor.rs` | Только видимость: `generate_token`, `append_log_line`, `load_supervisor_config`, `resolve_sidecar_exe` → `pub(crate)`; поведение не менялось |
| `scripts/freeze_entry.py` | Режим `--migrate`: `alembic upgrade head` из `_MEIPASS`, результат в `ROS_MIGRATE_LOG` |
| `scripts/build_backend_sidecar.ps1` | `--add-data` для `alembic/` и `alembic.ini` в sidecar |
| `scripts/fetch_postgresql_bundle.ps1` | Новый: скачивание EDB zip 16.16-3 (pin + MD5-гейт, опциональный `-ZipPath` для CI-кэша) и минимальный бандл (~110 МБ: bin без pgAdmin/wx/ecpg + lib + share + license-файлы + BUNDLE_VERSION.txt) |

Backend-код (Python), API-контракты, CSP, `tauri.conf.json`, Cargo-зависимости
(новых нет) не менялись.

## 4. Проверки (фактически выполнено)

Юнит-тесты: `cargo test --lib` (frontend/src-tauri) — **16 passed, 0 failed**,
включая live-тест с реальным бандлом (повторный прогон после фикса D1 также
зелёный). `cargo check --tests` — без ошибок и warning.
`uv run ruff check scripts/freeze_entry.py` — All checks passed.

Live-тест `live_full_cycle` (временный datadir, отдельный тестовый vault,
бандл `C:\ResearchOS_Spike_PG\bundle\postgresql`, sidecar с `--migrate`):

| Сценарий | Результат |
|---|---|
| Инициализация (initdb SCRAM + старт + bootstrap + миграции) | PASS — port из 8790–8799; `alembic_version = 0010_visual_assets` |
| Неверные credentials | PASS — psql с неверным паролем отклонён (SCRAM) |
| Graceful shutdown | PASS — `pg_ctl stop -m fast`, порт освобождён (`pg_isready` → no response) |
| Повторный запуск | PASS — тот же datadir/пароль, тестовая строка целая (нет реинициализации) |
| Crash recovery | PASS — `taskkill /F` postmaster → рестарт с WAL recovery, данные целы |
| Orphan guard (чужой процесс) | PASS — процесс `cmd/ping` в lock-файле НЕ убит (путь образа не совпал) |
| Orphan guard (свой postgres) | PASS — живой postgres с верифицированным путём убит guard'ом |
| Утечка секретов | PASS — пароль отсутствует в `supervisor.log` и `postgres.log` |
| Конфликт портов | PASS (юнит) — все 8790–8799 заняты → явная ошибка выбора порта |

Миграции через sidecar: `researchos-backend.exe --migrate` применён к
embedded PG 16.16 внутри live-теста (alembic INFO-логи видны в выводе);
sidecar пересобран `scripts/build_backend_sidecar.ps1` (alembic.ini +
alembic/versions, 10 файлов, в `_internal`).

## 5. Обнаруженные дефекты и исправления в ходе задачи

- **D1 (дефект кода).** `ensure_datadir`: `map_err(...)?` при отсутствии
  datadir возвращал пустую ошибку вместо перехода к initdb. Исправлено на
  явный `match` (NotFound → 0 entries). Ловлен live-тестом.
- **D2 (свойство бинарников EDB).** `postgres.exe` с полностью очищенным
  окружением (`env_clear` + SystemRoot/TEMP) падает с access violation
  (0xC0000005) без записи в лог. Решение: наследовать окружение shell-а,
  фильтруя `ROS_*`, `DATABASE_URL`, `PG*`, `API_TOKEN` (окружение shell-а
  не содержит секретов). Задокументировано в комментарии к `spawn_postgres`.
- **D3 (парсер версии).** Первый парсер `postgres --version` разбивал по
  `"PostgreSQL "`, что не совпадает с форматом `(PostgreSQL) 16.16`; заменён
  на извлечение первой последовательности цифр + юнит-тест.

## 6. Ограничения и оставшиеся риски

- GUI-level сценарий (реальный запуск `npm run build:desktop` с bundled PG в
  `%TAURI_RESOURCE_DIR%`) не автоматизирован: бандл кладётся в ресурсы
  установщика на этапе E2.4/E4. Сейчас разрешение идёт через
  `ROS_POSTGRES_DIR`/`TAURI_RESOURCE_DIR`/каталог exe.
- VC++ runtime: бинарники запустились на этой машине (не «чистая» VM);
  проверка clean VM + возможный бандл `vc_redist` — задача E2.4.
- `process_image_path`/`free_disk_bytes` используют PowerShell one-shot
  (медленно, но только в редких ветках orphan guard / preflight).
- Orphan guard не трогает процесс без подтверждённого пути — при PID reuse
  возможен ложный «left untouched»; datadir при этом защищён lock-файлом
  самого PostgreSQL.
- Миграционный лог `postgres-migrate.log` пишется frozen-процессом; в
  сообщениях об ошибках SQLAlchemy пароль маскируется (`***`), но это зависит
  от формата исключения — при E5 добавить sanitization в UI-экспорт
  диагностики.
- Тест «нехватка диска» не симулировался физически (порог 1 GiB не
  достигался); логика покрыта кодом, но не live-прогоном.
- Пароль БД хранится в открытом виде в `pg-runtime.json` под restricted ACL —
  приемлемо для single-user threat model (design §6.3); DPAPI-усиление —
  будущая опция.

## 7. Итог

PgSupervisor реализован и проверен: полный жизненный цикл embedded PostgreSQL
16.16 (initdb → SCRAM → loopback → bootstrap → миграции → graceful stop →
crash recovery → orphan guard) работает на реальном минимальном бандле;
существующий BackendSupervisor и dev-режимы не затронуты; секреты не утекают
в логи. Оставшиеся шаги (установщик, clean VM, E2E packaged-сборки) — E2.4/E4.

---

*Commit/push не выполнялись; пользовательские данные и dev-БД не затрагивались;
все тестовые артефакты — в `%TEMP%` и `C:\ResearchOS_Spike_PG` (вне
репозитория).*