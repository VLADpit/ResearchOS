# ResearchOS — Embedded PostgreSQL: Design & Feasibility (Task 07.5-E2.0)

> **Статус:** дизайн-документ. Код, конфигурация, зависимости и БД в этой
> задаче **не изменялись**; установщик не создавался; commit/push не
> выполнялся. Документ опирается на фактическое состояние репозитория и на
> результаты E0 (`docs/backend_packaging_spike.md`), E0.1
> (`docs/backend_packaging_verification.md`), E1 (`docs/tauri_backend_supervisor.md`)
> и E2.1 (`docs/tauri_supervisor_e2e.md`).

**Цель:** спроектировать автономную поставку PostgreSQL внутри desktop-приложения
ResearchOS для Windows, закрыв известное ограничение E1 («PostgreSQL не
упакован», `tauri_backend_supervisor.md` §7) в рамках strategy 1 из
`docs/desktop_productization_design.md` §4.1.

---

## 1. Входной срез: что уже есть

Факты, проверенные в репозитории:

| Область | Состояние |
|---|---|
| СУБД в dev | PostgreSQL 15 (`docker-compose.yml`, `postgres:15-alpine`), доступ через `DATABASE_URL` (asyncpg, SQLAlchemy 2 async) |
| Схема | 10 Alembic-миграций `0001`–`0010` (JSONB, partial unique indexes, CHECK); применяются вручную (`alembic upgrade head`); `alembic/env.py` берёт URL из `Settings.database_url` |
| Backend | PyInstaller one-folder sidecar; host/port из `ROS_HOST`/`ROS_PORT`; per-run токен (`ROS_API_TOKEN`, default-off); graceful shutdown через `ROS_SHUTDOWN_FILE` |
| Супервайзер (E1, проверен E2.1) | Tauri 2 shell: single-instance lock, фиксированный диапазон loopback-портов **8765–8774** для backend, `backend.lock.json`, orphan guard (`taskkill /F`), readiness-полл `/health/ready`, `runtime-config.json` (`databaseUrl`, `storageRoot`, `workersEnabled`), логи в `%LOCALAPPDATA%\ResearchOS\logs` |
| Воркеры | Три PostgreSQL-backed claim/lease/retry-цикла внутри backend (processing/translation/visual), graceful drain; crash-устойчивость за счёт lease-механики |
| Storage | `LocalStorageAdapter`: content-addressed SHA-256 дерево, атомарная публикация `os.replace`, `STORAGE_ROOT` (по умолчанию CWD-relative `data/documents`) |
| Расположение репозитория | Рабочая копия лежит в `C:\Users\vladp\OneDrive\Desktop\ResearchOS` — **под OneDrive**. Это только dev-каталог; пользовательские данные должны жить вне него (см. §9.4) |

Вывод: весь остальной desktop-стек (супервайзер, sidecar, изолированный env,
lock-файлы, readiness, orphan guard) уже существует и проверен на живом
Windows. Missing piece — именно lifecycle PostgreSQL: initdb, запуск,
остановка, восстановление, миграции, backup.

## 2. Feasibility-сводка (чек-лист задачи)

