# ResearchOS Full Desktop Integration E2E (Task 07.5-E2.4)

Полная проверка packaged ResearchOS на Windows по цепочке
**Tauri shell → embedded PostgreSQL → миграции → frozen backend → React UI**
по десяти сценариям жизненного цикла, включая реальный документный pipeline,
crash-recovery, закрытие с drain воркеров, отсутствие orphan-процессов и
отсутствие утечек секретов. Архитектура и контракты не изменялись; дефектов,
требующих правок кода, **не обнаружено** (см. §4–5).

## 1. Стенд

- ОС: Windows, PowerShell; сессия **без прав администратора**
  (`BUILTIN\Администраторы` = «Группа, используемая только для запрета» —
  elevated-контекст отсутствует во всех прогонах).
- Приложение: packaged-сборка `npm run build:desktop` (`tauri build`, release
  + `custom-protocol`, NSIS bundle `ResearchOS_0.1.0_x64-setup.exe` собран);
  exe `frontend/src-tauri/target/release/researchos-desktop.exe`. Сборка
  выполнена в ходе задачи, поскольку предыдущий exe был старее
  `lib.rs`/`pg_supervisor.rs`.
- Backend: PyInstaller one-folder sidecar
  (`frontend/src-tauri/sidecar/researchos-backend/`, актуален по датам
  сборок относительно всех исходников `src/`).
- PostgreSQL: минимальный бандл EDB 16.16 (`C:\ResearchOS_Spike_PG\bundle\
  postgresql`), подключён через предусмотренный код override
  `ROS_POSTGRES_DIR`; sidecar — через `ROS_BACKEND_DIR` (в прогоне из
  каталога с пробелами — через резолв от каталога exe).
- Изоляция: **отдельный тестовый профиль** — `APPDATA`/`LOCALAPPDATA`
  подменены на `%TEMP%\ros_e2e_24\profile\...` (создание новой учётной
  записи Windows требует админ-прав, поэтому использована env-изоляция,
  которую код честно читает: vault = `%APPDATA%\ResearchOS`, логи =
  `%LOCALAPPDATA%\ResearchOS\logs`). Dev-БД, пользовательские данные и
  установленный на машине PostgreSQL (6 чужих postgres-процессов) не
  затрагивались и остались живы после всех прогонов.
- Прогоны: run1–run10 (первый запуск, перезапуск, crash-серии, конкуренты
  портов, повреждённый datadir, отсутствующий бандл, каталог с пробелами).
- Наблюдение за UI: журнал доступа backend (`backend.jsonl`) + фактическая
  интерактивная работа пользователя в окне packaged-приложения во время
  run1 (поиск papers, загрузка PDF, visual-run, reading-position) — всё
  зафиксировано в логах тестового backend.

## 2. Результаты сценариев

