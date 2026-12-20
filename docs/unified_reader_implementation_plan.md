# ResearchOS — Unified Reader: Post-T3 Implementation Audit & R0–R5 Plan

> **Task:** 07.7.1. Audit + plan only. No code, DB, migration, dependency,
> `.env` or Docker changes were made by this task.
> **Audited at:** HEAD `47a0d87` ("Library & Search", `main`) plus the
> uncommitted T3 working tree (`providers/local_llama.py`, `deps.py`,
> `config.py`, `main.py`, tests, docs).
> **Relationship to prior docs:** `docs/unified_scientific_reader_design.md`
> (task 07.7.0) is the historical audit frozen at commit `8aa3aa9`; it is
> intentionally NOT edited here. This document records what changed after
> T3, which 07.7.0 findings are already resolved, and the updated defect
> register + plan (R0–R5). DPM design, coordinate contract D12 and the
> evaluation corpus from 07.7.0 §2–§4/§9 remain the authoritative design.

---

## 1. Verified current state (post-T3)

Every statement below was checked against source, not docs.

### 1.1 Translation pipeline

- **Provider selection** (`src/researchos/api/deps.py`): `get_translation_enqueue_service`
  builds `LocalLlamaServerTranslationProvider()` when `LOCAL_TRANSLATION_ENABLED=true`,
  otherwise `OpenAICompatibleTranslationProvider()`. Construction happens *inside*
  the request; a misconfigured provider raises `ProviderConfigurationError`, which
  `api/errors.py` maps to **HTTP 503 with a stable error code** (line 575 registration).
- **Worker resolution** (`translation/providers/__init__.py`): `resolve_provider()`
  resolves the exact `("local_llama", "1.0.0", "qwen3-1.7b-q8_0")` identity back to
  the local provider; unknown identities fail non-retryably.
- **Worker** (`translation/worker.py`, `main.py` lifespan): unchanged claim/lease/retry
  pattern; `shutdown_local_translation_server()` runs in lifespan teardown before DB
  disposal; the supervisor forces all three workers on in desktop builds.
- **Error surfacing**: runs persist a stable `error_code` (schema `TranslationRunResponse`,
  `schemas.py` line 75); `ReaderPage.tsx` `TranslationControls` renders
  "Предыдущий запуск перевода завершился с ошибкой (код: …)" and a retry button.
- **Local provider** (T3, `providers/local_llama.py`): loopback-only `llama-server`
  process manager, pinned Qwen3-1.7B Q8_0 checkpoint, consent gate, no orphans,
  19 passing unit tests. Heavy live validation is deferred (RAM gate, per
  `docs/translation_local_provider_t3.md` §5/§9) — code-complete, not E2E-verified.
- **Dev environment reality** (`.env`, inspected read-only): `TRANSLATION_PROVIDER_*`
  is still fully commented out and `TRANSLATION_WORKER_ENABLED=false`.
  `WORKER_ENABLED=true`. Translation therefore cannot run in dev today, exactly as
  07.7.0 B1/B2 stated — this is configuration, not code.

### 1.2 TOC (frontend)

`readerModel.ts buildToc()` returns a **flat** list; `headingLevel` is captured in
`TocEntry` but never used for nesting. `ReaderContent` renders a flat `<ol>`;
navigation works (`scrollToSection` → `reader-section-{position}` anchors).
`heading_level` is used in exactly one other place: `ReaderSection` picks `h2` vs `h3`.

### 1.3 Article flow

`ReaderPage.tsx ReaderSection`: sections render in artifact order; each section =
heading + label badge + paragraphs (`white-space: pre-wrap`, verbatim pypdf text) +
"с. N" provenance chip. **No figure/table/formula/caption blocks** — the structured
artifact has no such block kinds, so nothing is rendered inline. Formulas remain
inline text inside paragraphs (acceptable per 07.7.0 §2.3 for this milestone).

### 1.4 Visuals

