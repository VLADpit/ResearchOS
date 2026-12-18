# Backend Packaging Spike (Task 07.5-E0)

Экспериментальная автономная упаковка ResearchOS backend (FastAPI) через **PyInstaller 6.22.3** для Windows.
Цель — проверить возможность запуска бэкенда на машине без установленного Python.

> Ограничения задачи: без изменений архитектуры, API-контрактов и существующей конфигурации; без интеграции в Tauri; без инсталятора; `.env` не менялся; commit/push не выполнялись. Все артефакты сборки и тесты вынесены во временный каталог `C:\ResearchOS_Spike` (вне репозитория). Production database и пользовательские данные не задействованы.

## 1. Сборка

PyInstaller не является зависимостью проекта, поэтому устанавливался временно (`uv add --dev pyinstaller`) и после эксперимента откат `pyproject.toml` / `uv.lock`Performed. В репозитории остались нетронутыми.

Запуск PyInstaller производился **из виртуальной среды проекта** (`.venv`), где установлены все пакеты ResearchOS:
```
uv run pyinstaller --name researchos-backend --onedir --noconsole --paths <repo>/src --distpath <out>/onedir --workpath <build>/onedir --specpath <build>/onedir --clean <entry>
uv run pyinstaller --name researchos-backend --onefile --noconsole --paths <repo>/src --distpath <out>/onefile --workpath <build>/onefile --specpath <build>/onefile --clean <entry>
```
Где `<entry>` — отдельный скрипт-точка входа для заморозки (см. §4.1), а `<paths>` включают `src` (пакет `researchos`) и `.venv\Lib\site-packages` (зависимости).

### Важный нюанс окружения
Запуск PyInstaller через `uvx` в изолированном окружении **не бандлит** зависимости ResearchOS (fastapi/uvicorn/sqlalchemy/asyncpg и др. отсутствуют в сборке). PyInstaller 6.22 явным образом предупреждает, что использование чужого `site-packages` через `--paths` в PyInstaller 7.0 станет ошибкой. **Вывод:** PyInstaller нужно устанавливать и запускать из той же среды, что и приложение (проектный `.venv`).
## 2. Точка входа и относительные импорты (проблема №1)

`src/researchos/main.py` использует относительные импорты (`from .api.deps import ...`, `from .core.config import ...` и т.д.). PyInstaller по умолчанию запускает entry-скрипт как `__main__` без контекста пакета `researchos`, что приводит к:

```
ImportError: attempted relative import with no known parent package
[PYI-18660:ERROR] Failed to execute script 'main' due to unhandled exception!
```

**Решение (без изменения кода приложения):** отдельный скрипт `freeze_entry.py`, положенный во временный каталог вне репозитория:

```python
from researchos.main import main

if __name__ == "__main__":
    main()
```

При импорте `researchos.main` как части пакета относительные импорты внутри `main.py` разрешаются корректно. `uvicorn.run("researchos.main:create_app", factory=True, ...)` тоже работает, так как пакет `researchos` импортируем.

## 3. Размеры артефактов

| Режим | Файлы | Общий размер |
|-------|-------|--------------|
| **one-folder** (`--onedir`) | `researchos-backend.exe` + каталог `_internal` | exe ≈ 14.3 МБ, `_internal` ≈ 71.6 МБ, **всего ≈ 85.9 МБ** |
| **one-file** (`--onefile`) | один `researchos-backend.exe` | **≈ 46.3 МБ** |

one-file компактнее за счёт сжатия в одно архивное вложение, но имеет более медленный «холодный» старт (распаковка во временный каталог при каждом запуске). one-folder запускается быстрее и позволяет заменить/посмотреть отдельные файлы без пересборки whole-архива.

## 4. Проверки запуска (Windows, без Python)

Тестовый профиль: отдельный каталог `C:\ResearchOS_Spike\testapp`, свой `.env` (`STORAGE_ROOT=./data/documents`, все `*_WORKER_ENABLED=false`, `DATABASE_URL` не указывает на реальную БД), production database не подключалась.

### 4.1 FastAPI и health endpoint (оба режима)

```
GET /health                 -> 200  {"status":"healthy"}
GET /health/ready           -> 503  {"detail":{"status":"not ready","database":"disconnected"}}
GET /nonexistent            -> 404  {"detail":"Not Found"}
```

- `/health` доступен без базы данных.
- `/health/ready` корректно возвращает 503 при недоступной БД, не раскрывая внутренних деталей.
- Ошибки отдаются в безопасном JSON-формате, без stack-трейсов и SQL.

### 4.2 Pydantic Settings, SQLAlchemy, asyncpg, Alembic

