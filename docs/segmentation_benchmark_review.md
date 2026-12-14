# Task 05.13.0.5 — Segmentation Benchmark Specification (Finalized)

Статус: finalized specification. Код, зависимости и миграции не изменялись. Корпус и evaluator не реализованы.

## 1. Текущее состояние (вход для бенчмарка)

- `HeuristicSegmenter` (`src/researchos/documents/structuring/heuristics/segmenter.py`): детерминированный, чистый, версионированный (`STRUCTURER_NAME="heuristic-segmenter"`, `STRUCTURER_VERSION="0.1.0"`). Пайплайн: строки → детекция заголовков (numbered / colon / alias / uppercase / title_case) → alias-классификация → абзацы → секции с preamble.
- DTO (`dto.py`): `SourcePageDTO(page_number, text)`, `SourceSpan` — half-open интервалы `[start, end)` в код-поинтах исходного текста страницы, `SectionDTO` (heading, heading_level, heading_span, classification, paragraphs).
- **`SectionLabel` — сверено с кодом (dto.py:25–45): 14 значений всего = 13 контентных меток (`abstract`, `introduction`, `background`, `related_work`, `methods`, `materials`, `experiments`, `results`, `discussion`, `limitations`, `conclusion`, `acknowledgements`, `references`) + `unclassified`.** Бенчмарк не добавляет и не удаляет метки; gold использует ровно это подмножество.
- Provenance (`provenance.py`): жёсткий контракт — `raw_text == page.text[start:end]`, span не пересекает границу страниц. Функции `check_span_invariant` / `check_document_provenance` переиспользуются как инвариант (см. п. 5).
- Serialization (`serialization.py`): `SCHEMA_VERSION=1`, round-trip идентичность, детерминированный JSON.
- Тесты: только синтетические страницы; внешней «истинной» разметки нет — бенчмарк её добавляет.

Вывод: интерфейс бенчмарка естественный — вход `Sequence[SourcePageDTO]`, выход `StructuredDocumentDTO`. Gold-разметка адресуется тем же строкам/оффсетам, поэтому сравнение не требует эвристик.

## 2. Формат gold annotations

Один документ = папка `pages.json` (вход) + `gold.json` (разметка). Оффсеты — код-поинты в тексте страницы (совпадают с контрактом `SourceSpan`).

`pages.json`:

```json
[
  {"page_number": 1, "text": "Introduction\n..."}
]
```

`gold.json` (Pydantic v2-валидация):

```json
{
  "schema_version": 1,
  "doc_id": "real-001",
  "split": "real | synthetic",
  "pages_sha256": "<sha256 канонического JSON pages>",
  "headings": [
    {
      "page_number": 1,
      "start_offset": 0,
      "end_offset": 12,
      "line_index": 0,
      "label": "introduction",
      "level": 1,
      "annotator": "vladp",
      "adjudicated": false
    }
  ],
  "ambiguous_lines": [
    {"page_number": 3, "line_index": 14, "note": "numbered list item vs heading"}
  ],
  "annotation_rules_version": 1
}
```

Решения:

- Gold-заголовок хранит span как `pages[i].text[start:end]` — точное сверка с `heading_span` проверяема напрямую.
- `line_index` — человекочитаемый якорь (индекс строки при сплите по `\n`) для отладки; не является критерием матчинга.
- `ambiguous_lines` — спорные строки, полностью исключаемые из метрик (формальное правило — п. 5.4).
- Paragraph-boundaries в v1 не аннотируются; losslessness текста контролируется метрикой coverage независимо от gold.
- `label` — строго значения `SectionLabel`; `level` логируется, но не скорится (v1).
## 3. Корпус: точный состав и размер

Корпус v1 зафиксирован: **12 документов**, два раздельных набора с независимыми агрегатами отчёта (`metrics.real`, `metrics.synthetic`).

**Набор A — real-world benchmark (8 документов, id `real-001`…`real-008`):**

