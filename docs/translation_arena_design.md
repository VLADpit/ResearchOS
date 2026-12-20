# ResearchOS Translation Arena — Benchmark & Design (T0)

> **Status:** Design only. No code, migration, dependency or model change is
> made by this document. It proposes a *Translation Arena*: users compare
> EN→RU translations of the same scientific segment produced by several
> translators, pick the best one, and the system accumulates preferences into
> a model ranking. It refines `docs/translation_design.md` (the implemented
> Translation Engine contract) without changing any fixed decision.
>
> **Hard constraints carried over:** module boundary
> `src/researchos/documents/translation/`; `TranslationProvider` abstraction;
> immutable append-only artifacts; PostgreSQL-backed worker; no broker; EN→RU.
> Any local ML dependency (CTranslate2 / PyTorch / Transformers) still requires
> explicit milestone approval per `AGENTS.md` §2/§11 and is **not** assumed
> here.

---

## 1. Audit of the current implementation

### 1.1 What exists today (verified against the source tree)

| Layer | File | Contract summary |
|---|---|---|
| ORM | `documents/translation/models.py` | `TranslationRun` (mutable lifecycle: status/attempts/lease/token) and `TranslatedSegment` (immutable append-only). Segment identity `paragraph_id = sha256(canonical_json({source_extraction_id, section_id, kind, paragraph_index}))`, 64-hex. |
| Dedupe | `models.py` `uq_translation_runs_active_dedupe` | Partial unique index over `(source_extraction_id, provider_name, provider_version, model_name, input_sha256, glossary_sha256, provider_params_sha256)` `WHERE status IN ('pending','processing')`. |
| Provider contract | `providers/base.py` | `TranslationProvider` ABC: `provider_name`, `provider_version`, `model_name`, `async translate_segment(TranslationSegmentRequest) -> TranslationSegmentDTO`, `aclose()`. Providers never touch the DB. |
| Provider registry | `providers/__init__.py` `resolve_provider()` | Exact `(name, version)` match; single registered implementation: `OpenAICompatibleTranslationProvider` (`providers/openai_compatible.py`, httpx, no vendor SDK). Unknown identity ⇒ non-retryable `provider_configuration` failure. |
| Service | `service.py` | Phase A enqueue (hashes, expected segments, race-safe dedupe), per-segment Phase B (rolling `prev_translated_text` read fresh from PostgreSQL before every call), scoped read queries for the API. No transaction open during provider I/O. |
| Worker | `worker.py` | One run at a time, strictly sequential; claim/lease/heartbeat, crash recovery, bounded retries by stable error codes, completeness gate before `completed`. |
| Validation | `validation.py` | Pure functions: numeric-token grammar, citation markers, delimited formulas, glossary checks; hard invariants vs warnings split (`translation_design.md` §5). Reusable for benchmark scoring (§4.4). |
| API | `router.py` | 4 endpoints under the `/documents` prefix: `POST .../translate` (202/200 dedupe), `GET .../translations` (list), `GET .../translations/{run_id}`, `GET .../translations/{run_id}/segments` (paginated 1..100). |
| Reader (frontend) | `frontend/src/hooks/useReader.ts`, `api/translations.ts` | Polls active runs (4 s), pages through all segments of one completed run, single-run display. No comparison UI exists. |
| Tests | `tests/test_documents/test_translation_*.py` | Model/migration/service/provider/worker coverage; service tests run on the dedicated PostgreSQL test DB with a fake provider. |

### 1.2 Facts that matter for the Arena

1. **A run is already per-provider.** `TranslationRun` freezes the full
   generation identity `(provider_name, provider_version, model_name)` plus
   `input_sha256`/`glossary_sha256`/`provider_params_sha256`. Translating one
   artifact with N models is simply N runs — the existing dedupe key even
   guarantees they do not collide. **No change to `TranslationRun` is needed
   to support multiple translators.**
2. **Segments are content-addressed across runs.** `paragraph_id` depends only
   on artifact coordinates, not on the provider, so segments of different runs
   over the same artifact align 1:1 on `paragraph_id`. This is the natural
   join key for comparison and for preferences — again, no schema change.
3. **`source_text` is snapshotted verbatim** in every segment, so a comparison
   view can render source + K translations without re-reading the artifact.