| # | Вопрос | Вердикт | Ключевые основания |
|---|---|---|---|
| F1 | Способ распространения и лицензия | ✅ OS | PostgreSQL License (BSD/MIT-подобная), перераспределение бинарников разрешено; EDB выкладывает официальные zip-архивы бинарников установщика для Windows (проверено: версии 14–19, включая 15.x и 16.x) |
| F2 | initdb / конфигурация / запуск / shutdown | ✅ OS | `initdb`, `postgres`, `pg_ctl`, `psql`, `pg_dump`, `pg_isready` — все бинарники входят в zip-поставку; работают как обычные child-процессы без services/admin |
| F3 | Выделенный порт + защита локального подключения | ✅ OS | Отдельный фиксированный диапазон loopback-портов (8790–8799, §6.2); `listen_addresses='127.0.0.1'`; `pg_hba.conf` только loopback + SCRAM |
| F4 | Создание пользователя и базы | ✅ OS | `initdb --username` + bootstrap-этап `CREATE DATABASE` (§5.2) |
| F5 | Применение Alembic migrations | ✅ OS | Миграции чистые (только стандартные PG-фичи, совместимые с 15/16); runner — `--migrate` режим frozen sidecar (§8.1) |
| F6 | Восстановление после аварийного завершения | ✅ OS | WAL crash recovery при старте + stale `postmaster.pid` + lease-рекавери воркеров (существующий механизм) |
| F7 | Обновление версии PostgreSQL | ✅ OS (с оговоркой) | Минорные обновления — замена бинарников on-the-fly; мажорные — явный `pg_upgrade`-процедура с бэкапом (§8.3) |
| F8 | Backup/restore пары PostgreSQL + STORAGE_ROOT | ✅ OS | `pg_dump -Fc` + копия дерева storage; парный манифест (§7) |
| F9 | Данные вне каталога установки и OneDrive | ✅ OS | `%APPDATA%\ResearchOS` (vault) + детекция sync-каталогов с отказом старта (§9.4) |
| F10 | Нехватка диска / повреждение БД / конфликт процессов | ✅ OS (bounded) | Preflight проверки, честные экраны ошибок, lock datadir + single-instance (§9) |

**Итог: embedded PostgreSQL для Windows технически осуществим** без admin-прав,
без системных сервисов и без изменения кода backend (за исключением
мелкого `--migrate` режима entry-точки, требующего approval в E2).

## 3. Стратегия поставки: сравнение альтернатив

| Вариант | Размер | Права/безопасность | Сложность поддержки | Вердикт |
|---|---|---|---|---|
| **A. EDB zip-бинарники, встроенные в установочный каталог** | +~120–180 МБ (unpacked, 16.x) | Нет admin; loopback-only; нет системного сервиса и firewall-промптов | Низкая: один артефакт, версии pin'ятся в CI | **Рекомендуется** |
| B. Crate `embedded-postgres` (Rust; бинарники тянутся из Maven-репозитория `org.postgresql:postgresql-embedded-*`) | Аналогично A | Аналогично A | Средняя: рантайм-зависимость от внешнего Maven в build-пайплайне; статус/лицензия артефактов требует отдельной проверки | Запасной вариант A (механика та же — те же бинарники EDB-сборки) |
| C. Установщик EDB / PostgreSQL как Windows-сервис | +~300 МБ | **Admin required**; системный сервис; порт 5432-конфликты | Высокая: lifecycle сервисов, orphaned services | Отклонено — ломает «двойной клик» (design §4.1, strategy 3) |
| D. Docker / WSL2 | Тяжёлый VM | Зависимость от Docker Desktop | Высокая | Отклонено — «без Docker» является целью (design §1) |
| E. SQLite | ~0 | None | Низкая | **Отклонено** — по условию задачи и по существу: фиксированная архитектура (PostgreSQL, JSONB, asyncpg, PG-спеичные worker-SQL и интеграционные тесты, `postgresql.JSONB` в миграциях, partial unique indexes). Миграция на SQLite = переписывание persistence-слоя всех модулей |
| F. DuckDB / in-process embedded БД | ~0 | None | — | Отклонено: другой SQL-диалект, нет серверной concurrency-модели claim/lease, которую уже используют три воркера |

### 3.1 Лицензирование (F1)

- PostgreSQL распространяется под **PostgreSQL License** — лицензия уровня BSD/MIT:
  «use, copy, modify, and distribute … for any purpose, without fee» (проверено
  на postgresql.org/about/licence). Проприетарный бандлинг бинарников в состав
  закрытого установщика **разрешён**.
- Обязательное условие: сохранить copyright-notice и текст лицензии во всех
  копиях → в установщик добавляется файл `THIRD-PARTY-LICENSES/postgresql.txt`
  (текст лицензии есть в составе EDB-поставки; при упаковке не выбрасывать
  NOTICE/license-файлы из архива).
- Никакие GPL-компоненты в поставку не вносятся; asyncpg/SQLAlchemy (MIT)
  лицензионно совместимы.