`VisualAssetsPanel.tsx` (V7): separate panel rendered **above** the article scroll
area inside `reader-main`; V2/V3 launch buttons, galleries of the newest completed
run, honest provenance (page/type/bbox/warnings/xref/sha256), zoom modal. V2 rasters
honestly show "bbox не определены". **No association with text blocks, no captions,
no inline placement** — as designed by 07.7.0 §1.4/§4 (V4/V5 not implemented).

### 1.5 Modes

`ReaderMode = original | translation | parallel` exists. **Verified defect:** in
`ReaderSection` the original paragraph `<p>` is *always* rendered; `mode !== 'original'`
merely appends the translation paragraph below it (`global.css`: `--parallel` adds a
2-column grid to the translation paragraph only). Therefore **"translation" mode
never hides the original** — it looks like a stacked variant of parallel, contradicting
the 07.7.0 §5.1 contract ("block text replaced by translated_text").

### 1.6 PDF

**No PDF viewer and no page navigation.** The only page affordance is the textual
"с. N" chip. No page-render endpoint exists (visuals router serves asset content
only); no PDF.js or equivalent in the frontend. Matches 07.7.0 §1.3/B6.

### 1.7 Desktop packaging (T3 gap)

`supervisor.rs`: forwards only `TRANSLATION_PROVIDER_BASE_URL/API_KEY/MODEL` from
`runtime-config.json`; spawns the sidecar with `env_clear()`. **`LOCAL_TRANSLATION_*`
is never forwarded** — the packaged app cannot use the local provider at all, and
no settings UI exists (`SettingsPage.tsx` has zero translation/provider fields).

---

## 2. Already resolved — do NOT re-implement

| 07.7.0 finding | Status now | Evidence |
|---|---|---|
| B4 "enqueue succeeds silently with unconfigured provider" | **Fixed** | `deps.py` constructs the provider inside the request; `errors.py` maps `ProviderConfigurationError` → 503 stable code; `ReaderPage` shows `enqueue.error` |
| Failed-run reason invisible in UI | **Mostly fixed** | `error_code` in `TranslationRunResponse`; `TranslationControls` renders code + "Повторить перевод" (terminal→new run allowed by the dedupe index) |
| No local provider at all | **Implemented (T3)** | `local_llama.py` + registry + settings + lifespan shutdown; 19 unit tests green; README/`.env.example` document `LOCAL_TRANSLATION_*` |
| Reading position (video issue) | **Fixed (07.3-T2)** | workspace API, debounced save, restore with stale-artifact notice, mode-switch scroll preservation |
| Segment identity/alignment correctness | **Present** | exact `segmentKey(section_id, kind, paragraph_index)` matching; full pagination of segments |
| Worker crash safety for local server | **Present** | no-orphan guarantees, crash respawn, retryable transport errors, persisted-segment resume |
| V2 honesty (no fake placement) | **Present** | panel shows "bbox не определены (метод не хранит размещение)" |

Still open from 07.7.0: B1/B2 (dev `.env` values — operator action, Q1), B3
(desktop config), B5 (caption translation), B6 (geometry/inline figures), B7
(stale `AGENTS.md`, `translation_design.md` header, `visual_assets_design.md` V7).

---

## 3. Defect register (post-T3)

Format: evidence → user effect → components → cause → minimal fix →
DPM/backend dependency → tests / acceptance criteria.
### D1 — Translation stalls silently when the worker is disabled

- **Evidence:** `.env` `TRANSLATION_WORKER_ENABLED=false`; enqueue does not check
  worker state; `ReaderPage` shows "Перевод выполняется: сегменты 0/N" forever
  (`runActive` = pending/processing, polling every 4 s).
- **User effect:** "Перевести" produces an eternal spinner; the 07.7.0 "silent
  nothing" symptom survives (enqueue validation fixed, worker-off not surfaced).
- **Components:** `translation/service.py` (enqueue), `ReaderPage.tsx`, settings.
- **Cause:** no signal distinguishing "queued, nobody will process" from "processing".
- **Minimal fix:** enqueue response carries a stable `worker_disabled` warning code
  (warn, not reject — desktop supervisor always enables workers); UI renders an
  explanatory note instead of the progress line.
