# Task 07.3-A — Research Workspace Repository Audit

Audit-only отчёт. Дата: 2026-12-16. Состояние: ветка `main`, HEAD `08b2394`
("Research Reader, Open Access Acquisition & Processing UX"), рабочее дерево
чистое (0 изменённых файлов, 0 stash). Код, миграции, тесты и документация в
ходе аудита не изменялись.

## 1. Реальное текущее состояние реализации

### Backend (Python 3.12, FastAPI, SQLAlchemy 2 async, PostgreSQL, Alembic)

| Область | Файлы | Факт |
|---|---|---|
| Papers | `src/researchos/papers/models.py`, `dto.py`, `repository.py`, `service.py`, `router.py`, `schemas.py` | `Paper` (source+external_id unique, JSONB authors/raw_metadata); поиск через OpenAlex, локальная библиотека с пагинацией; `raw_metadata` никогда не публикуется. |
| Providers | `src/researchos/providers/base.py`, `openalex.py`, `schemas.py` | Provider-независимый контракт; нормализация в `InternalPaperDTO`. |
| Documents | `src/researchos/documents/models.py`, `repository.py`, `service.py`, `router.py`, `schemas.py` | Загрузка PDF (signature-validated, 50 МиБ), content-addressed storage, дедупликация `(paper_id, sha256)`, reprocess failed → pending. |
| Storage | `src/researchos/documents/storage/base.py`, `local.py` | `StorageAdapter` (ABC), `LocalStorageAdapter`; ключ `sha256/<xx>/<digest>.pdf`; атомарная публикация, checksum-верификация. **Суффикс `.pdf` зашит в шаблон ключа.** Удаления файлов нет нигде. |
| Extraction | `src/researchos/documents/extraction/*` | `PdfExtractor` Protocol + `PypdfExtractor`: только текст страниц и метаданные PDF. Изображений, рисунков, таблиц, векторной графики не извлекается. |
| Processing | `src/researchos/documents/processing/service.py`, `worker.py`, `exceptions.py` | Фазовый пайплайн claim → extract → persist → structure → complete; token-guarded запись, lease + recovery, retry по `RETRYABLE_ERROR_CODES`, manual requeue. |
| Structuring | `src/researchos/documents/structuring/*` | Append-only `StructuredExtraction`; `HeuristicSegmenter` v0.1.0 (`heuristics/segmenter.py` + heading_detector/paragraph_splitter/section_classifier); provenance-контракт `SourceSpan` ([start,end) code points, без пересечения страниц); детерминированная сериализация schema_version=1. |
| Translation | `src/researchos/documents/translation/*` | Реализован полностью: `translation_runs` + `translated_segments`, worker, OpenAI-compatible provider, router, schemas. |
| Open Access | `src/researchos/documents/openaccess/*` | Discovery кандидатов из raw_metadata, безопасный download с origin/source_url provenance. |
| Core/API | `src/researchos/core/config.py`, `database.py`, `main.py`, `api/deps.py`, `api/errors.py` | Settings (worker/translation worker flags), lifespan с обоими воркерами, `/api/v1` роутеры, единый error handler. |

### Схема PostgreSQL (Alembic `alembic/versions/0001…0007`)

Таблицы: `papers` (0001), `documents` + `extraction_results` (0002),
`processing_token` (0003), `lease_expires_at` (0004),
`structured_extractions` (0005, append-only с dedupe-констрейнтом
`(source_extraction_id, structurer_name, structurer_version, input_sha256)`),
`translation_runs` + `translated_segments` (0006),
`processing_stage`/`stage_started_at`/`origin`/`source_url` (0007).
Все FK — `ON DELETE RESTRICT`. Revision ID ≤ 32 символов (VARCHAR(32) в
`alembic_version`) — это ограничение нужно сохранять в новых миграциях.

### Frontend (React 19, TS, Vite 7, TanStack Query 5, react-router 7, vitest)