- Верификация происхождения: бинарники скачиваются **только по HTTPS с
  enterprisedb.com**, SHA-256 архива фиксируется в манифесте CI-сборки и
  публикуется рядом с release-артефактами (`SHA256SUMS.txt`).

### 3.2 Обоснование выбора A

1. Единственный вариант, удовлетворяющий всем трём жёстким целям: без admin,
   без системных изменений машины, без «ручного» PostgreSQL/Docker.
2. Официальные бинарники (не самосбор) — минимальный риск сборки и лицензий.
3. Все нужные утилиты (`initdb`, `postgres`, `pg_ctl`, `psql`, `pg_dump`,
   `pg_restore`, `pg_isready`, `pg_upgrade`) уже входят в zip-поставку —
   сторонние обёртки не нужны.
4. Механика идентична варианту B, но без внешней зависимости от Maven-артефактов:
   наш CI кладёт проверенный zip в ресурсы сборки sidecar/установщика,
   end-user получает детерминированный набор файлов.

**Pin версии:** стартуем с **major 16 (latest minor из поставки EDB)**.
Обоснование: dev-контур остаётся на `postgres:15-alpine` (parity не критична —
embedded PG полностью изолирован), 16 даёт запас по support-horizon и позволяет
один раз обкатать путь `pg_upgrade` 15→16 для данных, мигрированных извне.
Миграции 0001–0010 и SQLAlchemy 2/asyncpg одинаково работают на 15 и 16.
Решение фиксируется в манифесте сборки и меняется только отдельным approval.

## 4. Целевая архитектура

### 4.1 Процессная модель

```text
ResearchOS.exe (Tauri 2 shell — Supervisor)
 ├── single-instance lock (уже есть, E1)
 ├── PgSupervisor (новый модуль в supervisor.rs)
 │     ├── проверка vault-каталога и детекция sync-папок (§9.4)
 │     ├── disk preflight (§9.1)
 │     ├── initdb (только при пустом pgdata, один раз)
 │     ├── генерация/чтение пароля БД в runtime-config.json (§6.3)
 │     ├── spawn postgres.exe (127.0.0.1, порт из диапазона 8790–8799)
 │     ├── readiness-полл (TCP + auth-check, bounded)
 │     ├── crash-детект по выходу процесса + stale postmaster.pid (§9.2)
 │     └── graceful stop через pg_ctl -m fast, kill — только fallback
 ├── Migration runner: researchos-backend.exe --migrate (§8.1)
 ├── BackendSupervisor (существующий, E1/E2.1)
 │     └── spawn researchos-backend.exe (127.0.0.1, 8765–8774, токен)
 └── React UI
```

Порядок запуска жёсткий: **PG → миграции → backend** (backend не стартует,
пока схема не промигрирована). Остановка — в обратном порядке: backend
(drain воркеров) → PG (`pg_ctl stop -m fast`).

### 4.2 Расположение файлов

```text
<install dir>\postgresql\            бинарники PG 16.x (read-only, заменяются при обновлении)
                                      
%APPDATA%\ResearchOS\               «vault» — исследовательские данные (не удаляется при обновлении)
 ├── pgdata\                        data directory PostgreSQL
 ├── documents\                     STORAGE_ROOT (content-addressed PDF/PNG)
 ├── runtime-config.json            databaseUrl, storageRoot, workersEnabled (+ пароль БД, §6.3)
 └── backups\                       бэкапы (§7)

%LOCALAPPDATA%\ResearchOS\logs\     supervisor.log, backend.jsonl, postgres.log
```

Принцип из design §5.1 сохраняется: **каталог установки descartируемый (заменяемый),
`%APPDATA%\ResearchOS` — актив пользователя**. Бинарники PG лежат в установочном
каталоге рядом с sidecar (обновление/удаление приложения их не затрагивает);
данные — только в vault.

### 4.3 Связь с существующим кодом