| # | Сценарий | Статус | Доказательство |
|---|---|---|---|
| 1 | Первый запуск на чистом профиле | PASS | run1: пустой vault → `initdb completed` → `embedded postgres prepared: port 8790` → `database researchos created (bootstrap)` → `alembic migrations applied` → `embedded postgres ready` → `backend ready` суммарно за ~5 с; окно «ResearchOS» открыто |
| 2 | Авто-initdb, создание БД и миграции | PASS | `PG_VERSION` в datadir; `psql`: `alembic_version = 0010_visual_assets`, 11 таблиц public; initdb выполнен ровно один раз за все прогоны (повторных initdb при перезапусках нет) |
| 3 | UI открывается после readiness | PASS | `backend.jsonl` run1: после `backend ready` — `OPTIONS /api/v1/papers… 200` (preflight) → `GET /api/v1/papers… 200`; далее интерактивные запросы пользователя (search → documents → visual-runs → reading-position), все 200/201/202 |
| 4 | Реальный pipeline: PDF → extraction → structuring | PASS | Два независимых подтверждения: (a) пользователь загрузил реальный OpenAccess PDF `1611.09347` через UI → `status=completed, stage=completed`, structured-артефакт создан; (b) controlled-прогон через API packaged backend: без токена → **401**, `POST /papers/3/documents` (fixture PDF) → 201 → воркер: `claimed document=2` → `completed/completed` → `POST …/structure` → артефакт `heuristic-segmenter v0.1.0`, 2 секции (Introduction, Methodology), paragraphs с provenance, 0 warnings |
| 5 | Перезапуск с сохранением данных | PASS | run2 (тот же datadir, без initdb): `GET /documents/2` → `completed/fixture.pdf`, `structured-extractions/latest` → `available=true, id=2`; run4 после crash: те же данные + 20 papers |
| 6 | Crash backend и PostgreSQL, восстановление | PASS | `taskkill /F` backend → `backend process exited unexpectedly` → `restarting backend after failure` → `backend restarted and ready` (~1 с), health 200; `taskkill /F` postmaster → API честно даёт **500** (не падение), graceful-закрытие проходит (`embedded postgres exited`); следующий запуск (run4): `database system was not properly shut down; automatic recovery in progress` → `redo done` → `database system is ready`, данные целы |
| 7 | Закрытие: workers drain → backend stop → PostgreSQL stop | PASS | WM_CLOSE (run1/run4/run10): `backend.jsonl`: `Shutting down` → `document processing worker stopped` → `translation worker stopped` → `visual extraction worker stopped` → `Application shutdown complete`; `supervisor.log`: `backend exited gracefully` → `embedded postgres stopped gracefully (pg_ctl stop -m fast)` — строгий порядок |
| 8 | Повторный запуск без orphan-процессов | PASS | После каждого graceful-закрытия: `Get-Process researchos-desktop,researchos-backend` → пусто; postgres-процессов нашего бандла → 0; `backend.lock.json`/`backend.shutdown`/`pg.lock.json` удалены; в vault остаётся только `pg-runtime.json` под restricted ACL |
| 9 | Нет утечки секретов в логах и окружении | PASS | Поиск `[0-9a-f]{64}` (per-run токен) и пароля из `pg-runtime.json` по всем логам (`supervisor.log`, `backend.jsonl`, `postgres.log`, `postgres-migrate.log`) за все прогоны → **0 совпадений**; дамп env backend-процесса (чтение PEB): нет `PYTHONPATH/PYTHONHOME/PYTHONSTARTUP`, секреты только intended (`ROS_API_TOKEN`, `DATABASE_URL`); `pg-runtime.json`: ACL только `СИСТЕМА` + CurrentUser |
| 10 | Ошибки диска, портов, повреждённого datadir | PASS (кроме физической симуляции диска — см. §5) | Порты backend: 10 слушателей на 8765–8774 → `supervisor prepare failed: no free loopback port in the configured range (8765-8774)`, backend не спавнился, окно открывается; порты PG: 8790–8799 заняты → `embedded PostgreSQL skipped: no free loopback port in the PostgreSQL range (8790-8799)` → `supervisor prepare failed: DATABASE_URL is not configured…` (деградация без падения); повреждённый datadir: nonzero-каталог без `PG_VERSION` → `refusing to initialize PostgreSQL over a non-empty directory without PG_VERSION`, каталог не тронут (junk-файлы целы, реинициализации нет); отсутствующий бандл → ошибка со списком проверенных путей и подсказкой `scripts\fetch_postgresql_bundle.ps1` |
| + | Запуск из каталога с пробелами, без админ-прав | PASS | exe + sidecar скопированы в `…\Temp\ros e2e spaced app\researchos-desktop\`; sidecar найден резолвом от каталога exe (`\\?\…\ros e2e spaced app\…\researchos-backend.exe`), полный цикл initdb→migrations→backend ready, API-запрос с токеном → 200 |

Дополнительно подтверждено: чужой локальный процесс временно удерживал
8790/8791 во время прогонов — `select_pg_port` корректно пропустил занятые
порты (run5 поднял PG на 8791); ни один чужой PostgreSQL-процесс супервайзер
не трогал (path-verified orphan guard).

## 3. Ключевые timings

- Первый запуск (initdb + bootstrap + миграции + readiness backend): ~5 с.
- Перезапуск на готовом datadir (PG + миграции-noop + backend): ~4 с.
- Автоматический рестарт backend после crash: ~1 с до `backend restarted and
  ready`.
- WAL crash recovery после `taskkill /F` postmaster: <1 с (`redo done`),
  приложение полностью готово за ~30 с (полный startup-цикл).

## 4. Обнаруженные дефекты

**Не обнаружено.** Все десять сценариев и обе дополнительные проверки прошли
на текущих сборках без правок кода. Изменений в репозиторий не вносилось
(единственный новый файл — этот документ); commit/push не выполнялись.

## 5. Ограничения и наблюдения

- **NSIS-инсталлятор не запускался**: `tauri.conf.json` пока не вкладывает
  PostgreSQL-бандл и sidecar в ресурсы установщика (это задача E4). E2E
  проверял packaged release-exe с предусмотренными overrides
  `ROS_POSTGRES_DIR`/`ROS_BACKEND_DIR`/резолвом от каталога exe — то есть
  всю цепочку, но не «двойной клик по установщику».
- **Ошибки диска не симулировались физически** (нехватка места / сбои
  записи): порог preflight ≥1 GiB и ветки ошибок покрыты юнит-тестами E2.3,
  но live-прогон не выполнялся (ограничение наследуется из E2.3).
- **Не «чистая» VM и не новая учётная запись Windows**: создание отдельного
  профиля требует админ-прав; использована env-изоляция `APPDATA`/
  `LOCALAPPDATA` (код читает их честно). VC++ runtime проверен на живой
  машине, не на clean VM (проверка clean VM + возможный `vc_redist` — E4).
- GUI-наблюдение косвенное (журнал доступа backend), но усилено прямой
  интерактивной работой пользователя в окне во время run1; окно открывалось
  во всех прогонах, включая деградированные (конфликт портов, повреждённый
  datadir, отсутствующий бандл) — без зависаний.
- Тестовые артефакты: `%TEMP%\ros_e2e_24` (профили, логи, fixture PDF,
  harness-скрипты). Экспорты per-run токенов удалены сразу после прогонов;
  токены ни в одном логе не фиксировались (by design).

## 6. Итоговая готовность

**Полный packaged-стек ResearchOS готов к desktop-интеграции на Windows:**
Tauri shell корректно управляет всем циклом — первый запуск с initdb и
миграциями, readiness UI, реальный документный pipeline (extraction +
structuring), сохранность данных между перезапусками, восстановление после
crash backend и PostgreSQL (включая WAL recovery), штатное закрытие с drain
воркеров в правильном порядке, отсутствие orphan-процессов, отсутствие
утечек секретов в логах и окружении, а также корректная деградация при
конфликтах портов, повреждённом datadir и отсутствующем бандле. Работает из
каталога с пробелами без прав администратора. Оставшиеся шаги перед
релизом: включение бандла PostgreSQL и sidecar в ресурсы установщика (E4)
и проверка на clean VM.