- **DPM/backend:** backend + frontend; no schema change.
- **Tests/DoD:** router unit test (worker-off → warning code); frontend component
  test (warning rendered, no spinner); DoD: infinite "0/N" caused by a disabled
  worker never appears.

### D2 — "Translation" mode does not replace the original

- **Evidence:** `ReaderSection` always renders `paragraph.text`; translation is
  appended below for both `translation` and `parallel`; CSS differs only by the
  `--parallel` grid class on the translation `<p>`.
- **User effect:** cannot read the article in Russian only; "Перевод" ≈ stacked
  parallel — a top video complaint class.
- **Components:** `ReaderPage.tsx ReaderSection`, `global.css`.
- **Cause:** rendering written as "append translation" instead of "swap per mode".
- **Minimal fix:** `translation` mode → render only `translated_text` (keep the
  "Перевод отсутствует" marker); `parallel` → move the 2-column grid onto the
  paragraph wrapper (original+translation) so columns sit side by side.
- **DPM/backend:** frontend only; works with today's artifact.
- **Tests/DoD:** extend `ReaderPage.test.tsx` (translation hides original; parallel
  shows both; missing-segment marker); DoD matches 07.7.0 §5.1.

### D3 — No progressive translation while a run processes

- **Evidence:** `useAllTranslationSegments` enabled only for `completedRunId`
  (`ReaderPage.tsx`); in-flight segments never fetched.
- **User effect:** during a long local-model run (33–245 s/segment per T2) only a
  counter is visible; committed segments exist but are hidden until completion.
- **Components:** `useReader.ts`, `ReaderPage.tsx`, `ReaderSection`.
- **Cause:** completed-run-only shortcut.
- **Minimal fix:** also fetch segments of the active run (append-only, §4.3 order);
  render committed ones, marker for the rest; same pagination hook, key = active run.
- **DPM/backend:** frontend only (segments API exists).
- **Tests/DoD:** component test with mocked processing run + partial segments;
  DoD per 07.7.0 §5.3.

### D4 — Flat TOC: `heading_level` unused for hierarchy

- **Evidence:** `buildToc` flat; `TocEntry.headingLevel` dead data; flat `<ol>`;
  `heading_level` used only for the h2/h3 tag choice.
- **User effect:** long papers show an undifferentiated list — recurring video
  complaint for scientific PDFs.
- **Components:** `readerModel.ts`, TOC sidebar JSX, CSS.
- **Cause:** v0.1 scope.
### D5 — No inline figures/tables/captions in the article flow

- **Evidence:** `VisualAssetsPanel` is separate, above the text; captions live inside
  paragraph text; no V4/V5.
- **User effect:** text-only flow; figures detached from mentions — the core
  "reader" gap from the video.
- **Components:** new `documents/presentation/` (07.7.0 §2), visuals association
  (§4), frontend flow, translation CHECK migration.
- **Cause:** geometry/association pipeline not built (B6).
- **Minimal fix:** the 07.7.0 DPM plan verbatim (R1→R2→R3→R4→R5 there); never
  fabricate placement for V2 rasters.
- **DPM/backend:** full DPM dependency; migrations required (needs PostgreSQL).
- **Tests/DoD:** 07.7.0 §8 acceptance criteria + §9 metrics unchanged.

### D6 — No PDF page viewer / page navigation

- **Evidence:** no page-render endpoint (visuals router serves asset content only);
  no frontend viewer; only "с. N" chips.
- **User effect:** provenance is a dead end — original page unreachable.
- **Components:** documents page-render endpoint (pypdfium2 `render_page`, bounded
  PNG) + frontend overlay; precise anchoring needs DPM geometry, but a coarse page
  jump works with today's span `page_number`.