Backend не знает об embedded PG и не меняется: супервайзер подставляет
`DATABASE_URL=postgresql+asyncpg://researchos:<password>@127.0.0.1:<port>/researchos`
в уже существующий конфиг-контракт `runtime-config.json → databaseUrl`.
`Settings`, `core/database.py`, воркеры и `LocalStorageAdapter` остаются
неизменными — это прямое следствие того, что E1 уже отделил конфигурацию
супервайзера от dev-`.env`.

## 5. Схема жизненного цикла

### 5.1 Первый запуск (пустой vault)

```text
1  Создать %APPDATA%\ResearchOS\{pgdata,documents,backups}; проверить диск (§9.1)
   и синхронизирующую папку (§9.4).
2  Сгенерировать пароль БД (OsRng, 32 байта → hex) — только для первого запуска.
3  initdb:
     postgresql\bin\initdb.exe -D <vault>\pgdata
       -U researchos -A scram-sha-256 --pwfile=<temp>
       -E UTF8 --locale=C
   (~2–5 с). Temp-файл пароля удаляется сразу после initdb.
4  Bootstrap-старт: postgres.exe -D pgdata -p <port> -h 127.0.0.1 (bootstrap-порт
   тоже из диапазона 8790–8799) → psql: CREATE DATABASE researchos
   → остановка. (Создание БД до миграций, §5.2.)
5  Запись runtime-config.json (databaseUrl со сгенерированным паролем).
6  Переход к Regular-старту (§5.2).
```

### 5.2 Regular-старт

```text
1  Валидация vault: каталоги на месте; pgdata содержит PG_VERSION совместимого
   major (иначе — экран «требует обновления», §8.3); детекция sync-папок (§9.4).
2  Disk preflight (§9.1).
3  Stale-pid проверка: postmaster.pid существует, но Process ID не жив / не наш →
   crash-сценарий (§9.2): логируем, запускаем сервер — PG сам выполнит WAL
   crash recovery; принудительное удаление postmaster.pid вручную запрещено.
4  Выбор свободного порта 8790–8799 (та же механика, что select_port() у backend;
   отдельный диапазон, чтобы PG и backend никогда не конкурировали).
5  Spawn: postgres.exe -D <vault>\pgdata -h 127.0.0.1 -p <port>
   -c config_file=<vault>\pgdata\researchos.conf  (наш минимальный include-файл,
   §5.4); stdout/stderr → postgres.log (редирект в файл, не пайп — урок D3 из E2.1).
6  Readiness: TCP-коннект + auth-check (psql -c 'SELECT 1' с паролем из
   runtime-config.json), bounded timeout ~30 с, интервал 500 мс — паттерн E1.
7  Миграции: researchos-backend.exe --migrate (alembic upgrade head, §8.1);
   ненулевой exit → boot блокируется, экран ошибки с «Open logs», БД не тронута.
8  BackendSupervisor.start() — как сегодня (E1/E2.1), но databaseUrl берётся
   из runtime-config.json, заполненного PgSupervisor'ом.
```

### 5.3 Regular-стоп

```text
1  Закрытие окна → shutdown backend (ROS_SHUTDOWN_FILE, drain воркеров, ≤20 с —
   существующий механизм E1).
2  pg_ctl.exe stop -D <vault>\pgdata -m fast -w -t 30 (checkpoint + fast shutdown;
   НИКОГДА не kill на штатном пути — БД является исследовательскими данными).
3  Удаление lock-файлов; shell завершается. Orphan guard при abnormal-старте
   добивает зависшие процессы в порядке backend → postgres.
```

### 5.4 Конфигурация сервера (researchos.conf)

Минимальный явный файл в `pgdata` (генерируется супервайзером при первом
запуске и обновляется при смене дефолтов):

```text
listen_addresses = '127.0.0.1'
port = <из диапазона 8790-8799, задаётся -p>
password_encryption = scram-sha-256
max_connections = 20            # backend pool + alembic + pg_dump/psql
shared_buffers = 128MB          # консервативно для 16 GB RAM
logging_collector = on          # в %LOCALAPPDATA%\...\logs (логинг через -l файл)
log_min_messages = warning
log_rotation_size = 10MB        # ротация, чтобы postgres.log не рос бесконечно
fsync = on                      # не отключаем: надёжность важнее скорости
```

