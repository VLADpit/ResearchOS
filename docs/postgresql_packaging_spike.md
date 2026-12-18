# PostgreSQL Packaging Spike (Task 07.5-E2.2)

Экспериментальная проверка автономной поставки PostgreSQL 16 для Windows
согласно дизайн-документу `docs/embedded_postgresql_design.md` (§3, §5, §10).

> **Ограничения соблюдены:** все бинарники, datadir и логи — в
> `C:\ResearchOS_Spike_PG` (вне репозитория и вне OneDrive); использовалась
> только тестовая БД `researchos_spike`; код проекта, зависимости, `.env`,
> миграции и существующие БД (Docker `researchos`) не изменялись; PgSupervisor
> не реализовывался; commit/push не выполнялись. Единственное изменение в
> репозитории — этот документ.

## 1. Источник и версия бинарников

- Источник: **официальные «binaries from installer» zip-архивы EDB**
  (https://www.enterprisedb.com/download-postgresql-binaries).
- Версия: **PostgreSQL 16.16 (revision 3), win x64**.
- URL: `https://get.enterprisedb.com/postgresql/postgresql-16.16-3-windows-x64-binaries.zip`
- Размер zip: **378 063 326 байт (≈ 360.5 МБ)**; скачан по HTTPS.
- Контрольные суммы (сверены после скачивания):
  - MD5 (официальный, с enterprisedb.com): `2d5094fe89031e287aaa96580e90209d` — **совпал** ✅
  - SHA-256 (для release-манифеста): `aef2668e9caf7cb7106335b57b098cb400afe9796912a28f9404de0f5d075ac1`
- Версия подтверждена запуском: `postgres (PostgreSQL) 16.16`,
  `compiled by Visual C++ build 1944, 64-bit` (аналогично `initdb`, `pg_dump`,
  `pg_isready`).
- Распаковка: `Expand-Archive`, 95 с; структура архива — корень `pgsql\`
  (`bin`, `lib`, `share`, `include`, `doc`, `pgAdmin 4`, `StackBuilder` +
  license-файлы в корне).

## 2. Лицензии и notices

License-файлы в корне поставки (проверены фактически):

| Файл | Содержание | Нужен ли при бандлинге сервера |
|---|---|---|
| `server_license.txt` | **PostgreSQL License** (BSD/MIT-подобная; «use, copy, modify, and distribute … for any purpose, without fee») — бандлинг в закрытый установщик разрешён | **Да** — обязательный copyright-notice |
| `commandlinetools_3rd_party_licenses.txt` | Сторонние компоненты бинарников: gettext, zstd, **libiconv (LGPL)**, OpenSSL, ICU, LZ4, libxml2/libxslt, zlib | **Да** — включает все notices одним файлом |
| `pgAdmin_license.txt`, `pgAdmin_3rd_party_licenses.txt`, `StackBuilder_3rd_party_licenses.txt` | Лицензии pgAdmin 4 / StackBuilder | Нет — эти компоненты исключаются из минимального бандла (§4) |

Вывод: для поставки только сервера достаточно включить в
`THIRD-PARTY-LICENSES` два файла (`server_license.txt` +
`commandlinetools_3rd_party_licenses.txt`). LGPL-компонент (libiconv)
допустим к бандлингу при сопровождающих notices — статическое/динамическое
включение в непроприетарный продукт разрешено LGPL при сохранении лицензий.
Никаких GPL-компонентов в серверной поставке нет.

## 3. Команды и конфигурация (фактически выполненные)

Все команды — Windows PowerShell, вне репозитория.

### 3.1 initdb (SCRAM, отдельный тестовый datadir)

```powershell
# пароль во временном файле, после initdb удалён
Set-Content pw.txt 'spike-test-password-123' -NoNewline
& pgsql\bin\initdb.exe -D C:\ResearchOS_Spike_PG\pgdata `
  -U researchos -A scram-sha-256 --pwfile=pw.txt -E UTF8 --locale=C
# exit 0, время 7.3 с
```

### 3.2 Конфигурация loopback-only

`researchos.conf` (по дизайн-документу §5.4, урезано до минимума):

```text
listen_addresses = '127.0.0.1'
port = 8790
password_encryption = scram-sha-256
max_connections = 20
shared_buffers = 128MB
log_min_messages = warning
log_connections = off
fsync = on
```

`researchos_hba.conf` (единственные правила — loopback + SCRAM):

```text
host    researchos   researchos   127.0.0.1/32   scram-sha-256
host    all          researchos   127.0.0.1/32   scram-sha-256
```

### 3.3 Запуск / остановка

```powershell
# запуск (stdout/stderr → файл; пайпы не используем — урок D3 из E2.1)
Start-Process pgsql\bin\postgres.exe -ArgumentList
  "-D C:\ResearchOS_Spike_PG\pgdata -c config_file=C:\ResearchOS_Spike_PG\researchos.conf
   -c hba_file=C:\ResearchOS_Spike_PG\researchos_hba.conf" -WindowStyle Hidden
# readiness: pg_isready -h 127.0.0.1 -p 8790 (exit 0)
# штатная остановка:
& pgsql\bin\pg_ctl.exe stop -D ...\pgdata -m fast -w -t 30
```

## 4. Результаты проверок

| # | Проверка | Результат | Доказательство |
|---|---|---|---|
| 1 | Бинарники запускаются без установки | ✅ | `postgres/initdb/pg_dump/pg_isready --version` → 16.16 |
| 2 | `initdb` SCRAM + UTF8 | ✅ | exit 0, 7.3 с; `-A scram-sha-256` применён |
| 3 | Loopback-only биндинг | ✅ | `netstat`: `TCP 127.0.0.1:8790 LISTENING` — только loopback; firewall-промптов нет |
| 4 | Порт из диапазона 8790–8799 | ✅ | сервер слушает 8790 |
| 5 | Подключение с верным паролем | ✅ | `psql … SELECT version()` → `PostgreSQL 16.16`; `current_user = researchos` |
| 6 | Отказ при неверном пароле | ✅ | `FATAL: password authentication failed for user "researchos"` (SCRAM работает) |
| 7 | Создание БД и роли | ✅ | `CREATE DATABASE researchos_spike`; `CREATE ROLE spike_user LOGIN …` |
| 8 | DDL/DML | ✅ | `CREATE TABLE spike …`, `INSERT 0 2`, `SELECT count(*) = 2` |
| 9 | `pg_dump -Fc` | ✅ | exit 0, dump 1597 B, 0.21 с (custom format) |
| 10 | `pg_restore` | ✅ | exit 0, 0.11 с; в восстановленной БД `count(*) = 2` |
| 11 | `pg_ctl stop -m fast` | ✅ | exit 0; первый стоп 1.93 с, финальный 0.25 с; порт освобождён; `pg_isready` → no response; orphan-процессов нет |
| 12 | Повторный запуск (данные целы) | ✅ | после рестарта `count(*) = 2`; лог: `database system is ready to accept connections` |
| 13 | Восстановление после force-kill | ✅ | `taskkill /F` postmaster → следующий старт: `database system was interrupted … not properly shut down; automatic recovery in progress`; при первом крахе — полный replay (`redo starts at 0/1589EF0 … redo done`), при втором — `redo is not required`; готовность через **1.74 с**; данные целы (2 строки) |
| 14 | Alembic-миграции проекта на embedded PG | ✅ | `DATABASE_URL=…@127.0.0.1:8790/researchos_spike` → `alembic upgrade head` exit 0; `alembic current` → `0010_visual_assets (head)`; 12 таблиц в public |

Итог: **все 14 проверок пройдены**. Дизайн-документ `embedded_postgresql_design.md`
подтверждён на реальных бинарниках; блокеров для E2.3 не обнаружено.

## 5. Размеры и время

### 5.1 Размеры

| Артефакт | Размер |
|---|---|
| zip-архив поставки | 360.5 МБ (378 063 326 B) |
| Полная распаковка | **932 МБ** |
| из них `pgAdmin 4` | 778.8 МБ (GUI — нам не нужен) |
| `bin` (44 .exe + DLL) | 73.4 МБ (из них ICU ~31.8 МБ, wx*-DLL ~13.6 МБ для pgAdmin) |
| `lib` | 26.8 МБ |
| `share` | 24.0 МБ |
| `include` + `doc` | 28.5 МБ (нужны только для сборки расширений) |
| **Минимальный серверный бандл** (bin без wx/pgAdmin-компонентов + lib + share + license-файлы) | **≈ 110 МБ unpacked** |
| `pgdata` после initdb + минимального использования | 70.8 МБ |

Оценка в дизайн-документе («+120–180 МБ unpacked») подтверждается для
**минимального** бандла; полная поставка EDB в 932 МБ непригодна как есть —
обязательна фильтрация (`pgAdmin 4`, `StackBuilder`, `doc`, `include`,
`wx*.dll`, `ecpg*`). После NSIS/LZMA-сжатия реальный вклад в установщик
оценивается в ~40–60 МБ (подлежит замеру в E2.4).

### 5.2 Время (эта машина: Ryzen 5 7430, NVMe, Windows)

| Операция | Время |
|---|---|
| Скачивание zip (~360 МБ) | ~9 мин (зависит от канала; в CI — кешировать) |
| `Expand-Archive` (полная распаковка) | 95 с (минимальный бандл распаковывать напрямую из zip, быстрее) |
| `initdb` (первая инициализация datadir) | **7.3 с** |
| Старт сервера (обычный) | < 1 с до `pg_isready` OK |
| Старт после force-kill (WAL recovery) | **1.74 с** |
| `pg_ctl stop -m fast` | 0.25–1.93 с |
| `pg_dump -Fc` / `pg_restore` (крошечная БД) | 0.21 с / 0.11 с |

Первый запуск приложения (initdb + bootstrap + старт) укладывается в
критерий приёмки «< 60 с» с многократным запасом.

## 6. Проблемы и рекомендации для E2.3

1. **Цитирование аргументов в PowerShell/спавне.** Первая попытка запуска
   провалилась из-за экранирования кавычек (`` `" ``) в `Start-Process
   -ArgumentList`: postgres получал искажённый `-c config_file=` и молча
   выходил. В Rust `std::process::Command` аргументы передаются массивом —
   проблемы нет; в PowerShell-скриптах использовать нецитируемые аргументы
   (пути без пробелов) или `--%`. Зафиксировать в E2.3 как тест-кейс.
2. **Логирование postgres.** `-l <файл>` в одном запуске не создал лог;
   надёжный паттерн (проверен дважды) — редирект stdout/stderr процесса в
   файл (`-RedirectStandardError`/pipe-to-file) + поллинг `pg_isready`.
   Пайпы не использовать (урок D3 из E2.1). Для E2.3: spawn с file-редиректом
   в `%LOCALAPPDATA%\ResearchOS\logs\postgres.log`.
3. **Чужие postgres-процессы на машине.** На тестовой машине обнаружены
   6 postgres-процессов сторонней установки PostgreSQL с недоступной
   командной строкой. Orphan guard и crash-детект **обязаны** сверять PID из
   собственного lock-файла с путём бинарника (`QueryFullProcessImageName`),
   а не искать процессы по имени — иначе чужой PG будет ложно «добит».
4. **Минимальный бандл.** В CI-сборке распаковывать zip с фильтрацией:
   исключить `pgAdmin 4\`, `StackBuilder\`, `doc\`, `include\`, `bin\wx*.dll`,
   `bin\pgAdmin*`, `bin\*ecpg*`; сохранить `server_license.txt` и
   `commandlinetools_3rd_party_licenses.txt` (→ `THIRD-PARTY-LICENSES`).
5. **VC++ runtime.** Бинарники собраны MSVC (build 1944) и запустились здесь,
   но эта машина не «чистая». Проверить на clean Windows 11 VM в E2.4; при
   отсутствии runtime — бандлить официальный `vc_redist.x64.exe` (тихий
   `/quiet /norestart`, без admin не всегда возможен) или DLL-sets.
6. **`hba_file` должен существовать до старта.** `-c hba_file=<путь>` на
   несуществующий файл роняет старт без внятного сообщения в файл-логе —
   супервайзер должен писать `researchos_hba.conf` до spawn и валидировать
   шаги boot-экрана отдельно.
7. **Alembic через env-инъекцию подтверждён.** `DATABASE_URL` из env
   перекрывает `.env` (pydantic-settings), `alembic upgrade head` на
   embedded PG 16.16 прошёл полностью (`0010_visual_assets (head)`) —
   план `--migrate` режим frozen sidecar (design §8.1) технически валиден.
   В PowerShell INFO-логи alembic пишутся в stderr и прерывают pipeline при
   `$ErrorActionPreference='Stop'` — в Rust-супервайзере не проблема, но в
   smoke-скриптах читать stderr сразу.
8. **initdb `--locale=C`** работает и не создаёт проблем с UTF8-данными
   (кириллица в DML не тестировалась здесь — добавить в E2.4, т.к. UI и
   переводы на русском; при необходимости сменить на `--locale=Russian`
   или `--no-locale`).
9. **Порты:** диапазон 8790–8799 свободен и не конфликтует ни с backend
   (8765–8774), ни с сторонним PostgreSQL (тот держал 8791 на этой машине —
   select-first-free отработал бы корректно).
10. **Размеры design-документа:** обновить оценку «+120–180 МБ» на
    «≈110 МБ minimal unpacked / zip 360 МБ» после замеров NSIS в E2.4.

## 7. Итог

Autonomous поставка PostgreSQL 16.16 (EDB binaries zip) для Windows
**подтверждена**: все проверки дизайн-документа (§5–§9) воспроизведены на
реальных бинарниках — initdb/SCRAM, loopback-only, порт 8790, создание БД и
роли, `pg_dump -Fc`/restore, `pg_ctl stop -m fast`, повторный запуск,
crash recovery после force-kill с сохранностью данных, применение миграций
проекта 0001–0010. Лицензионная поставка чиста (PostgreSQL License +
third-party notices, без GPL). Блокеров для E2.3 (PgSupervisor) нет;
10 практических рекомендаций зафиксированы выше.

---

*Изменения в репозитории: только новый документ
`docs/postgresql_packaging_spike.md`. Все артефакты эксперимента — в
`C:\ResearchOS_Spike_PG` (вне репозитория); тестовые БД `researchos_spike` /
`researchos_spike_restore` существуют только внутри spike-datadir. Код,
зависимости, `.env`, миграции и существующие БД не тронуты; commit/push не
выполнялись.*