- **Cause:** never implemented (07.7.0 R6).
- **Minimal fix:** tier (a) now — clickable "с. N" opens rendered page N overlay
  (endpoint only, no DPM); tier (b) later — geometry-anchored highlight after R2/DPM.
- **DPM/backend:** backend endpoint (no schema change), frontend overlay.
- **Tests/DoD:** API tests (bounded size, invalid/encrypted PDF error mapping);
  DoD per 07.7.0 §6.

### D7 — Captions are not translation units

- **Evidence:** `SEGMENT_KINDS` closed (`heading|paragraph`) + DB CHECK; captions
  embedded in paragraph text.
- **User effect:** translated articles lose figure/table captions.
- **Components:** additive CHECK migration, translation module, DPM caption blocks.
- **Cause:** v0.1 scope decision.
- **Minimal fix:** 07.7.0 §5.2/§7.3 (`caption` kind); meaningful only after DPM
  captions exist.
- **DPM/backend:** DB migration — needs PostgreSQL.
- **Tests/DoD:** migration test, worker/service tests, UI tests (07.7.0 R4).

### D8 — Desktop cannot configure translation (cloud UI or local provider)

- **Evidence:** `SettingsPage.tsx` has no translation fields; `supervisor.rs`
  forwards only the three cloud `TRANSLATION_PROVIDER_*` keys, never
  `LOCAL_TRANSLATION_*`; sidecar spawns with `env_clear()`.
- **User effect:** packaged-app translation requires hand-editing
  `runtime-config.json`; T3 local provider is dev-only by construction.
- **Components:** `SettingsPage.tsx`, `supervisor.rs` (`SupervisorConfig`), Q4
  decision (07.7.0 §10.4).
- **Cause:** desktop config surface never built.
- **Minimal fix:** Q4 decision; smallest step = document `runtime-config.json`
  fields + explicitly document "local provider = dev only" (weights are not
  bundled; forwarding `LOCAL_TRANSLATION_*` only makes sense if desktop-local is
  in scope).
- **DPM/backend:** supervisor + frontend; no DB.
- **Tests/DoD:** supervisor config tests; DoD per Q4 outcome.

### D9 — Run error codes are raw, not human-explained

- **Evidence:** UI prints raw codes (`provider_configuration`, …).
- **User effect:** diagnosable but not understandable for non-developers.
- **Components:** frontend label map keyed by the closed `TranslationRunErrorCode`
  vocabulary (no backend change — codes already stable).
- **Cause:** v0.1 surfaced codes verbatim.
- **Minimal fix:** static code→RU map in `readerModel.ts`; unknown codes fall back
  to the raw string.
- **DPM/backend:** frontend only.
- **Tests/DoD:** component test per code; DoD: every known code renders a sentence.

### D10 — Stale governance docs

- **Evidence:** `AGENTS.md` calls Translation Engine "next, not started";
  `translation_design.md` header claims no code exists; `visual_assets_design.md`
  V7 half-wrong (07.7.0 §1.7/B7).
- **User effect:** wrong state for future agents/users; planning errors.
- **Components:** docs only.
- **Cause:** refresh never scheduled.
- **Minimal fix:** one docs-only change updating the three headers/statuses.
- **DPM/backend:** none.
- **Tests/DoD:** review diff; no code touched.

### D11 — T3 heavy live validation still pending

- **Evidence:** `translation_local_provider_t3.md` §5/§9 (RAM gate; Docker/PG down).
- **User effect:** real Qwen3 EN→RU output never observed end-to-end; quality rests
  on the isolated T2 benchmark.
- **Components:** environment, not code.
- **Cause:** 3.75 GB free RAM < 8 GB gate; no PostgreSQL listener on :5432.
- **Minimal fix:** run the §7 procedure when ≥8 GB RAM free and Docker/PostgreSQL up.
- **DPM/backend:** none.
- **Tests/DoD:** the eight live checks in T3 §7 pass.

---

## 4. Implementation plan R0–R5