Никаких `unix_socket` (на Windows нерелевантно), никаких прав outside
loopback. Параметры, которые нельзя менять по ходу: `fsync`,
`full_page_writes`, `synchronous_commit` — гарантия durability после crash.

## 6. Безопасность локального подключения

### 6.1 Модель угроз

Единственный реалистичный противник — **другой локальный процесс** на той же
машине (или браузер пользователя). Сеть снаружи не существует: сервер не
слушает не-loopback интерфейсы, firewall-промпты не возникают (преимущество
перед «установленным» PostgreSQL, design §2.3).

### 6.2 Порт

- Диапазон **8790–8799** — фиксированный, отдельно от backend-диапазона
  8765–8774; выбор первого свободного порта той же механикой, что
  `select_port()` в `supervisor.rs`.
- CSP не затрагивается: frontend никогда не общается с PostgreSQL напрямую,
  поэтому, в отличие от backend-портов, расширять `tauri.conf.json` не нужно.
- Все 10 портов заняты → честная ошибка boot-экрана с перечислением диапазона
  (паттерн E2.1, сценарий 8).

### 6.3 Аутентификация и секреты

- Пароль БД генерируется один раз (OsRng, 32 байта) при первом initdb и
  **сохраняется** в `runtime-config.json` (пароль постоянный между запусками —
  иначе существующие SCRAM-хэши в `pg_authid` не совпадут).
- Защита `runtime-config.json`: restrict-ACL только для текущего пользователя
  (`icacls`: удалить наследование, оставить CurrentUser + SYSTEM) — тот же
  подход, что design §5.2; Windows-ACL — достаточный уровень для single-user
  desktop threat model, DPAPI-шифрование как возможное усиление в будущем.
- Пароль не попадает в логи (`supervisor.log`, `backend.jsonl`,
  `postgres.log` — `log_min_messages=warning`, passwords не логируются по
  умолчанию и `log_connections` выключен); в `DATABASE_URL` с паролем
  доступны только backend-процесс и утилиты супервайзера. Проверка на отсутствие
  секрета в логах включается в smoke-тесты E2.2 по образцу E1/E2.1.

### 6.4 pg_hba.conf

Единственная строка (генерируется супервайзером при первом запуске):

```text
# TYPE  DATABASE     USER       ADDRESS       METHOD
host    researchos   researchos 127.0.0.1/32  scram-sha-256
local   all          postgres                     # опц.: socket-only admin
```

Никаких `0.0.0.0/0`, `trust` и `md5`. Superuser-доступ прикладному коду не
нужен: приложение работает только ролью `researchos` в БД `researchos`.

### 6.5 ACL на данные

- `pgdata\` и `documents\` — наследуемые ACL `%APPDATA%` (CurrentUser), без
  доступа для других локальных пользователей при наличии таковых.
- Бинарники в install dir — read-only для пользователя.

## 7. Backup/restore (согласованная пара PG + STORAGE_ROOT)

### 7.1 Инвариант

БД и storage — **две половины одного датасета**: строки `documents` ссылаются
на SHA-256 ключи storage, а `storage_object_missing` — существующий честный
error-путь. Бэкап только одной половины **отклоняется как невалидный**.

### 7.2 Формат и процедура backup

```text
1  Остановить backend (worker'ы пишут и в БД, и в storage — Coordinated
   snapshot требует тишины; storage-записи атомарны/content-addressed, но это
   не снимает необходимости координированного снапшота, design §5.5).
2  pg_dump -F c -f backup.dump -d researchos   (custom format — сжатие +
   параллельный restore).
3  Копия дерева <vault>\documents\ (dedupe-friendly: объекты уже SHA-256).
4  manifest.json: {app_version, schema_version(alembic), pg_version,
   dump_sha256, storage_file_count, storage_sha256_list (или tree-hash),
   created_at}.