- 8 реальных open-access статей (arXiv/PMC/BMC), по 2–5 первых страниц (Abstract → Methods/Experiments).
- Лицензии — только allowlist из п. 9.
- Структура: 6 документов IMRAD; 2 с не-IMRAD заголовками (`Case Study`, `Problem Setting`) для стресса `unclassified`.
- Каждая из 13 контентных меток `SectionLabel` встречается ≥ 1 раз в наборе A.

**Набор B — synthetic stress cases (4 документа, id `synth-001`…`synth-004`):**

- Детерминированный генератор (скрипт, без LLM), лицензионно чистые by construction.
- Фиксированные стресс-сценарии: B1 — вложенная нумерация (`1.`, `2.3`, `4.1.2`); B2 — колонтитулы + нумерованные библиографические записи; B3 — смешанные EN/RU заголовки + юникод; B4 — документ без заголовков и пустые страницы.
- Набор B — regression-набор; его метрики не смешиваются с quality-метриками набора A в агрегатах отчёта.

Хранение исходных текстов:

- В репозиторий коммитится ТОЛЬКО извлечённый текст под совместимой лицензией + атрибуция в `manifest.json`; PDF-файлы не хранятся (Sprint 1: PDF вне скоупа).
- Для документов с запрещающей лицензией — только синтетические аналоги в набор B.
- `pages_sha256` в gold гарантирует, что разметка не «разъехалась» с входом.

## 4. Правила ручной разметки

1. Заголовок = одна строка (stripped), задающая раздел; многострочные заголовки в v1 не поддерживаются и помечаются в `ambiguous_lines`.
2. `label` — из `SectionLabel`; разделы вне онтологии (напр. `Case Study`) получают `unclassified` в gold.
3. `level` — глубина нумерации (`2.3` → 2) для нумерованных, 1 для остальных.
4. Пункты библиографии, подписи рисунков/таблиц, колонтитулы — НЕ заголовки.
5. Текст до первого заголовка не размечается (preamble — конструкт сегментатора, выводится из gold детерминистически).
6. Один аннотатор размечает, второй (или тот же во втором проходе через день) аджудит расхождения; `adjudicated=true` — финальное решение.
7. Правила версионируются (`annotation_rules_version`): изменение правил = переразметка + bump, старые результаты не смешиваются.

## 5. Метрики

### 5.1 Формальное определение one-to-one heading matching

Обозначения: `G` — gold-заголовки документа, `P` — предсказанные `heading_span` секций (секции с `heading=None`, т.е. preamble, исключаются из `P`).

**Функция совместимости** `matchable(p, g)` (p ∈ P, g ∈ G):

```
matchable(p, g) ⟺
    p.page_number == g.page_number
    AND page.text[p.start_offset : p.end_offset] == page.text[g.start_offset : g.end_offset]
```