Consolidated from 07.7.0 §8 (R0–R7) into R0–R5 per task 07.7.1; DPM/geometry/
association design text stays in 07.7.0 §2–§4/§9 (referenced, not repeated).
Priority = user-visible value per unit of risk.

| # | Stage | Scope (defects) | Depends on | DB / migrations | Key acceptance criteria |
|---|---|---|---|---|---|
| **R0** | Translation honesty & unblock UX | D1, D9; docs part of D8 | none | none | Worker-disabled state never renders as fake progress; every known run error code shows an RU explanation; dev/desktop config gaps documented (Q1 provider choice = operator action) |
| **R1** | Reader mode semantics | D2, D3 | none | none | Translation mode replaces the original per block; parallel = true side-by-side; committed segments visible during a processing run; missing-coverage marker intact |
| **R2** | TOC hierarchy | D4 | none (can parallel R1) | none | TOC nests by `heading_level`; navigation unchanged; null/jump level cases degrade gracefully |
| **R3** | PDF page jump (tier a) | D6 | none | none (endpoint tests only) | "с. N" opens the rendered original page (pypdfium2, bounded PNG); encrypted/invalid PDFs use existing error mapping |
| **R4** | DPM foundation + geometry + associations | D5 (+ prep for D7) | R0–R3 shipped; **PostgreSQL available**; 07.7.0 Q2 (Option A) and Q5 decided | new `document_presentations` table (additive); caption CHECK migration deferred to R5 | 07.7.0 R1→R2→R3 acceptance + §9 benchmark gates (Kendall τ ≥0.95 classes 1–3; no false `confirmed`; column detection ≥0.98) |
| **R5** | DPM Reader rendering + caption translation | D5 (frontend), D7 | R4 | caption CHECK migration | Reader renders DPM when present, legacy flow otherwise; captions are translation units; inline confirmed figures/captions; position anchor migration (dual-key window) |

Explicitly deferred / parked:

- **D8 (desktop settings UI / `LOCAL_TRANSLATION_*` forwarding):** blocked on Q4
  decision; smallest interim = README documentation of `runtime-config.json`
  provider fields + "local provider is dev-only" note (fold into R0 docs part).
- **D10 (doc refresh):** tiny, can ride along with R0; must not block it.
- **D11 (T3 heavy live run):** environment-gated; schedule independently of R-stages.
- **Geometry-anchored PDF highlight (D6 tier b):** after R4 geometry exists.

Sequencing rationale: R0–R3 are PostgreSQL-free and schema-free — they deliver
most of the video-derived user complaints (mode semantics, progressive
translation, TOC hierarchy, original-page access) with near-zero architectural
risk. R4 is the riskiest stage (07.7.0: benchmark gate must pass before R5
depends on geometry) and is the only stage that requires a running PostgreSQL
for migrations and integration tests.

---

## 5. Recommendation: starting point without PostgreSQL

**Start with R1 (Reader mode semantics, D2+D3).** Rationale:

1. Pure frontend — tests (`vitest` + `ReaderPage.test.tsx`) run with mocked API,
   no database, no Docker, no backend process.
2. Zero schema/API surface — cannot break contracts or migrations.
3. Highest user-visible value of the PostgreSQL-free set: it fixes the most
   complained-about Reader behavior (translation mode that never translates the
   view, invisible in-flight segments) and reuses the already-correct segment
   identity/pagination machinery.

Suggested order under the constraint: **R1 → R2 → R3 → R0 (backend unit-tested
parts) → docs (D10/D8 interim)**, with R4 deferred until PostgreSQL/Docker are
available. R0's backend half (worker-disabled warning) is also DB-free at the
unit level (service takes settings; router test uses dependency overrides), so it
can slot in before R3 if preferred — but R1 remains the safest first step.
- **Minimal fix:** client-side nesting from existing `heading_level` (indent by
  level delta); no backend change, no DPM dependency.
- **DPM/backend:** none.
- **Tests/DoD:** `readerModel.test.ts` nesting cases (null levels, jumps); DOM
  snapshot; DoD: TOC mirrors section hierarchy.