- Роуты (`frontend/src/App.tsx`): `/` (LibraryPage), `/search`,
  `/papers/:paperId`, `/papers/:paperId/documents/:documentId/reader`.
- `api/client.ts` — единый клиент, origin из `VITE_API_BASE_URL`, в
  packaged Tauri — `http://127.0.0.1:8000`; стабильные русские сообщения ошибок.
- `features/reader/readerModel.ts` + `ReaderPage.tsx` + `hooks/useReader.ts` —
  TOC, режимы original/translation/parallel, сопоставление сегментов по
  `(section_id, kind, paragraph_index)`, provenance «с. N», позиция чтения в
  **sessionStorage** (`researchos:reader:position:<docId>`) — не персистентна.
- `types/api.ts` — 1:1 зеркала Pydantic-схем; `api/documents.ts`,
  `api/translations.ts`, `api/openaccess.ts`, `api/papers.ts`.
- Library/Search/PaperDetail — только bibliographic данные и пайплайн
  документов. **Механизмов «избранное/статус/теги/заметки/коллекции» нет нигде.**

### Desktop (Tauri 2)

`frontend/src-tauri/`: минимальная оболочка (`lib.rs` — без plugins/commands),
backend **не упакован** (отдельный локальный процесс), CSP
`img-src 'self' data:` и `connect-src 'self' http://127.0.0.1:8000`
(важно для будущих изображений: `img-src` не покрывает backend-origin).
Vite dev: `127.0.0.1:5173`, strictPort, proxy `/api` → backend.

### Segmentation benchmark

`benchmarks/segmentation/`: корпус 12 документов (8 real + 4 synth),
`gold_schema.py` (GoldDocument/GoldHeading/ManifestEntry/BenchmarkReport),
gold — **draft-волна, `adjudicated: false`, ручная лицензионная верификация
real-документов не выполнена**. Метрики (`metrics.py`), отчёт (`report.py`),
CLI runner (`scripts/run_segmentation_benchmark.py`) — **не реализованы**
(задачи 05.13.4–05.13.6). Real-страницы — нормализованные логические
экстракции JATS, не побайтовые PDF-тексты.
## 2. Что можно переиспользовать без изменений

1. **Append-only artifact pattern** (`ExtractionResult`,
   `StructuredExtraction`): новая строка на каждый прогон, dedupe по
   `(source_id, name, version, input_sha256)`, RESTRICT FK. Это готовый
   прототип для visual artifacts.
2. **Worker pattern** (claim/lease/renew/recovery/requeue, token-guarded
   writes) — для любого будущего image-extraction worker.
3. **Content-addressed storage** для самого PDF: объект неизменяем
   (`save` бросает `ChecksumMismatchError` вместо перезаписи) — `sha256`
   документа является надёжным «номером версии PDF».
4. **SourceSpan / serialization / provenance helpers** — контракт offsets
   уже переиспользован переводом и benchmark'ом.
5. **API-конвенции**: `/api/v1`, page/per_page (1..100), `available`-envelopes,
   thin routers, service-owned transactions, `ApiError` на фронте.
6. **TanStack Query-хуки и опрос статусов** (useReader) — шаблон для
   library-state мутаций и polling визуальных артефактов.
7. **Benchmark-инфраструктура** (корпус, gold-схемы, валидаторы) — основа для
   измерения качества сегментатора; доработке подлежат только runner/metrics.

## 3. Существующие vs необходимые новые сущности

Уже существуют: `Paper`, `Document`, `ExtractionResult`,
`StructuredExtraction`, `TranslationRun`, `TranslatedSegment`.

Новых сущностей среди существующих нет — потребуются (предложение):

- `paper_library_state` — избранное, статус чтения, позиция чтения;
- `tags` + `paper_tags` — теги (N:M);
- `collections` + `collection_items` — коллекции (N:M);
- `notes` — заметки пользователя (к paper или к документу; опционально
  привязка к `(structured_extraction_id, paragraph)`);