Все подключаются и бандлятся:
- `Settings` загружается из `.env` (путь разрешается относительно CWD).
- Асинхронный движок SQLAlchemy + драйвер `asyncpg` создаются без подключения к БД (подключение устанавливается только при запросе).
- Alembic импортируется (в рантайме приложением не используется, `init_db()` — no-op).

### 4.3 Динамические импорты и ресурсы (проблема №2)

`src/researchos/documents/extraction/pypdf_extractor.py` вызывает `importlib.metadata.version("pypdf")`, для которого необходим `*.dist-info` пакета `pypdf`. PyInstaller **не bundle-ит** `pypdf-*.dist-info` в сборку, therefore при фактическом вызове извлекателя PDF (путь обработки документов / worker) возникнет `PackageNotFoundError`. Это затрагивает только рабочий путь обработки документов (включён только при `WORKER_ENABLED=true` и требует БД), сам сервер стартует.

Также отмечено отсутствие `async_timeout` (условный импорт `asyncpg._asyncio_compat`) — не критично для старта.

**Рекомендуемое уменьшение проблемы:** добавить `pypdf` dist-info через `--add-data` или runtime-хук, если планируется использование извлекателя PDF в автономной сборке.

Ресурсы приложения: нестатических файлов/шаблонов нет (весь код); каталог `alembic/` в рантайме не нужен.

### 4.4 Workers (все три существующих)

Проверено конструирование без подключения к БД:
- `DocumentProcessingWorker`
- `TranslationWorker`
- `VisualExtractionWorker`

Все три конструируются и не пытаются подключиться к БД до первой операции (сессии создаются по требованию). `running == False` до вызова `start()`. Полноценное тестирование цикла работы воркеров (claim/lease/drain) требует живой PostgreSQL, что вынесено за рамки спейка по условию задачи.

### 4.5 Корректное завершение процесса

В `main.py` реализован graceful shutdown через `try/finally` в `lifespan`: `worker.stop()`, `translation_worker.stop()`, `visual_worker.stop()`, `provider.aclose()`, `dispose_db()`. Процесс завершается без висящих соединений. workers по умолчанию выключены, поэтому в типичной конфигурации завершение сводится к `dispose_db()` — отрабатывает чисто.

### 4.6 Логирование и обработка ошибок

Логирование:`core.logging.setup_logging` настраивает корневой логгер с `JsonFormatter` (структурированный JSON в stdout), например:

```
{"timestamp": "2026-12-17T18:34:23.675557+00:00", "level": "INFO", "logger": "...", "message": "..."}
```

Ошибки: централизованные обработчики (`api/errors.py`) отображают доменные ошибки в безопасные HTTP-ответы; стек-трейсы, SQL и учётные данные не попадают в ответы.

## 5. Рекомендация по выбору режима сборки

| Критерий | one-folder | one-file |
|----------|-----------|----------|
| Размер | ≈ 85.9 МБ (исполняемый + папка) | ≈ 46.3 МБ (один exe) |
| Холодный старт | быстрый | медленнее (распаковка архива) |
| Простота распространения | папка + exe | один файл |
| Инспектирование/замена файлов | легко | сложно (внутри архива) |
| Tauri sidecar | удобнее (каталог с бинарником) | возможно, но менее удобно |

**Рекомендация:** для автономного запуска на Windows и последующей интеграции в качестве Tauri sidecar предпочтительнее **one-folder** — быстрый старт, проще доставка и обновление отдельных компонентов, размер приемлем (~86 МБ). one-file оправдан, если критичен именно один исполняемый файл для распространения.

## 6. Оценка готовности к интеграции с Tauri

Бэкенд устанавливается и запускается автономно, но **полная интеграция с Tauri в этом спейке не выполнялась** (по условию задачи не интегрировать в Tauri). Что уже работает:
- автономный exe (one-folder / one-file),
- health/ready endpoints,
- конфигурация через `.env` / переменные окружения.

Что ещё требуется перед интеграцией с Tauri:
1. Устранить проблему с `pypdf` dist-info, если в бэкенд-сайдкаре будет использоваться извлечение PDF.
2. Определить valeurs по умолчанию для `DATABASE_URL`, `STORAGE_ROOT`, флагов воркеров на целевой машине.
3. Обеспечить поставку PostgreSQL (или заменить на встроенную БД), так как бэкенд рассчитан на PostgreSQL.
4. Настроить взаимодействие Tauri ↔ sidecar (запуск, порт, остановку при выходе).

## 7. Итог

Autonomous упаковка ResearchOS backend на Windows **осуществима**. Оба режима (`--onedir` и `--onefile`) собираются и запускаются без установленного Python, health endpoint доступен, логирование и обработка ошибок работают, все три воркера конструируются без БД. Основные найденные проблемы: относительные импорты в entry-точке (решаются отдельным скриптом заморозки без правки кода) и отсутствие `pypdf` dist-info для `importlib.metadata` в пути обработки документов.