5  Атомарная publication zip в %APPDATA%\ResearchOS\backups\backup-<ts>.zip.
```

### 7.3 Restore

```text
1  Приложение должно быть закрыто (single-instance уже гарантирует).
2  Распаковка в staging-каталог; верификация manifest (sha256 dump + storage).
3  Текущий pgdata/documents переименовываются в *.pre-restore-<ts> (не удаляются).
4  initdb (новая пустая БД) → pg_restore → копия storage.
5  alembic current должен совпасть с manifest.schema_version; при несовпадении
   (restore бэкапа старой схемы новым приложением) миграции догоняют схему —
   это штатный путь §8.2.
6  Успех → UI-подтверждение; старый snapshot удаляется только явным действием
   пользователя (никогда автоматически).
```

### 7.4 Retention

- v1: ручные бэкапы из Settings (design §5.5, этап E5).
- v2: rolling-снапшоты (N=5) — перед каждым обновлением и еженедельно;
  pruning по retention, никогда не трогает пользовательские данные.
- Preflight: проверка свободного места перед backup (§9.1).

## 8. Обновления и миграции

### 8.1 Применение Alembic (F5)

- **Runner:** `--migrate` режим frozen sidecar. `scripts/freeze_entry.py`
  расширяется: при аргументе `--migrate` запускает alembic API
  (`alembic.command.upgrade(cfg, "head")`) вместо uvicorn. Альтернатива
  (отдельный `researchos-dbtool.exe`) отвергается: удвоение 85+ МБ sidecar.
  Требуется bundle `alembic.ini` + каталог `alembic/` в `_internal`
  (`--add-data`) — по образцу решения с `pypdf` dist-info из E0.1.
  Это изменение entry-скрипта сборки (не API-контракта) — approval в E2.
- `alembic/env.py` уже читает URL из `Settings.database_url` — супервайзер
  инжектирует `DATABASE_URL` и в migrate-процесс, и в backend-процесс.
- Миграции выполняются **каждый boot** перед backend; idempotent (alembic
  version table); при ошибке boot блокируется, БД остаётся в согласованном
  состоянии (каждая миграция атомарна в PG).
- **Schema stamping:** новая миграция `0011_app_meta` (app_version +
  schema_version) — как уже спланировано в design §5.3 / E1; UI честно
  показывает «данные созданы версией X, приложение Y».

### 8.2 Обновления приложения (minor/patch)

```text
1  NSIS-установщик новой версии заменяет только install dir
   (бинарники backend + PostgreSQL); %APPDATA%\ResearchOS не трогается.
2  Перед первым запуском новой версии — автоматический бэкап (§7, v2 flow
   «pre-update safety», design §5.3).
3  Boot: PgSupervisor видит совместимый major → обычный запуск → alembic
   upgrade head (новые миграции догоняют схему).
4  Downgrade (пользователь откатил приложение): новая схема > ожидаемая
   старым приложением → UI показывает явное предупреждение и отказывает в
   деструктивных операциях (design §5.3); файлы PDF version-agnostic.