- `reading_history` — опционально (если история ≠ last-opened в state);
- `visual_artifacts` (+ хранимые image-объекты) — см. §5.

Пользовательских/аккаунтных сущностей нет; система локальная и
однопользовательская.

## 4. Предлагаемая модель пользовательских данных

Ключевое требование: **не смешивать с библиографическими метаданными
провайдера**. `papers` остаётся неизменяемой таблицей-источником фактов
провайдера (нормализованные поля + `raw_metadata`). Пользовательские данные
живут в отдельных таблицах с FK на `papers.id`; каскад разрешён только
внутри пользовательских сущностей, никогда на papers:

```text
paper_library_state
  paper_id        INT PK FK→papers.id (RESTRICT)
  is_favorite     BOOL default false
  read_status     VARCHAR(16) CHECK IN ('unread','in_progress','read')
                  default 'unread'
  reading_position JSONB default '{}'   -- {page_number, scroll_offset,
                  structured_extraction_id} — позиция в координатах
                  артефакта, а не пикселей
  first_read_at / last_opened_at TIMESTAMPTZ
  created_at / updated_at

tags(id PK, name VARCHAR(64) UNIQUE normalized, created_at)
paper_tags(paper_id FK, tag_id FK, PRIMARY KEY (paper_id, tag_id))
collections(id PK, name VARCHAR(255), description TEXT NULL, created_at,
            updated_at)
collection_items(collection_id FK, paper_id FK, added_at,
                 PRIMARY KEY (collection_id, paper_id))
notes(id PK, paper_id FK→papers.id RESTRICT,
      document_id FK NULL, structured_extraction_id FK NULL,
      paragraph_ref JSONB NULL, body TEXT, created_at, updated_at)
```

Обоснование связки с Paper: пользовательский слой всегда ссылается на
`papers.id`, а не копирует метаданные; обновление провайдерской записи не
затрагивает пользовательские данные; `raw_metadata` остаётся закрытым.
`reading_position` привязывается к `structured_extraction_id` артефакта —
при смене версии сегментации позиция деградирует осознанно (по
странице/секции), что честнее пиксельного скролла.

Решение на согласование: вводить ли `users`-таблицу сейчас (over-engineering
для локальной системы) или оставить одно-пользовательскую модель без
owner-колонки.
## 5. Визуальные артефакты: модель и provenance

Ключевой инвариант: **артефакт привязан к конкретной версии extraction**, по
аналогии с `StructuredExtraction`:

```text
visual_artifacts
  id                   INT PK
  source_extraction_id INT FK→extraction_results.id (RESTRICT)
  -- document_id не храним: достижим через extraction_results.document_id
  -- (тот же приём, что в structured_extractions)
  extractor_name       VARCHAR(64)     -- напр. "pypdf-image" / "render-region"
  extractor_version    VARCHAR(64)
  kind                 VARCHAR(16) CHECK IN ('raster','vector_region','table')
  page_number          INT
  bbox                 JSONB           -- [x0,y0,x1,y1] в PDF points
  source_sha256        CHAR(64)        -- sha256 изображения/региона
  storage_key          VARCHAR(512)
  provenance           JSONB           -- {page_number, spans?, caption_span?}
  created_at
  UNIQUE (source_extraction_id, extractor_name, extractor_version,
          page_number, source_sha256, bbox)  -- dedupe, как у structuring
```

Как не уничтожать старые артефакты при повторной обработке:

1. Повторная обработка всегда создаёт **новый** `ExtractionResult`
   (append-only уже гарантировано репозиторием).
2. Visual artifacts ссылаются на старый `extraction_id`; строки старых
   extraction никогда не удаляются (RESTRICT).
3. Изображения складываются в тот же content-addressed storage — объект
   неизменяем по построению; ключ выводится из sha256 контента.
4. «Актуальные» артефакты вычисляются выбором по последнему successful
   extraction (как latest structured extraction), без флага `is_current`.

