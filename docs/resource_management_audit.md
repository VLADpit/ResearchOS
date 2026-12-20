# ResearchOS — E3.0 Resource Consumption Audit (RAM)

> **Дата:** 19.12.2026. **Режим:** только аудит; код, `.env`, конфигурация и Docker не изменялись.
>
> **Легенда меток:**
> - **[NEW 2026-12-19]** — измерение/проверка, выполненные в этом аудите (PowerShell на машине пользователя, 11.9 GB visible RAM).
> - **[HIST T2]** — исторические замеры из T2-sandbox `C:\Users\vladp\.researchos-spike\t2\` и `docs/translation_quality_validation.md`.
> - **[HIST T3]** — исторические замеры из `docs/translation_local_provider_t3.md`.
> - **[CODE]** — факт, подтверждённый чтением кода/конфигурации (не измерение RAM).
> - **[ОЦЕНКА]** — расчётное ожидание, не измерение; помечено явно.

---

## 1. Состояние системы на момент аудита

**[NEW 2026-12-19]** Общие замеры:

| Метрика | Значение |
|---|---|
| Visible RAM (TotalVisibleMemorySize) | **11.9 GB** |
| Free RAM (FreePhysicalMemory) | **3.85 GB** |

**Ключевой факт [NEW]: стек ResearchOS в момент аудита не запущен.**
- Нет процесса Tauri-приложения (`researchos-desktop` / `com.researchos.desktop`).
- Нет backend-процесса (`uvicorn` / `researchos-backend.exe`).
- Нет embedded PostgreSQL: порты 8790–8799 (диапазон PgSupervisor, **[CODE]** `frontend/src-tauri/src/pg_supervisor.rs`) свободны.
- Нет `llama-server.exe` / `llama-cli` — модель не загружалась (по условию задачи).

Следствие: **live-измерения idle/peak RSS backend, Tauri/WebView2, workers и llama-server в этом прогоне получить невозможно** без запуска приложения и БД, что запрещено ограничениями (нельзя запускать Docker — dev-БД на 5432 отсутствует; нельзя запускать/закрывать пользовательские приложения). Для этих компонентов ниже зафиксировано «не измерено» и поставлены задачи в план E3.1–E3.4. Подменяемые оценки не приводятся.

## 2. Лишние / сторонние процессы и соединения

**[NEW 2026-12-19]** При запущенной системе обнаружены процессы, которые **НЕ принадлежат ResearchOS** (аудит их зафиксировал, но не трогал):

| Процесс | Кол-во | Суммарный WorkingSet | Принадлежность |
|---|---|---|---|
| `postgres.exe` (служба «PostgreSQL», pg_ctl runservice, порт 5433) | 6 (1 postmaster + 5 дочерних) | **≈ 14.7 MB** (2.2–2.8 MB/процесс; Private ≈ 26 MB) | **КОМПАС-3D v24** (`C:\Program Files\ASCON\KOMPAS-3D v24\...`), автозапуск (StartMode=Auto) |
| `msedgewebview2.exe` | 6 | **≈ 53 MB** | родитель — `SearchHost.exe` (Windows Search/Cortana), user-data-dir `MicrosoftWindows.Client.CBS...`; **не** ResearchOS |

Выводы:
- **[NEW]** Посторонних процессов ResearchOS (сирот backend/pg/llama) не обнаружено; порты backend (8765–8774) и PG (8790–8799) свободны — ни одного слушателя в `netstat`.
- **[NEW]** Служебный PostgreSQL КОМПАС-3D потребляет ~15 MB RSS + private memory постоянно (автозапуск). Это не ResearchOS, но он входит в бюджет 16 GB машины. Решение о его остановке — за пользователем (по условию аудита не тронут).
- **[NEW]** WebView2-процессы SearchHost (~53 MB) — системные; актуально, что при запуске ResearchOS к ним добавится собственный набор WebView2 (см. §5).

## 3. Таблица потребления RAM по компонентам

| Компонент | Idle RSS | Peak RSS | Процессы | Условия / источник |
|---|---|---|---|---|
| **Tauri/WebView2 shell** | не измерено | не измерено | ожидаемо 1 host + N WebView2 (**[ОЦЕНКА]**, по образцу Chromium) | **[NEW]** приложение не запущено; live-замер → E3.2 |
| **FastAPI/backend (uvicorn / PyInstaller sidecar)** | не измерено | не измерено | 1 процесс (sidecar) | **[NEW]** не запущен (нет БД без Docker); live-замер → E3.1 |
| **Embedded PostgreSQL 16** | не измерено (live) | не измерено (live) | 1 postmaster + до `max_connections=20` backends (**[CODE]** `pg_supervisor.rs`) | Параметры: `shared_buffers=128MB`, `max_connections=20`, `fsync=on`, loopback-only SCRAM, порты 8790–8799 (**[CODE]**). Live-замер → E3.2 |
| **Document extraction worker** | не измерено | не измерено | в процессе backend-процесса (async, не отдельный процесс, **[CODE]** `main.py`) | **[CODE]** `WORKER_ENABLED=true`, concurrency=2, poll=5s (`.env`) → E3.3 |
| **Visual extraction worker** | не измерено | не измерено | в backend-процессе (**[CODE]**) | **[CODE]** default `enabled=False`, concurrency=1, poll=5s (`core/config.py`); в `.env` не задан → выключен → E3.3 |
| **Translation worker** | n/a | n/a | в backend-процессе (**[CODE]**) | **[CODE]** `TRANSLATION_WORKER_ENABLED=false` (`.env`) → выключен |
| **llama-server + Qwen3-1.7B Q8_0** | **не зафиксирован отдельно для llama-server** (T3 gate не дошёл до запуска) | **6,265–6,334 MB** (**[HIST T2]**, llama-cli b13467, 3 gate-фрагмента; `t2_summary.json`: peak_rss_mb=6334.0) | 1 процесс (llama-cli/llama-server) | **[HIST T2]** RSS **включает mmap'd страницы весов** (1.83 GB файл); private commit ~2–2.5 GB — **[ОЦЕНКА]** T2, точно не измерялся. Модель в этом аудите НЕ загружалась |

Дополнительные **[HIST T2]** замеры моделей-кандидатов (контекст бюджета; 11.9–12.5 GB visible RAM, CPU-only):

| Модель / рантайм | RSS после load | Peak RSS | Примечание |
|---|---|---|---|
| Qwen3-1.7B bf16 (transformers, torch CPU) | 349 MB | **3,378 MB** | T2; private commit точно не измерялся |
| MADLAD-400-3B bf16 (transformers) | 1,006 MB | **5,183 MB** (T2) / 5,207 MB (T1-D) | private commit **~9.8 GB** (**[HIST T2]**) |
| Qwen3-1.7B GGUF Q4_K_M (llama-cli) | — | 6,285 MB | speed-выгоды над Q8_0 не обнаружено (**[HIST T2]**) |
| Qwen3-1.7B GGUF Q8_0 (llama-cli) | — | 6,265–6,334 MB | веса 1.83 GB, RSS с mmap |

**[HIST T3]:** RAM-gate llama-server: **FAILED — 3.75 GB free из 11.9 GB** при пороге ≥ 8 GB для Q8_0. Текущий замер **[NEW]** 3.85 GB free — ситуация не изменилась.

## 4. Проверки из ТЗ

### 4.1 ML-зависимости при обычном старте
- **[CODE]** В `src/` нет импортов `torch`/`transformers`/llama-библиотек; единственный «llama» — строковая константа сборки в `documents/translation/providers/local_llama.py`.
- **[CODE]** Sidecar `_internal` содержит только `PIL`, `pypdfium2`, `pypdfium2_raw` из «тяжёлых» нативных зависимостей (+ asyncpg, cryptography и пр.) — **torch/transformers в сборку не попали**.
- **[CODE]** llama-server спавнится лениво: только при `LOCAL_TRANSLATION_ENABLED=true` (default `false`) и первом запросе перевода; живёт до shutdown приложения (`LocalModelServerManager`).
- Вывод: **обычный старт ML-модель не загружает**. Вклад natives'ов (pypdfium2/pillow) при импорте visuals-модуля — **[ОЦЕНКА]** мал, проверить в E3.1.

### 4.2 Одновременное выполнение тяжёлых задач
- **[CODE]** Максимальный параллельный профиль при текущих настройках: document worker ×2 + visual worker ×1 (если включить) + llama-server ×1 (если включить локальный перевод) — до 3 тяжёлых consumers в backend-процессе + отдельный llama-server.
- Пиковый бюджет (**[ОЦЕНКА]** на основе **[HIST T2]**): llama-server Q8_0 resident ~1.8–2.5 GB private (RSS до ~6.3 GB с mmap) + backend с 2×PDF-extraction и рендером страниц pypdfium2 (peak не измерен) + PG shared_buffers 128 MB на машине, где уже занято ~8 GB (free 3.85 GB **[NEW]**) → **высокий риск OOM/swap при совпадении задач**. Точные peak-цифры → E3.3/E3.5.
- **[HIST T2]** фиксировал, что MADLAD-прогон опускал sys available до 969 MB (`t2_summary.json: sys_avail_min_mb`) — машина уже работала на грани.

### 4.3 Удержание больших объектов и Blob URL
- **[CODE]** `frontend/src/hooks/useVisuals.ts` (`useVisualAssetUrl`): `URL.createObjectURL` создаётся на загрузку asset-блоба и **корректно отзывается** в cleanup эффекта (`URL.revokeObjectURL`, строка 116), гонки закрыты `cancelled`-флагом и `AbortController`. Утечка Blob URL по code review **не найдена**; поведение закреплено тестами (`VisualAssets.test.tsx` с моками create/revoke).
- **[CODE]** llama-server удерживает загруженную модель до shutdown приложения (by design, «stays alive»), idle-eviction отсутствует — см. рекомендации.
- **[CODE]** `engine.dispose()` вызывается при shutdown backend (`core/database.py`) — пул соединений освобождается.

### 4.4 Текущие параметры PostgreSQL и workers
- **[CODE]** Embedded PG (`pg_supervisor.rs::build_server_conf`): `listen_addresses='127.0.0.1'`, `max_connections=20`, `shared_buffers=128MB`, `fsync=on`, `log_min_messages=warning`, SCRAM loopback-only; порты 8790–8799.
- **[CODE]** Backend pool (`core/database.py`): единственный module-level `AsyncEngine`, **явные параметры пула не заданы** — дефолты SQLAlchemy 2.0/asyncpg (QueuePool: pool_size=5, max_overflow=10 → до 15 соединений). Фактическое число соединений не измерялось → E3.2.
- **[CODE]** `.env` (dev): `WORKER_ENABLED=true`, poll 5s, **`WORKER_MAX_CONCURRENCY=2`**, lease 60s, attempts 3, drain 30s; `TRANSLATION_WORKER_ENABLED=false`; visual worker не задан → default `enabled=false`, concurrency=1.
- **[CODE]** llama-server argv (`local_llama.py::_server_args`): `-c 4096` (context), `-np 1`, `--no-webui`, greedy (temp 0, seed pinned), loopback-only. KV-cache при ctx 4096 для 1.7B модели умеренная (**[ОЦЕНКА]**, не измерялась; T2 использовал `llama-cli -n 512`).

## 5. Основные источники расхода (сводно)

1. **llama-server Qwen3 Q8_0** — доминирующий компонент: **[HIST T2]** RSS 6.3 GB с mmap; resident-ядро ориентировочно 1.8–2.5 GB (**[ОЦЕНКА]**). На машине с 3.85 GB free — критично.
2. **Совмещение heavy-задач** (2×PDF extraction + visual + перевод) в одном backend-процессе — **[ОЦЕНКА]**, требует замеров E3.3.
3. **WebView2-набор Tauri** — по опыту Chromium multi-process (host + GPU + network + renderer + utility); точных чисел ResearchOS нет (**[ОЦЕНКА]**; сторонний WebView2-набор SearchHost ~53 MB **[NEW]** — реперная нижняя точка).
4. **PostgreSQL**: shared_buffers 128 MB + per-backend память; до 20 backends — **[ОЦЕНКА]** верха.
5. Сторонние постоянные потребители: PostgreSQL КОМПАС-3D (~15 MB + private) **[NEW]**, WebView2 SearchHost (~53 MB) **[NEW]**.

## 6. Потенциальные утечки / риски

| # | Наблюдение | Статус |
|---|---|---|
| 1 | Blob URL | **Не найдено** — revoke реализован корректно (**[CODE]**) |
| 2 | llama-server без idle-таймаута: после первого перевода модель остаётся resident до выхода приложения | By design, но это ~2–2.5 GB resident-памяти (**[ОЦЕНКА]**); риск при длинных сессиях без переводов |
| 3 | RSS GGUF в T2 включает mmap-страницы весов — это **не утечка**, а feature mmap; реальное давление — private commit | **[HIST T2]**, footnote `translation_quality_validation.md` §2.3 |
| 4 | Неявные дефолты SQLAlchemy pool (до 15 соединений) + `max_connections=20`: при пиках клиентов PG может отказать в соединениях; память backends растёт | **[CODE]**, поведение не измерялось → E3.2 |
| 5 | `echo=_settings.debug` — в DEBUG backend логирует SQL; на RAM-профиль влияет минимально (**[ОЦЕНКА]**) | **[CODE]** |
| 6 | Сироты процессов: PgSupervisor имеет orphan-guard/lock-file и stale-pid логику (**[CODE]**); сирот в системе сейчас нет (**[NEW]**) | Контролируемо |
| 7 | Сторонний PostgreSQL (КОМПАС-3D, Auto-start) — постоянный расход вне контроля ResearchOS | **[NEW]**, вне скоупа кода |

## 7. Рекомендации (ожидаемый эффект — **[ОЦЕНКА]**, подтверждение после замеров E3.1–E3.5)

1. **Сначала измерить, потом оптимизировать.** Для backend/Tauri/workers нет ни одного live-замера; правки конфигурации сейчас — вслепую. → E3.1–E3.3.
2. **Idle-выключение llama-server** (stop после N минут без запросов; повторный lazy-spawn менеджером уже поддержан). Ожидаемый эффект: освобождение ~1.8–2.5 GB private после простоя (**[ОЦЕНКА]** от **[HIST T2]**). Требует изменения кода → таскт после одобрения.
3. **RAM-gate перед спавном llama-server** (по образцу T3: `FreePhysicalMemory ≥ порог`): не запускать модель при < ~8 GB free. Ожидаемый эффект: предотвращение OOM на 16 GB машинах. Реализация — после E3.4.
4. **Явные параметры пула SQLAlchemy** (напр. `pool_size=5, max_overflow=5`) вместо дефолтов. Эффект: детерминированный верх соединений/памяти PG-клиента (**[ОЦЕНКА]** малый). → таскт после E3.2.
5. **Не переходить на Q4_K_M ради экономии RAM**: **[HIST T2]** — peak RSS идентичен (6,285 vs 6,334 MB), speed-выгоды в шуме. Экономия только через idle-выключение (п.2).
6. **Задокументировать бюджет 16 GB** фактическими числами после E3.5 (сейчас в `desktop_productization_design.md` только qualitative «memory pressure»).

## 8. План E3.1–E3.5

| Этап | Содержание | Критерий готовности |
|---|---|---|
| **E3.1** | Live-замер backend: idle RSS PyInstaller-sidecar и uvicorn-dev (psutil polling), import-профиль старта (вклад pypdfium2/PIL) | idle RSS зафиксирован; startup-импорты с MB-вкладом |
| **E3.2** | Замер Tauri shell + embedded PG: процессы/WebView2, RSS postmaster и backends под нагрузкой API, фактические соединения пула | карта процессов desktop-приложения idle + под запросами |
| **E3.3** | Peak RSS workers на репрезентативном PDF-корпусе: extraction (concurrency 1/2) и visual (concurrency 1), sweep DPI/limits из `engine_params` | peak RSS per document; подтверждение дефолтов concurrency |
| **E3.4** | llama-server resident-профиль (продолжение T3; требует загрузки модели — вне текущего аудита): RSS after load, per-segment peak, private commit, поведение при `-c 4096` | resident vs peak llama-server; пороги для RAM-gate |
| **E3.5** | Интеграционный прогон: одновременные тяжёлые задачи (extraction ×2 + visual ×1 + перевод) на 16 GB машине; итоговый бюджет и обновление `desktop_productization_design.md` | бюджет-таблица на измеренных данных; gate-пороги в docs |

## 9. Что было и не было выполнено в этом аудите

- Выполнено: **[NEW]** замеры состояния системы и процессов; **[HIST T2]/[HIST T3]** выжимка из отчётов и `t2_summary.json`; **[CODE]**-верификация параметров и паттернов (llama-server lifecycle, Blob URL, pool, worker-конфиги).
- Не выполнено (по ограничениям): запуск ResearchOS/Docker, загрузка Qwen3, остановка сторонних приложений, изменение кода/конфигурации, commit/push.
- Строки «не измерено» в §3 — честный пробел, закрытие — E3.1–E3.4; оценок вместо измерений в документе нет.