```

### 8.3 Обновление мажора PostgreSQL (редко)

- Супервайзер сверяет `PG_VERSION` в pgdata с забандленным major.
- Несовпадение → автостарт запрещён: экран «Требуется обновление базы
  данных» с процедурой: авто-бэкап → `pg_upgrade` (обе версии бинарников
  временно в install dir) → миграции → старт. Реализация — этап E8
  (design §5.3). Никогда не удалять datadir автоматически.

## 9. Аварийные и деградационные сценарии

### 9.1 Нехватка диска

- **Preflight** перед initdb: минимум ~1 GB свободно; перед backup: 
  `2 × (размер dump + размер storage)`; ниже порога — честное предупреждение
  в UI, операции не начинаются.
- **Runtime ENOSPC:** PG не может писать WAL → ошибки транзакций; воркеры
  падают в retry/failed штатным lease-путём; UI показывает ошибку записи.
  Запрещено «освобождать место» удалением WAL/pgdata — только явный backup
  пользователя и его ручная очистка.
- `postgres.log` под rotation (§5.4) — логи не съедят диск.

### 9.2 Аварийное завершение / повреждение БД (F6)

| Ситуация | Реакция |
|---|---|
| Kill / power loss, datadir цел | Следующий старт: stale `postmaster.pid` → PG выполняет **WAL crash recovery** (fsync-гарантии, §5.4); lease-рекавери воркеров переставляет незавершённые claims (проверено E2.1 сценарий 7 + lease-механика E0) |
| pgdata повреждён (не стартует даже с recovery) | Boot блокируется: экран ошибки, «Open logs», предложение «Restore из backup» (§7.3); datadir переименовывается в `.corrupt-<ts>` (не удаляется) и создаётся новый — с явным подтверждением пользователя |
| Отсутствует/частично удалённый storage-объект при живой БД | Существующий честный `storage_object_missing` per-document путь — не меняется |
| postgres.exe завис (не умирает) | Bounded timeout на pg_ctl stop (30 с) → fallback kill; при следующем старте — штатный crash recovery |

### 9.3 Конфликт процессов

| Конфликт | Защита |
|---|---|
| Два shell одновременно | tauri-plugin-single-instance (уже есть, E1) |
| Два postgres на одном datadir | Встроенный lock `postmaster.pid` — второй инстанс отказывается стартовать сам |
| Orphan postgres после abnormal-завершения | Orphan guard (паттерн E1): `pg.lock.json` с PID → taskkill fallback → crash recovery при старте |
| Порт занят посторонней программой | select-first-free из 8790–8799; исчерпание диапазона → честная ошибка |
| Сторонний процесс подключается к 127.0.0.1:879x | Требует пароль из `runtime-config.json` (restricted ACL) — недоступен другим пользователям/процессам без чтения файла |

### 9.4 Расположение данных: вне install dir и вне OneDrive (F9)

- Единственное легальное расположение vault — `%APPDATA%\ResearchOS`
  (или переопределение через env для portable-режима, design §5.6).
- **Sync-детекция:** супервайзер отказывается размещать datadir/documents в
  каталоге, чей путь содержит сегмент `OneDrive` (или совпадает с
  `%OneDrive%`/известными sync-корнями), с явным сообщением. Обоснование:
  OneDrive синхронизирует открытые файлы и блокирует их — PostgreSQL на
  синхронизируемом datadir ⇒ риск повреждения (design §9.1, риск-строка
  «Datadir under sync folders»). Текущая dev-копия репозитория лежит внутри
  OneDrive — это допустимо только для dev; пользовательский vault по этому
  пути создаваться не будет никогда.
- Отдельная защита: datadir не должен совпадать с install dir.

## 10. Этапы реализации

Продолжают нумерацию `desktop_productization_design.md` §8; каждый этап
независимо shipped и проходит quality gates (AGENTS.md §10).

| Этап | Содержание | Approval-гейты |
|---|---|---|
| **E2.0** (этот документ) | Дизайн и feasibility | — (design only) |
| **E2.2 — PG packaging spike** | Скачать EDB zip 16.x,checksum'нуть; извлечь в scratch-каталог (вне репозитория, по образцу `C:\ResearchOS_Spike`); прогнать полный цикл initdb → start → createdb → `alembic upgrade head` (реальные миграции 0001–0010) → backend с `DATABASE_URL` → pg_dump → stop; замерить размер/время на чистой Windows VM; проверка VC-runtime зависимостей бинарников | Изменений репозитория нет (артефакты вне) |
| **E2.3 — PgSupervisor в Tauri** | Модуль lifecycle в `supervisor.rs`: initdb/старт/стоп/readiness/stale-pid/orphan guard/disk preflight/sync-детекция; `pg.lock.json`; `--migrate` режим `freeze_entry.py` + bundle `alembic/` в sidecar-скрипт | Изменение entry-скрипта сборки и `supervisor.rs` — по плану E2 (уже в scope design) |
| **E2.4 — E2E-прогон** | Повторить 9 сценариев E2.1, но с embedded PG вместо внешней Docker-БД + сценарии §9 (kill PG, занятые порты, OneDrive-путь, ENOSPC-симуляция) | Только фиксы обнаруженных дефектов |
| **E5 — Data safety** | Backup/restore UI (§7), pre-update авто-бэкап, uninstall data-keep | По плану E5 |
| **E8 — Major upgrade** | `pg_upgrade`-процедура, downgrade-warning, updater | По плану E8 |

Backend-код (Python) на всех этапах не меняется; Rust-изменения локализованы
в `frontend/src-tauri/src/supervisor.rs` (+ новый pg-модуль) и
`scripts/freeze_entry.py`.

## 11. Риски

| Риск | Влияние | Митигация |
|---|---|---|
| VC++ runtime отсутствует на чистой машине → бинарники PG не стартуют | Блокирует запуск | Проверить в E2.2 на clean VM; при необходимости бандлить `vcruntime140.dll`/redist (MIT-совместимо, из official redist) |
| Антивирус/SmartScreen помечают `postgres.exe` | Ложные срабатывания | Code signing (design §4.1/§9); официальные подписанные бинарники EDB менее подозрительны, чем самосбор |
| Size creep установщика (+120–180 МБ) | Медленнее скачивание/установка | NSIS сжатие (LZMA); измерить в E2.2; при боли — вариант «PG устанавливается при первом запуске из кэша» |
| `pg_upgrade`-путь сложен и редко тестируется | Страх потери данных при мажор-обновлении | Только явный流程 с авто-бэкапом (E8); datadir никогда не удаляется |
| Пароль БД в `runtime-config.json` украден локальным zлым процессом | Доступ к данным только с текущей учётки (ACL); процесс того же пользователя теоретически может прочесть | Accept для single-user desktop threat model (тот же уровень, что у токена E1 в env ребёнка); усиление — DPAPI, отложить |
| Initdb на медленном диске/антивирус-скане дольше expectation | Долгий первый запуск | Bounded timeout + честный boot-экран с реальным шагом («Инициализация базы…») |
| Разъезд версий: пользователь перенёс vault на машину с другим major | Нестарт БД | PG_VERSION-проверка на старте + понятный экран (не повреждение) |

## 12. Критерии приёмки (Definition of Done для embedded PG)

На **чистой Windows 11 VM** (без Python/Docker/PG/admin):

1. Первый запуск: initdb + bootstrap + миграции 0001–0010 + backend ready;
   суммарно < 60 с; пользователь не редактирует ни один файл.
2. Backend и PostgreSQL слушают только `127.0.0.1` (проверить `netstat`);
   firewall-промптов не возникает; подключение к порту БД без пароля
   отклоняется.
3. Все 9 сценариев E2.1 проходят с embedded PG (включая kill -9 → crash
   recovery → lease-рекавери → честный статус документа в UI).
4. Обновление приложения на новую версию с новыми миграциями: данные,
   PDF, переводы и позиции чтения сохраняются; pre-update бэкап создан.
5. Backup → restore на второй VM: строки БД совпадают, SHA-256 storage-объектов
   совпадают (критерий design §9.3, пункт 7).
6. Запуск vault внутри OneDrive-каталога → явный отказ с понятным сообщением;
   запуск при занятых 8790–8799 → явная ошибка.
7. Пароль БД отсутствует во всех логах (`supervisor.log`, `backend.jsonl`,
   `postgres.log`) — проверка `Select-String` по образцу E1/E2.1.
8. Нет orphan-процессов `postgres.exe`/`researchos-backend.exe` после каждого
   graceful-закрытия; orphan guard добирает их после abnormal.
9. `THIRD-PARTY-LICENSES/postgresql.txt` присутствует в установочном
   артефакте; SHA-256 PG-архива опубликован в release-манифесте.
10. Rust-тесты PgSupervisor + существующие quality gates (`cargo test`,
    `ruff`, `mypy`, `pytest`) зелёные; backend-код не изменялся.

---

*Изменения в репозитории по этой задаче: только новый документ
`docs/embedded_postgresql_design.md`. Код, миграции, зависимости, БД и
Docker-конфигурация не тронуты; commit/push не выполнялись.*