Ограничение: `STORAGE_KEY_TEMPLATE` жёстко содержит `.pdf`. Для изображений
нужно либо параметризовать шаблон суффиксом (расширение контракта
`StorageAdapter` — требует согласования), либо добавить отдельный
`ImageStorageAdapter`. Это архитектурное решение, не деталь реализации.

Provenance-контракт для картинок отличается от текстового: offsets в текст
неприменимы. Проваенанс — `page_number + bbox` (в PDF points) + sha256
региона + (опционально) ссылка на caption-span внутри структурированного
артефакта по стабильным координатам `section_id / paragraph_index`.

## 6. Предлагаемые API endpoints и DTO

Пользовательская библиотека (новый модуль `workspace/` или `library/`;
именование — предмет согласования):

```text
GET    /api/v1/library                       -- papers + library state
                                                (favorite/status/tags), фильтры
GET    /api/v1/papers/{id}/library-state     -- state или дефолт
PATCH  /api/v1/papers/{id}/library-state     -- favorite / read_status
PUT    /api/v1/papers/{id}/reading-position
GET/POST /api/v1/papers/{id}/notes ; PATCH/DELETE /notes/{id}
GET/POST /api/v1/collections ; POST /collections/{id}/items ;
DELETE /collections/{id}/items/{paper_id}
GET/POST /api/v1/tags ; PUT/DELETE /papers/{id}/tags/{name}
```

Визуальные артефакты (в границах documents-модуля):