Сравнение — точное по исходному тексту страницы; эквивалентно равенству stripped-диапазонов (span'ы в DTO уже строкянуты). Никаких partial-credit, порога перекрытия (IoU) и оффсет-допусков в v1 нет: заголовки — линии, совпадение или не совпадение.

**Алгоритм (детерминированный one-to-one):**

1. Исключить из `G` и `P` все заголовки, чей span пересекается с ambiguous-интервалами строки (формальное определение интервала и правило пересечения — п. 5.4); остальные — кандидаты.
2. Для каждого `p ∈ P` в документальном порядке появления (сортировка по `(page_number, start_offset)`; у сегментатора порядок секций уже документальный): построить список unused gold-кандидатов `g` с `matchable(p, g)`.
3. Список пуст — `p` помечается **unmatched prediction (FP)**.
4. Ровно один кандидат — матчинг `p ↔ g`, оба помечаются использованными.
5. Кандидатов ≥ 2 (повторяющиеся одинаковые заголовки, напр. два `Introduction`) — выбирается gold с минимальным `(page_number, start_offset)` среди unused; tie-break детерминирован и не зависит от порядка обхода.
6. Неиспользованные `g` — **missed gold (FN)**.

Свойства: каждый gold и каждый prediction входит максимум в одну пару; результат не зависит от порядка обхода `P` при фиксированных span'ах. Отчёт содержит `matched_count` — диагностику и знаменателю классификационных метрик (п. 5.3).

### 5.2 Heading detection (quality metric)

- `TP` = число matched-пар; `FP` = unmatched predictions; `FN` = missed gold.
- `precision = TP / (TP + FP)`, `recall = TP / (TP + FN)`; `F1` определяется **непосредственно через счётчики** (см. ниже), а не как гармоническое среднее precision/recall.

**Nullable-правила precision/recall (`null` = не применимо, не 0 и не FAIL):**

- `precision = null` при `TP + FP = 0` (нет предсказаний);
- `recall = null` при `TP + FN = 0` (нет gold-заголовков).

**F1 — формула через счётчики (всегда определима, если есть хотя бы один счётчик):**

```
F1 = null                        при TP + FP + FN = 0
F1 = 2TP / (2TP + FP + FN)       во всех остальных случаях
```

F1 **не** становится `null` из-за того, что precision или recall равен `null`: формула через счётчики определена всякий раз, когда `TP + FP + FN > 0`. Частные случаи:

| Ситуация | TP | FP | FN | precision | recall | F1 |
|---|---|---|---|---|---|---|
| Только FN (пропущены gold-заголовки, predictions нет) | 0 | 0 | k > 0 | `null` | 0.0 | **0.0** (`2·0 / (0 + 0 + k)`) |
| Только FP (ложные predictions, gold нет) | 0 | k > 0 | 0 | 0.0 | `null` | **0.0** (`2·0 / (0 + k + 0)`) |
| Нет gold и нет predictions (пустой документ) | 0 | 0 | 0 | `null` | `null` | **`null`** |

Обоснование разделения: «нет ни одного срабатывания и ни одного эталона» (пустая выборка) — не применимо (`null`); «есть эталоны или срабатывания, но совпадений нет» — это реальное нулевое качество (`0.0`), которое должно учитываться при сравнении версий.

**Усреднение и одинаковая семантика:**

- Per-document: значения по правилам выше (precision/recall/F1 могут быть `null` или `0.0`).
- Corpus-level: micro — суммируются `TP`/`FP`/`FN` по документам набора, те же формулы и null-правила применяются к суммам: `Σ TP + Σ FP = 0` ⇒ precision `null`; `Σ TP + Σ FN = 0` ⇒ recall `null`; `Σ TP + Σ FP + Σ FN = 0` ⇒ F1 `null`. Семантика та же, что у per-document.
- Пересчёт null'ов из per-document в corpus-level не происходит: агрегат считается только из счётчиков TP/FP/FN.
- Пустые документы (все счётчики нулевые) не вносят вклад в corpus-суммы.

- **Quality-метрика:** baseline может быть < 1.0; гейт — только регрессия (п. 6); `null`-значения регрессионный гейт пропускает.

### 5.3 Section classification (quality metric, только matched headings)

Считается **исключительно на matched-парах**; unmatched predictions и missed gold в классификацию не попадают — их эффект уже отражён в detection precision/recall:

- Для каждой matched-пары: gold-метка `g.label`, предсказанная `p.label` (`SectionClassificationDTO.label`).
- **Множество классов `L`**: объединение меток, встречающихся в matched-парах на любой из сторон (`g.label` и `p.label`), минус `unclassified`. Prediction-only классы (метка предсказана, но не встречается ни в одной gold-метке matched-пар) **включаются** в `L` — их предсказания дают `FP(l)` и усиливают штраф за ложные срабатывания; `FN(l) = 0` для них.
- Для каждой метки `l ∈ L`:
  - `TP(l)` = matched-пары `g.label = l ∧ p.label = l`;
  - `FP(l)` = matched-пары `p.label = l ∧ g.label ≠ l`;
  - `FN(l)` = matched-пары `g.label = l ∧ p.label ≠ l`.
- `macro-F1 = mean_l F1(l)` по всем `l ∈ L`. Предсказание `unclassified` при известной gold-метке даёт `FP(l)`/`FN(l)` у соответствующих меток (само `unclassified` в `L` не входит).
- **`classification_accuracy` (определяется напрямую, без разложения по классам):**

```
classification_accuracy = |{ matched-пары : g.label = p.label }| / matched_count   (matched_count > 0)
```

  сюда входит и корректное совпадение `unclassified ↔ unclassified`.

- **Нулевые случаи (`null`, не 0 и не FAIL):**
  - `matched_count = 0` ⇒ `classification_accuracy = null` и `macro-F1 = null` (деление на ноль не определяется; 0.0 исказило бы сравнение версий — пустая выборка не является «нулевым качеством»);
  - `L` пусто при `matched_count > 0` (например, все matched-пары имеют gold и predicted label `unclassified`) ⇒ `macro-F1 = null` — среднее по пустому множеству классов не определено; в этом случае `classification_accuracy` считается нормально (может быть 1.0 при совпадении `unclassified ↔ unclassified`);
  - нет ни одной matched-пары с gold = `unclassified` ⇒ `unclassified_accuracy = null`;
  - В JSON-отчёте эти поля допускают `null`; регрессионный гейт quality-метрик (п. 6) их пропускает. Семантика null согласована с detection-метриками (п. 5.2): null везде означает «не применимо» (пустая выборка), а не «нулевое качество»; реальное нулевое совпадение при непустой выборке — это `0.0`.
- `unclassified_accuracy` — отдельная строка отчёта: доля matched-пар с gold = `unclassified`, в которых предсказание тоже `unclassified`; в macro-F1 не входит.
- Обязательно в отчёте: `matched_count`, `classification_accuracy`, `L` (перечень классов), per-class F1, `unclassified_accuracy`.

### 5.4 Ambiguous lines: интервал строки и правило исключения

`ambiguous_lines.line_index` — индекс строки при сплите `page.text` по `\n` (0-based). Формальное определение half-open интервала строки `k` на странице с текстом `T`:

```
starts = [0] + [i + 1 for i, c in enumerate(T) if c == '\n']   # начала строк
line(k) = [starts[k], start_{k+1})  для k < число строк - 1
line(k) = [starts[k], len(T))       для последней строки
```

(`line(k)` включает завершающий `\n`; пустая последняя строка после финального `\n` — допустимый интервал.)

**Правило исключения:** gold-заголовок `g` и prediction `p` исключаются из matching (п. 5.1, шаг 1), если их span `[a, b)` **пересекается** хотя бы с одним ambiguous-интервалом той же страницы: `∃ line(k): a < end_k ∧ start_k < b` (стандартное условие пересечения half-open интервалов). Исключение симметрично: и gold, и prediction; исключённые элементы не входят ни в TP/FP/FN detection, ни в matched-пары классификации. Валидатор корпуса отклоняет `line_index`, выходящий за число строк страницы.

### 5.5 Text coverage (строгий инвариант)

Формализация через объединение интервалов non-whitespace символов. Для страницы с текстом `T`:

- `W(pg) = { i : not T[i].isspace() }` — индексы не-пробельных код-поинтов.
- `S(pg)` — все half-open интервалы `[start, end)` span'ов страницы (heading + paragraphs); span'ы не пересекают границы страниц по контракту.
- `covered(pg) = | (⋃_{[a,b) ∈ S(pg)} [a, b)) ∩ W(pg) |`.

```
coverage(pg) = covered(pg) / |W(pg)|          (coverage(pg) := 1.0 при |W(pg)| = 0)
coverage(doc) = Σ_pg covered(pg) / Σ_pg |W(pg)|
```

**Пустой документ:** если у документа нет ни одного non-whitespace символа (`Σ_pg |W(pg)| = 0`), то `coverage(doc) = 1.0` по определению — покрывать нечего, инвариант «no text dropped» тривиально satisfied. Это согласуется с per-page правилом и с поведением сегментатора на пустых/whitespace-страницах (такие страницы дают warning `page_empty`, а не FAIL).

Дополнительно `overlap_chars(pg)` — число позиций, покрытых ≥ 2 интервалами (по контракту DTO должно быть 0; ненулевое значение — отдельный FAIL, а не «уменьшенная» coverage).

**Порог: `coverage(doc) = 1.0` и `overlap_chars = 0` для каждого документа.** Любое отклонение — FAIL бенчмарка.

### 5.6 Provenance validity (строгий инвариант)

- `check_document_provenance(pages, dto)` проходит без исключения для каждого документа (включая `check_span_invariant` для каждого span).
- Булев гейт `provenance_valid = true/false`, не среднее по корпусу. `false` ⇒ FAIL бенчмарка.

### 5.7 Классификация метрик

| Метрика | Тип | Порог |
|---|---|---|
| provenance_valid | строгий инвариант | `true`, иначе FAIL |
| coverage = 1.0, overlap_chars = 0 | строгий инвариант | иначе FAIL |
| детерминизм (два прогона идентичны) | строгий инвариант | иначе FAIL |
| detection precision / recall / F1 | quality | baseline может быть < 1.0; регрессия > 0.02 — обоснование в PR |
| classification macro-F1 (matched-only, классы из п. 5.3) | quality | то же правило |
| matched_count, classification_accuracy, unclassified_accuracy | диагностика | без жёсткого порога |

## 6. Протокол сравнения версий сегментатора

1. Единица сравнения — `(STRUCTURER_NAME, STRUCTURER_VERSION, git_sha)`; при изменении alias-таблицы или правил детекции bump `STRUCTURER_VERSION` обязателен.
2. Прогон: тот же корпус, тот же `annotation_rules_version`, детерминированный (сегментатор pure — повторный запуск даёт идентичный отчёт; проверяется в CI).
3. Артефакт прогона: `results/<YYYY-MM-DD>-<structurer_version>-<git_sha>.json` — per-document и агрегированные метрики (отдельно `metrics.real` и `metrics.synthetic`), версии, sha256 корпуса.
4. **Strict invariants (п. 5.5–5.7): provenance_valid, coverage = 1.0, overlap_chars = 0, детерминизм.** Любое нарушение — FAIL, независимо от качества.
5. **Quality metrics (detection F1, macro-F1): baseline может быть < 1.0.** Гейт — регрессия: падение любой из них более 0.02 относительно закоммиченного baseline того же набора требует явного обоснования в PR.
6. Сравнение версий по разным `annotation_rules_version` запрещено — это разные бенчмарки.

## 7. Структура файлов

```
benchmarks/
  segmentation/
    README.md                        # протокол, license policy, как запускать
    corpus/
      manifest.json                  # документы, лицензии + verification, sha256, annotators
      real-001/
        pages.json
        gold.json
      real-002/ ...
      synth-001/ ...
    evaluator/
      __init__.py
      gold_schema.py                 # Pydantic v2 модели gold + manifest
      metrics.py                     # matching, P/R/F1, macro-F1, coverage, provenance
      report.py                      # сборка results JSON
    results/
      baseline-0.1.0-<git_sha>.json  # закоммиченный baseline
scripts/
  run_segmentation_benchmark.py      # CLI: uv run python scripts/run_segmentation_benchmark.py
docs/
  segmentation_benchmark_review.md   # этот отчёт
  segmentation_benchmark_protocol.md # методика (после реализации)
tests/test_documents/
  test_benchmark_smoke.py            # CI-часть (см. ниже)
```

Evaluator живёт в `benchmarks/`, НЕ в `src/researchos/` — это инфраструктура оценки, а не доменный код; публичный API `HeuristicSegmenter.structure` он использует как обычный потребитель. Новых зависимостей не требуется (stdlib + Pydantic уже в проекте).

## 8. Разделение CI и полной оценки

**CI (pytest, каждый PR, < ~5 секунд, без БД и сети):**

- Валидность корпуса: gold/manifest проходят `gold_schema`, `pages_sha256` сходится, лицензионные поля присутствуют и заполнены (п. 9).
- Smoke-прогон на фиксированном поднаборе (2 doc: 1 synthetic + 1 real): строгие инварианты (п. 5.5–5.7) = PASS, детерминизм (два прогона идентичны).
- **CI проверяет только инварианты и детерминизм — не quality-регрессии.** Никаких сравнений detection F1 / macro-F1 с baseline в CI нет: эти метрики — quality, их сравнение с baseline выполняется исключительно при полной локальной оценке (п. 6, п. 10.2), где регрессия > 0.02 требует обоснования в PR. Причина: quality-метрики зависят от версии сегментатора и corpus-разметки и не должны становиться условием merge каждого PR.

**Полная оценка (локально/вручную, при смене версии сегментатора или правил разметки):**

- Полный корпус, полный отчёт, коммит результатов в `results/`, дельта-таблица quality-метрик против baseline, решение о принятии версии — человек.
- Запуск: `uv run python scripts/run_segmentation_benchmark.py`.

## 9. Лицензирование и хранение исходных текстов

**Лицензионный allowlist (SPDX-идентификаторы):** `CC0-1.0`, `CC-BY-4.0`, `MIT`, `Unlicense`, `LicenseRef-PublicDomain`. Все прочие лицензии — запрещены; для таких источников создаётся только синтетический аналог в набор B.

**Правило для `LicenseRef-PublicDomain`:** `public-domain` не является валидным SPDX-идентификатором, поэтому используется `LicenseRef-*` форма с обязательным явным подтверждением: поле `license_evidence_url` должно указывать на текст явного публично-доменного или CC0-заявления (например, notice «This work is marked with CC0 1.0» / public-domain statement автора или издателя). Валидатор отклоняет документ с `license = "LicenseRef-PublicDomain"` без `license_evidence_url` (отсутствие поля; синтаксис URL проверяется, содержимое — нет, см. «Граница ответственности CI» ниже). Проверка того, что по адресу действительно содержится такое заявление, — ручная процедура аннотатора (шаги 1–2 ниже). Альтернатива — не использовать public-domain источники вовсе (allowlist тогда сокращается до четырёх стандартных SPDX-идентификаторов).

**Процедура проверки лицензии каждого источника (до коммита документа в корпус):**

1. Открыть страницу лицензии/прав статьи по `source_url`; сверить SPDX-идентификатор с allowlist.
2. Зафиксировать результат в manifest: `license` (SPDX), `license_url` (прямая ссылка на текст лицензии), `license_verified: true`, `license_verified_by`, `license_verified_at`.
3. Валидатор корпуса (CI) отклоняет документ, если `license` вне allowlist, `license_url`/`license_verified*` отсутствуют или `license_verified != true`, а также если `license = "LicenseRef-PublicDomain"` и `license_evidence_url` отсутствует.
4. Для CC-BY обязательна атрибуция: `title`, `authors`, `source_url`, `license`, `retrieval_date` — все поля ниже обязательны для любого реального документа.

**Граница ответственности CI по лицензиям:** CI проверяет только *схему и наличие* — что `license_evidence_url` присутствует для `LicenseRef-PublicDomain`, что для `license_verified = true` заполнены `license_verified_by`/`license_verified_at` (подтверждённая ручная верификация), что SPDX-значение в allowlist и что URL синтаксически валидны. CI **не загружает и не анализирует внешние страницы**: содержимое `license_url` / `license_evidence_url` проверяется человеком в рамках процедуры шагов 1–2 до коммита документа в корпус. Это сознательное ограничение: CI работает без сети и не должен трактовать untrusted внешний контент (п. 9 «Прочее»).

**Обязательные поля manifest на документ** (валидируются Pydantic-схемой, п. 10.1):

```json
{
  "doc_id": "real-001",
  "split": "real",
  "title": "...",
  "authors": ["..."],
  "source_url": "https://...",
  "license": "CC-BY-4.0",
  "license_url": "https://creativecommons.org/licenses/by/4.0/",
  "license_verified": true,
  "license_verified_by": "vladp",
  "license_verified_at": "2026-12-14",
  "retrieval_date": "2026-12-14",
  "pages_sha256": "..."
}
```

Синтетические документы: `split: "synthetic"`, `license: "project-internal"`, поля `source_url`/`authors` — `null` (схема это разрешает только для synthetic).

Прочее:

- Хранится только извлечённый текст страниц, не PDF; объём корпуса — килобайты.
- Тексты — untrusted input (по AGENTS.md): никогда не исполнять содержимое.
- Корпус версионируется через `annotation_rules_version`; отзыв лицензии у источника ⇒ удаление документа из корпуса и bump версии бенчмарка.

## 10. Критерии готовности (Definition of Ready — два уровня)

### 10.1 DoR для реализации схем (05.13.1)

Задача 05.13.1 (Pydantic-схемы и валидатор корпуса) может начинаться, когда выполнены:

1. **Схемы:** Pydantic v2-модели `GoldDocument`, `GoldHeading`, `AmbiguousLine`, `ManifestEntry`, `BenchmarkReport` описаны; все поля и их обязательность зафиксированы (п. 2, 9); неизвестные поля отклоняются; `line_index` валидируется по числу строк страницы (п. 5.4).
2. **Лицензионная схема:** allowlist и правило `LicenseRef-PublicDomain` / `license_evidence_url` зафиксированы (п. 9) и выражаются в схеме manifest.
3. **Матчинг и метрики специфицированы достаточно для схем отчёта:** перечень полей `BenchmarkReport` (matched_count, detection precision/recall/F1, per-class F1 + `L`, classification_accuracy, unclassified_accuracy, coverage, overlap_chars, provenance_valid) согласован с п. 5.2–5.7; все quality-метрики (`precision`, `recall`, `F1`, `macro-F1`, `classification_accuracy`, `unclassified_accuracy`) типизированы как nullable с единой семантикой `null` = «не применимо» (п. 5.2–5.3).
4. **Протокол версий:** формат артефакта прогона определён (п. 6).

Корпус, источники и разметка для 05.13.1 **не требуются**.

### 10.2 DoR полного бенчмарка (полноценная оценка, 05.13.4+)

Полноценный прогон бенчмарка выполняется, когда к DoR 10.1 добавляются:

1. **Корпус собран:** 12 документов (8 real + 4 synthetic), id и сценарии соответствуют п. 3.
2. **Источники выбраны и лицензии проверены:** для каждого real-документа выполнены все шаги процедуры п. 9 (включая `license_verified` и, при необходимости, `license_evidence_url`); manifest прошёл валидатор.
3. **Разметка завершена:** gold для всех документов размечен и аджудирован по правилам п. 4; `annotation_rules_version = 1` зафиксирован; `pages_sha256` сверен.
4. **Строгие инварианты зелёные на полном корпусе:** provenance_valid, coverage = 1.0, overlap_chars = 0, детерминизм (п. 5.5–5.7).
5. **Baseline закоммичен:** первый отчёт в `results/` сохранён; с него начинается отсчёт регрессий quality-метрик (> 0.02 — обоснование в PR, п. 6).

## 11. Последовательность следующих задач

1. **05.13.1** — Pydantic-схемы `gold.json` / `manifest.json` / `BenchmarkReport` + валидатор корпуса (`gold_schema.py`), `benchmarks/segmentation/README.md`. Тесты схемы в CI. *Входное условие: DoR 10.1.*
2. **05.13.2** — сборка корпуса: 4 synthetic (детерминированный скрипт-генератор, без LLM) + отбор 8 real open-access документов; manifest с проверенными лицензиями (п. 9).
3. **05.13.3** — ручная разметка первой волны, аджудикация, коммит gold + `annotation_rules_version=1`.
4. **05.13.4** — `metrics.py` + CLI `run_segmentation_benchmark.py`, baseline-отчёт для `STRUCTURER_VERSION=0.1.0` (отдельно `metrics.real`, `metrics.synthetic`). *Входное условие: DoR 10.2.*
5. **05.13.5** — CI smoke-тесты (`test_benchmark_smoke.py`): валидность корпуса + строгие инварианты + детерминизм на поднаборе.
6. **05.13.6** — `docs/segmentation_benchmark_protocol.md`, обновление README проекта; расширение corpus после первого baseline.

Ограничения дизайна v1 (явно принято): single-line заголовки только; без gold для абзацев и без скоринга `heading_level` (level логируется); детекция и классификация скорятся раздельно; классификация только на matched-парах; `unclassified` не входит в множество классов macro-F1 (п. 5.3).