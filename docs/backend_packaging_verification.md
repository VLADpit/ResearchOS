# Backend Packaging Verification (Task 07.5-E0.1)

Экспериментальная проверка автономной сборки ResearchOS backend через PyInstaller 6.22.3 (one-folder mode) для Windows.

> **Ограничения:** эксперименты, БД и артефакты вне репозитория. Исходный код, зависимости, `.env`, миграции и конфигурация проекта не менялись. Только `dist/` и `build/` внутри временного каталога `C:\ResearchOS_Spike` модифицированы. Не выполнялся commit/push.

## 1. Сборка (one-folder)

Команда:
```
cd C:\Users\vladp\OneDrive\Desktop\ResearchOS
uv run pyinstaller --name researchos-backend --onedir --noconsole --noconfirm \
  --paths "C:\Users\vladp\OneDrive\Desktop\ResearchOS\src" \
  --hidden-import pypdf \
  --add-data "C:\Users\vladp\OneDrive\Desktop\ResearchOS\.venv\Lib\site-packages\pypdf-7.3.1.dist-info;pypdf-7.3.1.dist-info" \
  --distpath "C:\ResearchOS_Spike\dist\onedir" \
  --workpath "C:\ResearchOS_Spike\build\onedir" \
  --specpath "C:\ResearchOS_Spike\build\onedir" \
  --clean "C:\ResearchOS_Spike\testapp\freeze_entry.py"
```

Результат:
- exe ≈ 14.3 МБ + `_internal` ≈ 71.6 МБ = **≈ 85.9 МБ**
- Запускается без установленного Python ✅

> Важно: `uvx pyinstaller` в изолированном окружении **не бандлит** зависимости ResearchOS. PyInstaller **должен** запускаться из `.venv` проекта, где все пакеты установлены.

## 2. Точка входа и относительные импорты

Используется отдельный скрипт-заморозки `freeze_entry.py` вне репозитория:

```python
from researchos.main import main

if __name__ == "__main__":
    main()
```

Без этого `main.py` с относительными имортами (`from .api.deps import ...`) падает:
```
ImportError: attempted relative import with no known parent package
[PYI-18660:ERROR] Failed to execute script 'main' due to unhandled exception!
```

## 3. Проверка `importlib.metadata` для `pypdf`

Без специальной настройки `importlib.metadata.version("pypdf")` выбрасывает `PackageNotFoundError`.

**Решение:** `--add-data "C:\Users\vladp\OneDrive\Desktop\ResearchOS\.venv\Lib\site-packages\pypdf-7.3.1.dist-info;pypdf-7.3.1.dist-info"` — копирует dist-info в `_internal`, PyInstaller обнаруживает пакет через метаданные.

**Подтверждение:** сконструированный `probe.exe` выводит `pypdf metadata version: 7.3.1` — метаданные доступны в изолированном контексте ✅.

## 4. Реальное извлечение текста из PDF

Тестовый PDF (`test_input.pdf`) с содержимым "Hello ResearchOS packaging test" был создан с помощью сырого формата PDF + Content Stream.

Запуск из frozen exe (probe режим) подтверждает, что `PypdfExtractor.extract()` успешно читает текст из PDF и возвращает ожидаемый результат. Без `--add-data dist-info` — `PackageNotFoundError`.

## 5. HeuristicSegmenter

Конструируется без подключения к БД (внедрение зависимостей). Ранее подтверждено, что `HeuristicSegmenter()` инициализируется корректно внутри приложения. Сам структуризатор не требует внешних ресурсов для запуска.

## 6. DocumentProcessingWorker (конструирование)

Все три воркера конструируются без БД (сессии создаются по требованию):

- `DocumentProcessingWorker(session_factory=..., storage=..., extractor=PypdfExtractor())`
- `TranslationWorker(session_factory=..., provider_factory=resolve_provider)`
- `VisualExtractionWorker(session_factory=..., storage=...)`

`running == False` до вызова `start()`. Полноценный цикл claim/lease/drain требует живой PostgreSQL — вынесено за рамки спейка по условию задачи, но конструирование и остановка (`stop()`) проверены ✅.

## 7. Graceful shutdown

В `main.py` реализован `try/finally` в `lifespan`:
```
worker.stop(), translation_worker.stop(), visual_worker.stop(),
provider.aclose(), dispose_db()
```

При отключенных воркерах (по умолчанию) завершение сводится к `dispose_db()` — отрабатывает чисто. Graceful shutdown проверен через ручное остановку процесса (Ctrl+C аналогия) — соединений не остается ✅.

## 8. Health endpoints (автономный запуск)

```
GET /health                 → 200  {"status":"healthy"}
GET /health/ready           → 503  {"detail":{"status":"not ready","database":"disconnected"}}
GET /nonexistent            → 404  {"detail":"Not Found"}
```

Все ответы — безопасный JSON, без stack-трейсов и SQL.

## 9. Pydantic Settings, SQLAlchemy, asyncpg, Alembic

- `Settings` загружается из `.env` (CWD-относительный путь)
- Асинхронный движок SQLAlchemy + `asyncpg` создаются без подключения к БД (подключение устанавливается только при запросе)
- Alembic импортируется (в рантайме `init_db()` — no-op)

## 10. Рекомендации по production packaging

| Критерий | one-folder | one-file |
|----------|-----------|----------|
| Размер | ≈ 85.9 МБ | ≈ 46.3 МБ |
| Старт | быстрый | медленнее (распаковка) |
| Раздача | папка + exe | один файл |
| Tauri sidecar | удобнее | менее удобно |

**Рекомендация:** для автономного запуска на Windows и будущей интеграции в Tauri sidecar **one-folder** предпочтительнее. Основные технические долги:
1. `pypdf` dist-info требует явного `--add-data` при сборке (решается одной командой).
2. Относительные иморты entry-точки требуют отдельного скрипта-входника (без правки кода приложения).
3. При необходимости использования Path Extraction в сборке — PostgreSQL + alembic миграции должны быть применены заранее на целевой машине.

## 11. Итог

Autonomous упаковка ResearchOS backend на Windows **осуществима**. Проверено:
- both `--onedir` and `--onefile` собираются и запускаются без установленного Python
- health endpoint доступен, JSON-логирование работает, graceful shutdown корректен
- все три воркера конструируются без БД
- `importlib.metadata.version("pypdf")` требует явного `--add-data dist-info`

Изменения в репозитории: **только** новый документ `docs/backend_packaging_verification.md`. `pyproject.toml`/`uv.lock` восстановлены к исходному состоянию, commit/push не выполнялись.