```text
POST /api/v1/documents/{doc_id}/extractions/{ext_id}/extract-visuals
     -- запуск извлечения (worker/async), 202
GET  /api/v1/documents/{doc_id}/visual-artifacts
## 7. План миграций и обратная совместимость

- Только аддитивные миграции: `0008_create_library_state`,
  `0009_create_tags_and_collections`, `0010_create_notes`,
  `0011_create_visual_artifacts` (номера по фактическому порядку работ).
- Revision ID ≤ 32 символов; полные `downgrade()`; индексы под фильтры
  (`is_favorite`, `read_status`, `last_opened_at`).
- Не менять существующие таблицы/колонки и констрейнты; не добавлять
  колонок в `papers` (см. §4 — пользовательское отдельно).
- Никаких бэкфиллов: новая функциональность просто отсутствует у старых
  записей, API отдаёт дефолты (unread/unfavorite), как уже сделано для
  `processing_stage IS NULL`.
- Проверка по AGENTS.md: `uv run alembic upgrade head` + `alembic current`;
  `tests/test_alembic_revisions.py` уже существует — новые ревизии должны
  проходить его.

## 8. План обработки изображений, векторной графики и таблиц

Текущий факт: `PypdfExtractor` извлекает только текст; предупреждение
`PAGE_NO_TEXT` уже фиксирует image-only страницы, но сами изображения не
доступны.

- **Растровые изображения**: `pypdf` умеет перечислять embedded images
  (`page.images`, XObject) — извлечение без новых зависимостей возможно для
  встроенных растров; provenance: page + xobject name + decoded sha256;
  ограничение — нет bbox без работы с content stream.
- **Регионы-рендеры (рисунки/схемы/векторная графика)**: надёжный путь —
  растеризация области страницы в PNG (PyMuPDF/fitz или pdfium). Это новая
  тяжёлая зависимость — требует явного одобрения (AGENTS.md §11). Без неё
  векторную графику извлекать нечем.
- **Таблицы**: pypdf таблиц не отдаёт. Лёгкий первый шаг — эвристика «строка
  `Table N` / `Таблица N` как якорь» + текстовый span таблицы (без
  зависимостей); полноценное извлечение структуры таблицы потребует
  отдельной зависимости (например pdfplumber) — на согласование.
- Интеграция в пайплайн: новый этап после structuring в том же worker
  (claim/lease уже покрывают), отдельный `VisualExtractor` Protocol по
  образцу `PdfExtractor`; артефакты append-only (§5). Фронт: CSP `img-src`
  в `tauri.conf.json` нужно расширить (data:/blob или backend-origin).

## 9. План улучшения сегментатора и измерения качества

Фундамент готов, но замкнутый контур оценки ещё не собран:

1. **Завершить benchmark runner** (задачи 05.13.4–05.13.6): `metrics.py`,
   `report.py`, `scripts/run_segmentation_benchmark.py` — схемы отчёта
   (`BenchmarkReport`) уже типизированы.
2. **Adjudicate gold**: все 12 gold-аннотаций — draft
   (`adjudicated: false`, annotator `cline-agent-draft`); ручная
   лицензионная верификация real-001…008 не выполнена. До adjudication
   метрики не должны считаться значимыми.
3. **Метрики**: precision/recall/F1 detection, classification accuracy,
   coverage/overlap (текст не теряется), provenance_valid, deterministic.
   Единственная точка сравнения — `(structurer_name, structurer_version,
   git_sha)` на фиксированном `corpus_sha256`.
4. **Направления улучшения** (по warning-сигналам, уже видимым в
   `StructuredExtraction.warnings`): reading order при многоколонной вёрстке
   (`reading_order_uncertain`), header/footer boilerplate
   (`repeated_text_detected` — сейчас только предупреждение), вложенность
   секций (сейчас плоский список с `heading_level`). Каждое изменение —
   bump `structurer_version` и новый benchmark-прогон; артефакты версий
## 10. Рекомендуемая последовательность задач

1. **T1** — Миграция + модель + repository + service + API
   `paper_library_state` (favorite, read_status) + фронтовая связка
   (PATCH из LibraryPage/PaperDetailPage). Самый маленький вертикальный срез.
2. **T2** — Reading position: PUT reading-position + восстановление в
   ReaderPage (замена sessionStorage; привязка к structured_extraction_id).
3. **T3** — Теги (models/repo/service/API/UI фильтры библиотеки).
4. **T4** — Коллекции (CRUD + добавление/удаление статей).
5. **T5** — Заметки (к статье; опционально привязка к абзацу артефакта).
6. **T6** — Benchmark runner (metrics/report/CLI) + adjudication-чеклист —
   без изменения кода сегментатора, только измерение базовой линии.
7. **T7** — `visual_artifacts`: контракт storage для изображений (согласовать
   суффикс ключа), модель, миграция, repository/service, extraction-этап
   (pypdf embedded images, без новых зависимостей), endpoints + отдача
   контента.
8. **T8** — Reader: врезка артефактов (placeholder/галерея по странице),
   CSP Tauri.
9. **T9** — Улучшения сегментатора по результатам T6 (reading order,
   boilerplate), bump версии, повторные прогоны.
10. **T10** — Регионный рендер (векторная графика/таблицы) — только если
    T7–T9 подтвердили ценность и одобрена новая зависимость.

## 11. Риски, неоднозначности, решения на согласование

1. **`STORAGE_KEY_TEMPLATE` с `.pdf`** — расширение storage-контракта под
   изображения ломает инвариант фиксированного расширения; выбрать между
   параметризованным общим адаптером и отдельным ImageStorageAdapter.
2. **Зависимость для растеризации** (PyMuPDF/pdfium) — лицензионные и весовые
   риски; AGENTS.md §11 требует обоснования каждой зависимости.
3. **Одно-пользовательская модель** vs будущая multi-user: вводить owner-колонки
   сейчас (дешевле позже) или не вводить (проще сейчас). Рекомендация: не
   вводить, но зафиксировать решение явно.
4. **Позиция чтения**: sessionStorage → серверная persist; семантика
   (скролл-пиксели хрупки; предложены координаты page/section/paragraph).
5. **CSP Tauri** `img-src 'self' data:` не пустит изображения с
   backend-origin — нужно править `tauri.conf.json` (изменение конфигурации).
6. **Gold benchmark не adjudicated** — метрики до ручной верификации не
   являются доказательством качества; риск ложных выводов.
7. **Именование нового модуля** (`workspace/` vs `library/` vs `reading/`) и
   границы: пользовательские данные не принадлежат ни papers, ни documents —
   нужен явный модуль, чтобы не размывать границы (AGENTS.md §4).
8. **`papers` без cascade**: при RESTRICT FK удаление статьи невозможно без
   ручной зачистки; пользовательские сущности каскадируют только внутри себя.
9. Backend не упакован в Tauri-сборку — library и visual artifacts работают
   только при запущенном локальном backend (принято на текущем этапе,
   отразить в README).
10. Visual-этап в том же worker-attempt увеличивает lease-давление;
    монтировать как отдельный stage с продлением lease (renew уже есть).
   сосуществуют (append-only), reader может переключаться между версиями.
5. Ограничение интерпретации: real-страницы корпуса — нормализованный
   JATS-текст, а не выход pypdf; переносимость метрик на реальные
   PDF-экстракции должна проверяться отдельной выборкой.
     -- latest extraction scope, summary-список
GET  /api/v1/documents/{doc_id}/visual-artifacts/{id}
GET  /api/v1/visual-artifacts/{id}/content   -- бинарный контент
     (отдаётся backend'ом; фронт рендерит через blob/object URL)
```