4. **The provider registry is an extension point, not a closed set.** Adding a
   local provider means registering a new `(name, version)` in
   `providers/__init__.py`; existing runs are unaffected (exact-version
   resolution already handles coexistence).
5. **The worker is strictly sequential, one run at a time** (§11.1 of
   `translation_design.md`). Local CPU-bound models (Argos/Marian) inside
   `translate_segment` would block the event loop; the arena design must keep
   local inference off the async loop (executor/thread) or keep local models
   in a separate benchmark harness (§7.5).
6. **What does NOT exist:** comparison sessions, candidate grouping, user
   preferences, ratings, cost/speed telemetry, multi-model enqueue, and any
   local (non-HTTP) provider. All of these are additive (§7).

### 1.3 How to add candidates/comparison/preferences without breaking contracts

- Treat `TranslationRun` + `TranslatedSegment` as the *candidate result store*
  (unchanged). Arena concepts live in **new** tables that only *reference*
  run/segment ids (§7.1).
- Multi-model enqueue = calling the existing `POST translate` endpoint once per
  model with different provider settings, or a future additive endpoint that
  fans out; the active-run dedupe stays correct either way.
- Preferences reference `(run_id, paragraph_id)` pairs — immutable coordinates.
  Nothing existing is mutated; history is never deleted (matches §1 of
  `AGENTS.md` immutability rules and the Arena's own no-delete rule (§6.5)).
---

## 2. Audit of candidate translators

> **Verification policy:** every row below cites a primary source. Values not
> independently measured on the target machine are marked **"unverified —
> measure in T1"** and must never be quoted as fact. Target machine: AMD Ryzen
> 5 7430 (6c/12t Zen 3, no NVIDIA GPU), 16 GB RAM.

### 2.1 Comparison table

| Candidate | License (verified source) | EN→RU | Size / RAM (CPU) | Speed on target HW | Dependencies | Key limitations |
|---|---|---|---|---|---|---|
| **Argos Translate** (`argosopentech/argos-translate`) | Library: **MIT or CC0** (dual, GitHub README). **Model packages: per-package license** — converted from upstream corpora (OPUS/NLLB lineages); en→ru `.argosmodel` license **must be verified per package (T1 gate)** | Yes (offline pair packages) | Tens–hundreds of MB per pair; **unverified — measure in T1**; fits 16 GB easily in expectation | **Unverified — measure in T1**; CTranslate2 is CPU-first by design | `argostranslate` + CTranslate2; CPU default per README | Phrase-level NMT (OpenNMT transformer); weak scientific terminology and coherence; no prompt/glossary control; validation must run externally |
| **OPUS-MT `Helsinki-NLP/opus-mt-en-ru`** (Marian) | **Apache-2.0** (license tag on the HF model card) | Yes (dedicated model) | ~300 MB class download (~75–80 M params); RAM expected < 2 GB — **unverified — measure in T1** | **Unverified — measure in T1**; small transformer, CPU-viable. Model-card newstest BLEU: 31.1 (2012), 27.5 (2015), 26.4 (2016), 29.1 (2017) — **news domain, not scientific** | **PyTorch + Transformers** — out of scope per `AGENTS.md` §2 ⇒ explicit approval needed; CTranslate2-converted weights avoid PyTorch | News/tatoeba domain mismatch; no glossary; preservation not guaranteed — external validation required |
| **NLLB-200 distilled-600M** (`facebook/nllb-200-distilled-600M`) | **CC-BY-NC 4.0** (license tag on the HF model card) — **non-commercial only** | Yes (`ru_Cyrl`) | 600 M params; ≈ 2.4 GB fp32 / ≈ 1.2 GB fp16 weights; RAM plausibly 3–6 GB — **unverified — measure in T1** | **Unverified — measure in T1**; seconds-to-tens-of-seconds per paragraph expected on this CPU — borderline for the sequential worker | PyTorch + Transformers (or CTranslate2); same approval gate | NC license; heaviest local option; scientific-text gain over OPUS-MT plausible but **unverified — benchmark decides** |
| **Cloud via existing `openai_compatible.py`** (any OpenAI-compatible endpoint; "RouterAI" read as an OpenRouter-style aggregator) | Provider ToS governs output; provider code is ResearchOS's own | Yes (varies by model) | No local footprint | ~1–3 s/segment expected (`translation_design.md` §7.2 estimate — unverified) | None new; a router is a **base_url config change** | Per-token cost; text leaves the machine; rate limits; cost caps required (§7.6) |
| **Rejected for default set: 7–8 B LLMs** (Llama/Qwen/Mistral class) | — | — | Quantized weights approach the 16 GB budget shared with PostgreSQL + app | Tens of seconds/segment on this CPU — not viable for the sequential worker | PyTorch/llama.cpp — heavy | No dedicated small EN→RU *scientific* MT model with permissive license found that beats the three above on merit |

### 2.2 License conclusions (the decisive filter)

1. **OPUS-MT en-ru (Apache-2.0)** is the only local candidate whose *model*
   license is unconditionally permissive
   ([HF model card](https://huggingface.co/Helsinki-NLP/opus-mt-en-ru)).
2. **NLLB-200 distilled-600M is CC-BY-NC 4.0**
   ([HF model card](https://huggingface.co/facebook/nllb-200-distilled-600M)):
   acceptable for the current non-commercial project; must be flagged wherever
   used and excluded automatically if commercial use ever appears.
3. **Argos Translate**: the library is MIT/CC0
   ([GitHub repo](https://github.com/argosopentech/argos-translate));
   `.argosmodel` package licenses come from upstream corpora and were **not
   verifiable from primary sources during T0** — a mandatory T1 gate.
   (LibreTranslate, built on Argos, is AGPLv3 — relevant only if its server is
   ever embedded, which this design does not propose.)
4. **Cloud via the existing provider** adds no in-repo model license burden;
   obligations live in the provider's ToS.

### 2.3 Recommended evaluation set (pending T1 verification)

- **Default local candidate:** OPUS-MT en-ru (Apache-2.0).
- **Default cloud candidates:** ≥2 models via the existing OpenAI-compatible
  provider, so pairwise comparisons exist from day one.
- **Conditional:** Argos Translate (after the license check) and NLLB-200
  distilled (NC accepted) enter as *bench-only* candidates first and join the
  default set only if the benchmark (§4) does not disqualify them.

⚠️ **Approval gate:** any local ML dependency inside the app adds heavyweight
ML stack, currently forbidden by `AGENTS.md` §2/§11. T1 keeps models in a
**standalone benchmark harness** (no app dependency, no `uv.lock` change)
until the milestone is explicitly approved.
---

## 3. Benchmark corpus specification

### 3.1 Purpose and corpus size

A small, reproducible corpus of **scientific EN fragments** used to score
candidates objectively before and alongside user preferences. Target: **40–60
segments**, balanced across categories, each segment ≤ ~250 source words (one
translation unit = one paragraph, matching `translation_design.md` §4.1).

| Category | Segments | What it probes |
|---|---|---|
| Abstract | 10 | Dense terminology, compressed syntax |
| Introduction | 10 | Long-range reference, citations `(Author, year)` |
| Methods | 10 | Protocol steps, numbers + units (`mg`, `°C`, `nm`), abbreviations |
| Results / Discussion | 10 | Statistics (`p < 0.05`, ranges `10–20`), hedging language |
| Figure/table captions | 6 | Short telegraphic style, symbol labels |
| Formula/number-dense text | 6 | `6.02 × 10^23`-class scientific notation, delimited formulas |
| Bibliography-like reference text | 4 | Author-year strings, bracketed markers `[12]`, `[3, 4]` |

Domain coverage: at least 3 distinct fields (e.g. biology/biomedicine,
physics/chemistry, CS/engineering) so per-domain ratings (§6.4) have data.

### 3.2 Sourcing and licensing (no whole articles without license checks)

- **Only texts with a verifiable license** enter the corpus. Acceptable
  sources: open-access papers published under **CC-BY** (license checked per
  article on the publisher page), and **CC-BY-SA Wikipedia** science articles
  for background-style prose. Every entry records: source URL, license,
  retrieval date, `content_sha256` — the corpus is versioned like any artifact.
- **Do not use** whole articles, publisher PDFs of unknown license, or
  proprietary text. **FLORES-200 is CC-BY-NC 4.0** — optional secondary test
  set only, never redistributed by ResearchOS.
- Reference (gold) translations are **authored inside ResearchOS** (one human
  reviewer per segment, optional second reviewer for disputes) under the
  project's own license; they are *evaluation references*, not "the one
  correct translation" — scorer disagreement is reported, not punished (§4.4).

### 3.3 Format

A versioned directory (design only — not created in T0) `benchmarks/arena/`
with one JSON per segment:

```jsonc
{
  "segment_id": "sha256 of canonical content",
  "category": "abstract|introduction|methods|results|caption|formula|references",
  "domain": "biology|physics|cs|...",
  "source_text": "verbatim EN paragraph",
  "reference_translation_ru": "human RU reference",
  "invariants": {                    // optional explicit annotations
    "numeric_tokens": ["0.05", "10–20"],
    "citation_markers": ["[12]"],
    "formula_spans": ["$x^2$"]
  },
  "source": { "url": "...", "license": "CC-BY-4.0", "retrieved_at": "..." },
  "content_sha256": "..."
}
```

### 3.4 Split

- **Development split (70%)**: used while tuning prompts/glossaries — ratings
  computed on it are marked "in-sample" and discounted (§6.3).
- **Holdout split (30%)**: scored once per model version, never tuned against.
- Glossary: one shared 20–40-term EN→RU scientific glossary applied to all
  candidates that support glossaries; cloud prompts use it natively, local
  models get post-hoc glossary-consistency scoring only.

### 3.5 Quality verification procedure

1. Every candidate translates every segment with a **frozen configuration**
---

## 4. Comparison protocol

### 4.1 Blind pairwise/multi-way comparison

- A comparison session presents **2–3 candidates** for one segment, chosen from
  the current default pool (§5.4).
- Candidates are shown under **randomized opaque labels** (e.g. «Вариант A /
  Б / В»): label→model mapping is generated server-side per session with a
  CSPRNG, stored only in the session row, and **never exposed before the user
  submits** (identity revealed after the choice to avoid hindsight bias).
- Column order is also randomized; the source text is always shown once above
  the candidates.
- The user may pick exactly one candidate, or **«Ни один не неудовлетворителен»
  / «Все одинаковы»** (tie) — ties are recorded and excluded from pairwise BT
  updates but kept for diagnostics.

### 4.2 What is stored per comparison

- Chosen candidate (or tie/none), **optional free-text reason** (capped length,
  sanitized like all user input), timestamp, session label ordering (for
  post-hoc position-bias analysis), user id (or anonymous session id), domain
  and language pair of the compared segment.
- Full candidate outputs are already immutable rows (`TranslatedSegment` /
  benchmark artifacts), so the preference table stays small and append-only.

### 4.3 Objective checks tracked separately

For every candidate output, independent of user choice:

- **Preservation checks** (from `validation.py`): numeric-token multiset
  preservation, citation-marker multiset preservation, delimited-formula
  presence — pass/fail counts per model.
- **Glossary consistency** where a glossary was applied.
- **Resource telemetry** per candidate run: wall-clock time per segment, peak
  RSS of the inference process (local models), model download size, and for
  cloud calls: token counts and estimated cost (from provider usage fields;
  never from secrets).

### 4.4 Separation of preference and accuracy (explicit rule)

**A user preference is evidence of perceived quality, not of factual
translation accuracy.** The two channels never merge into one score:

| Channel | Signal | Used for |
|---|---|---|
| Subjective | BT rating from blind preferences | "which translation users like" — default-candidate selection UX |
| Objective | Preservation pass-rate, human rubric, glossary consistency | "which translation is technically faithful" — safety-relevant exclusion |

A model may rank high subjectively yet fail numeric/citation invariants; the
objective channel gates correctness-critical exclusion (§5.4), the subjective
channel ranks presentation order.

---

## 5. Rating method and exclusion

### 5.1 Bradley–Terry (primary method)

For pairwise preferences among models *m₁…m_k*, Bradley–Terry MLE
(`P(i ≻ j) = exp(βᵢ)/(exp(βᵢ)+exp(βⱼ))`) is the standard, simple and
interpretable choice. With ≤ ~10 models, direct MLE via a small optimizer
suffices; no external ranking library is required (dependencies minimal per
`AGENTS.md` §11).

**Why BT and not Elo:** Elo is sequential and order-dependent; arena data is
append-only and recomputed in batches, where BT's global MLE with confidence
intervals behaves strictly better. (TrueSkill considered and rejected as
unnecessary complexity for single-skill pairwise data.)

### 5.2 Minimum comparison counts and confidence

- **Global rating**: provisional until ≥ **30 completed comparisons** in the
  pool.
---

## 6. Architecture (proposed, additive only)

### 6.1 Entity model

```
TranslationRun (existing, unchanged)      — a translation task: artifact × provider × model
TranslatedSegment (existing, unchanged)   — immutable output of one run, keyed by paragraph_id

ArenaSession (new)        — one comparison event: segment/artifact coordinates,
                            participant runs (2–3), randomized label map (private
                            until submission), status, domain, language pair
ArenaCandidate (new)      — one translator's result inside a session:
                            session_id, run_id, paragraph_id, display_label,
                            display_position  (references existing runs; owns nothing)
ArenaPreference (new)     — the user's choice: session_id, chosen_candidate_id |
                            tie | none, optional reason (text, capped), created_at
ModelEvaluation (new)     — aggregated objective results per (model, corpus
                            version): preservation pass-rate, rubric scores,
                            chrF, telemetry (time/RSS/size/cost), computed_at
ModelRating (new)         — aggregated BT score per (model scope: global|domain,
                            language pair): score, ci_low, ci_high,
                            n_comparisons, status (active|provisional|retired),
                            computed_at
```

Design rules:

- All new tables are **append-only** except their own status/derived columns;
  nothing mutates `TranslatedSegment`; `ondelete=RESTRICT` FKs everywhere
  (history never deleted — `AGENTS.md` immutability rules).
- `ArenaCandidate` stores only references (`run_id`, `paragraph_id`) —
  translation text is never copied, so storage stays proportional to sessions.
- The label→model map lives in `ArenaSession` and is exposed by the API only
  after the preference is recorded.
- Benchmark-side candidate outputs (local models run outside the app) are
  stored as benchmark artifacts, not as `TranslationRun` rows, until local
  providers are approved (§2.3).

### 6.2 Migrations and code layout (planned, not implemented)

One additive Alembic migration `00XX_translation_arena` creating the new
tables; new files confined to `documents/translation/` (e.g. an `arena/`
subpackage: `arena_models.py`, `arena_repository.py`, `arena_service.py`,
`arena_router.py`). `TranslationRun`, `TranslatedSegment`, their
repository/service code and the existing four endpoints are untouched.

### 6.3 API (proposed additive routes, contracts to be approved)

All under the existing `/documents` scoping discipline (`document_id` scope
checks exactly as today):

| Method & path | Purpose |
|---|---|
| `POST /documents/{id}/arena/comparisons` | Create a session: pick an artifact segment (`paragraph_id`) and 2–3 completed runs (or enqueue them); returns session id + blind layout |
| `GET /documents/{id}/arena/comparisons/{sid}` | Session state; label map hidden until decided |
| `POST /documents/{id}/arena/comparisons/{sid}/preferences` | Record choice (candidate | tie | none) + optional reason; response reveals model identities |
| `GET /documents/{id}/arena/comparisons?status=open` | List sessions for a document |
| `GET /arena/ratings?domain=&lang_pair=` | Aggregated ratings (read-only, cross-document aggregate — no document data leaked) |

Fan-out enqueue (one artifact → N candidate runs) is a separate additive
endpoint `POST .../translate-multi` or a client-side loop over the existing
endpoint; either keeps the active-run dedupe semantics intact.

### 6.4 Worker impact

- Arena sessions **never create provider work by themselves**: they reference
  already-completed runs. Multi-candidate enqueues reuse the existing
  sequential worker unchanged.
- If local providers are approved later, their inference must run via
  `asyncio.to_thread`/executor so the sequential worker's lease/heartbeat
  semantics (§11.4 of `translation_design.md`) are not starved by CPU-bound
  calls; per-segment budget must be bounded so one slow local model cannot
  block document processing runs indefinitely.

### 6.5 Caching and cloud cost control
---

## 7. UX scenario (Reader)

1. User opens a translated document in the Reader (existing flow: enqueue →
   poll → segments).
2. User clicks **«Сравнить перевод»** on a paragraph (or a paragraph has
   several completed runs from different models — the badge shows the count).
3. The app checks that ≥2 completed runs cover this `paragraph_id`; if not,
   it offers to enqueue missing candidates (respecting the cloud budget).
4. A comparison panel opens: source text on top, 2–3 candidates beneath under
   labels **A / Б / В** in randomized order; model names hidden.
5. User reads, optionally expands a candidate to full-paragraph view, picks
   one (or «все одинаковы» / «ни один не подходит»), optionally types a short
   reason, submits.
6. Identities are revealed; the choice is stored; a toast shows the updated
   provisional ranking position (if the model has ≥30 comparisons).
7. A separate read-only **«Рейтинг переводчиков»** view shows per-domain and
   global BT scores with confidence intervals, objective preservation rates
   and telemetry (speed/RAM/size/cost), clearly labeled as two channels.

Frontend impact is additive: new hooks (`useArena*`) alongside existing
`useReader` hooks; no changes to existing translation polling logic.

---

## 8. Delivery stages T1–T6 (plan only)

| Stage | Scope | Exit criteria |
|---|---|---|
| **T1 — Benchmark harness & model verification** | Standalone scripts (no app dependency, no `uv.lock` change): download/verify OPUS-MT (+Argos license check, +NLLB if NC accepted); build the 40–60-segment corpus with licenses; measure size/RAM/speed on the target machine; produce verified numbers replacing "unverified" rows in §2 | Corpus versioned; license verdicts documented; measured resource table committed under `docs/` |
| **T2 — Benchmark experiments** | Translate corpus with all candidates (frozen configs); run `validation.py`-based objective checks; human rubric scoring; first objective report | `ModelEvaluation`-shaped report; go/no-go per candidate for the default pool |
| **T3 — Arena persistence + API** | Approved migration (new tables only), models/repository/service/routers, tests (unit + PostgreSQL integration), additive endpoints per §6.3 | `ruff`, `mypy`, `pytest` green; migration up/down verified; no changes to existing translation tables/endpoints |
---

## 9. Risks, limitations, readiness criteria

### 9.1 Risks

| Risk | Mitigation |
|---|---|
| Argos en→ru package license is NC or unclear | T1 gate blocks it from the default set until resolved |
| NLLB CC-BY-NC conflicts with future commercial use | Flagged in ratings/evaluations; automatic exclusion on commercialization |
| Local models block the sequential worker | Executor isolation + per-segment budgets (§6.4); local candidates stay bench-only until approved |
| Cloud cost overrun | Budget + circuit-breaker + telemetry (§6.5) |
| Rating becomes self-reinforcing / positional bias | Exploration budget, position audit, tie tracking, holdout split (§5.3–5.4) |
| Small user base ⇒ ratings stay provisional forever | Provisional thresholds honest about n; no strict ordering claimed under overlapping CIs |
| Preference ≠ accuracy misread by users | Two-channel presentation (§4.4) is a UI requirement, not just a doc rule |
| Heavyweight ML deps violate current AGENTS scope | T1/T2 harness only; in-app adoption is a separate approval gate |

### 9.2 Known limitations of this design

- No empirical speed/RAM/quality numbers exist yet — every unmeasured value is
  explicitly marked and scheduled for T1/T2; nothing here is a claim.
- BT ratings on pairwise data with few users will have wide intervals for a
  long time; the design reports honesty over decisiveness.
- Local MT models have no prompt/glossary control comparable to LLMs; glossary
  fairness across candidates is approximated (§3.4).
- The existing worker's strict sequentiality limits arena throughput; parallel
  candidate execution is deliberately out of scope for T0–T6.

### 9.3 Definition of ready (for the whole Arena, not T0)

1. T0 document approved; T1 measured numbers replace all "unverified" markers.
2. At least 2 candidates in the default pool with verified licenses and
   benchmark results.
3. Arena tables + API implemented additively with green quality gates and no
   modifications to `TranslationRun`/`TranslatedSegment` behavior.
4. Blind comparison UX shipped with tie handling and identity reveal-after-submit.
5. First BT rating computed with CIs and the retirement/exploration policy
   demonstrated on real data.
6. Cloud budget controls tested; no secrets or unlicensed text anywhere in the
   repo (`.env`, corpus sources, logs).

---

## 10. Sources (primary)

- Argos Translate library, license & CPU defaults:
  <https://github.com/argosopentech/argos-translate> (MIT/CC0 dual; OpenNMT +
  CTranslate2; CPU default, `ARGOS_DEVICE_TYPE` for GPU).
- OPUS-MT en-ru model card — license Apache-2.0, newstest BLEU table:
  <https://huggingface.co/Helsinki-NLP/opus-mt-en-ru>.
- NLLB-200 distilled-600M model card — license CC-BY-NC 4.0, 200 languages:
  <https://huggingface.co/facebook/nllb-200-distilled-600M>.
- OpenRouter quickstart (OpenAI-compatible single endpoint, hundreds of
  models, fallbacks/cost routing): <https://openrouter.ai/docs/quickstart>.
- LibreTranslate (AGPLv3, built on Argos — context only):
  <https://libretranslate.com/>.
- In-repo contracts: `docs/translation_design.md`, `docs/architecture.md` §7,
  `docs/api_design.md` §11–12, `AGENTS.md` §2/§7/§11/§13.
| **T4 — Multi-candidate enqueue + worker guards** | Fan-out enqueue endpoint or client loop; cloud budget enforcement + cost telemetry; worker unchanged or minimally extended per §6.4 | Tests for budget circuit-breaker and dedupe/cache behavior |
| **T5 — Reader comparison UI** | Blind comparison panel, preference submission, rating view per §7 | E2E happy path + tie path + budget-exhausted path |
| **T6 — Rating pipeline** | Batch BT computation (global + per-domain), bootstrap CIs, retirement/exploration policy per §5, ratings API | First rating computed from real preference data; policy tests |

Stages T3–T6 require explicit contract approval (new endpoints, new tables)
per `AGENTS.md` §7/§13. Local providers inside the app remain a separate,
still-unapproved milestone (§2.3 gate).

- **Result caching:** the existing run dedupe *is* the cache — an identical
  (artifact, provider, model, params, glossary) request returns the existing
  run. Arena sessions must additionally cache "already compared" state:
  `(paragraph_id, candidate run ids)` uniqueness prevents paying twice for the
  same comparison inputs.
- **Cloud budget:** per-session caps on candidate count; a global monthly
  token/cost budget setting for cloud candidates (enforced at enqueue, not
  mid-call); cost telemetry from provider usage fields persisted in
  `ModelEvaluation`; circuit-breaker that suspends cloud candidates when the
  budget is exhausted, leaving local candidates in the pool.
- Local-model results are cached by the same run dedupe; no per-call fees.
- **Per-domain rating**: provisional until ≥ **20 comparisons in that domain**;
  below that only the global score is shown.
- Every rating is reported with a **bootstrap 95% confidence interval**;
  overlapping intervals are treated as "statistically tied" — no strict order
  is claimed between them.

### 5.3 Protection against random/positional wins

- Position-bias audit: after each batch, compare win rates by display column;
  a candidate winning >60% purely via column position triggers a randomization
  review.
- Tie/abstention rates tracked; a candidate with >30% ties is flagged (outputs
  too similar to discriminate, or degenerate).
- In-sample (development-split) preferences are discounted or excluded from
  holdout-based ratings.
- One user's repeated votes on near-identical segments count once per
  (segment, model-pair) — dedupe at aggregation time.

### 5.4 Exclusion (retirement) — non-destructive

A candidate is **retired from the default pool** (never deleted) when:

1. Its BT score's 95% CI upper bound is below the pool median for ≥ 2
   consecutive evaluation batches (subjective channel), **or**
2. Its objective preservation pass-rate is significantly below the pool (e.g.
   fails numeric/citation invariants on > 2× the pool rate on holdout) —
   the objective channel can retire regardless of subjective score.

Retired candidates: remain in all history, remain re-evaluable on demand, and
can be re-admitted if a later batch reverses the evidence.
**Anti-self-reinforcement:** every N batches (e.g. quarterly), retired and
low-ranked candidates are re-injected into ≥ 10% of new comparisons
(exploration budget), and the candidate list is reviewed against new
models/releases so the ranking cannot become a closed loop.
   (model version + parameters recorded, mirroring §8.2.1 provenance).
2. **Automated objective checks** reuse the pure functions of
   `documents/translation/validation.py` (numeric grammar, citation markers,
   delimited formulas) applied to candidate output vs source — the same
   hard-invariant logic the production pipeline enforces, run offline.
3. **Human review**: blind rubric scoring (§5) on a 1–5 scale for
   adequacy/fluency/terminology, two reviewers where feasible.
4. **Reference-based metrics** (chrF, BLEU vs the human reference) are
   computed but treated as *weak signals only* — reference-based metrics
   correlate poorly with human judgment on scientific text.