DTO-правила по действующим конвенциям: отдельные Pydantic-схемы (не ORM),
---

## Просмотренные файлы

Backend: `src/researchos/papers/{models,dto,repository,service,router,schemas}.py`,
`src/researchos/documents/{models,repository,service,router,schemas}.py`,
`src/researchos/documents/storage/{base,local}.py`,
`src/researchos/documents/extraction/{base,dto,pypdf_extractor}.py`,
`src/researchos/documents/processing/{service,worker}.py`,
`src/researchos/documents/structuring/{dto,provenance,service,serialization}.py`,
`src/researchos/documents/structuring/heuristics/segmenter.py`,
`src/researchos/core/config.py`, `src/researchos/main.py`,
`alembic/versions/0001_create_papers_table.py` … `0007_add_processing_stage_and_origin.py` (все 7),
`src/researchos/documents/translation/router.py` (endpoints),
`src/researchos/documents/openaccess/router.py` (endpoints),
`src/researchos/health/router.py` (через поиск).

Benchmark: `benchmarks/segmentation/README.md`,
`benchmarks/segmentation/evaluator/gold_schema.py`, структура
`benchmarks/segmentation/corpus/*` (manifest + 12 каталогов).

Frontend: `frontend/package.json`, `frontend/vite.config.ts`,
`frontend/src/App.tsx`, `frontend/src/api/client.ts`,
`frontend/src/api/documents.ts`, `frontend/src/types/api.ts`,
`frontend/src/hooks/useReader.ts`,
`frontend/src/features/reader/readerModel.ts`,
`frontend/src/features/reader/ReaderPage.tsx`,
`frontend/src/pages/LibraryPage.tsx`, `frontend/src/pages/PaperDetailPage.tsx`,
`frontend/src-tauri/tauri.conf.json`, `frontend/src-tauri/src/lib.rs`.

Инфраструктура: полная структура `src/`, `alembic/`, `tests/`, `scripts/`,
`data/`, `frontend/` (по перечислению файлов).

## Команды проверки состояния git

```powershell
git status --porcelain=v1            # пусто → 0 изменённых файлов
git branch --show-current            # main
git --no-pager diff --stat HEAD      # 0 изменений
git stash list                       # пусто
git --no-pager log --oneline -15     # HEAD = 08b2394 (main, origin/main)
```
никаких storage-ключей и внутренних полей в ответах, пагинация page/per_page,
error-формат как сейчас. Новые DTO (`ReadingPositionDto`,
`VisualArtifactSummary`, `VisualArtifactResponse`) зеркалятся 1:1 в
`frontend/src/types/api.ts`.