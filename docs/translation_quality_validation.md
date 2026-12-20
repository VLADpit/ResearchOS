# ResearchOS T2 — Translation Quality Validation (MADLAD-400-3B-MT vs Qwen3-1.7B)

> **Status:** completed spike (2026-12-19), run in **resource-assessment mode**
> per explicit user decision (see §0.1). All numbers below were actually
> measured on the target machine (AMD Ryzen 5 7430 6c/12t, CPU-only, 16 GB
> installed / ~11.9 GB visible, Windows 11, Python 3.12.15) in the isolated
> T2 sandbox `C:\Users\vladp\.researchos-spike\t2\`. No ResearchOS code,
> `pyproject.toml`, `uv.lock`, `.env`, DB or migrations were touched; no
> commit/push performed. T1-D weights reused unchanged (SHA256-verified there).
>
> Baselines: T1-A (`docs/translation_model_feasibility.md`), T1-B
> (`docs/translation_opus_optimization.md`), T1-D
> (`docs/translation_local_model_benchmark.md`).

---

## 0. Scope, environment and mode

### 0.1 Mode decision

Mid-run it became clear the machine had only ~0.6–4.5 GB free RAM (desktop
environment — VS Code, Chrome, etc. — held ~10 GB), making full-corpus
throughput benchmarks both slow (~3 h) and unrepresentative. The user
explicitly switched the task to **resource-assessment mode**:

1. system load captured in snapshots (`logs/load_snapshot_*.json`);
2. priority: peak RSS, load-time memory, stability, no-OOM operation;
3. MADLAD/Qwen3 **timings under load are flagged as not comparable to T1-D**;
4. the full three-hour benchmark was **not** run;
5. quality/integrity results (load-independent) were kept in full;
6. confirmed resource facts are separated from preliminary speed figures (§6);
7. a trustworthy throughput benchmark requires freeing ~6–7 GB RAM — recorded
   as a separate re-experiment condition (§8).

### 0.2 Software and weights

| Component | Version / ID | Verification |
|---|---|---|
| torch (CPU) | 2.16.0+cpu | T1-D venv reused |
| transformers | 4.56.2 | T1-D venv reused |
| llama.cpp | b13467 win-cpu-x64 | T1-D binaries reused |
| `google/madlad400-3b-mt` safetensors (bf16 cast) | T1-D `models/madlad400-3b-mt` | SHA256 verified in T1-D |
| `Qwen/Qwen3-1.7B` safetensors (bf16) | T1-D `models/Qwen3-1.7B` | SHA256 verified in T1-D |
| `Qwen/Qwen3-1.7B-GGUF` **Q8_0** (official, Apache-2.0) | `Qwen3-1.7B-Q8_0.gguf`, 1,834,426,016 B | SHA256 `061b54da…90cb1a` = HF LFS oid, verified |
| `rippertnt/Qwen3-1.7B-Q4_K_M-GGUF` (community, Apache-2.0 tag) | `qwen3-1.7b-q4_k_m.gguf`, 1,282,439,264 B | SHA256 `a7f6720f…59b9de` = HF LFS oid, verified |

New downloads were limited to quantized copies of the already-approved
Qwen3-1.7B (no new large models). `llama-quantize` (b13467) **refuses
requantizing Q8_0 → Q4_K_M** ("requantizing from type q8_0 is disabled"), so
the Q4 variant is the hash-verified community conversion, tested below.

### 0.3 Load conditions during measurements

Desktop environment held ~10 GB; system free RAM ranged 0.6–4.5 GB across
runs; Windows Memory Compression was active (up to ~4.5 GB). Minimum
system-available RAM observed inside runs: **Qwen3 543.9 MB**, **MADLAD
969.1 MB**. No OOM occurred; sustained paging was observed for MADLAD (§5).

---

## 1. Corpus and methodology

### 1.1 Corpus (52 fragments)

- **Regression set (12):** the original T1-A/T1-D fragments, copied verbatim
  from T1-D `fragments.json` by `make_corpus.py` (marked `regression: true`).
- **New set (40):** self-authored scientific fragments written for T2.
  - Domains (10): medicine (6), biology (2), physics (5), materials (2),
    chemistry (6), cs_ml (7), math (2), statistics (4), earth_science (6),
    t1_mixed regression (12).
  - Categories: abstract 8, introduction 6, methods 9, results 12,
    discussion 6, caption 5, formula 4, references 2 — covering formulas
    (LaTeX `$…$`), tables, numbers with units, and author-year/numeric
    citations.
- **Provenance/license:** every fragment (regression and new) is
  self-authored benchmark text; **no third-party copyrighted text** is used,
  so no external licenses attach. Recorded in `new_fragments.py` /
  `doc_paras.py` docstrings.
- **Document set (prepared, not run in resource mode):** `doc.json` — 25
  synthetic paragraphs (740 words) of a fictitious review-style document.
  The 20-paragraph corpus runs below serve as the document-level proxy
  (20 consecutive paragraphs per model in one resident process).

### 1.2 Run subset (stratified, 20 fragments)

Full-corpus runs were dropped per §0.1. The executed subset keeps all four
T1-D defect-class regression fragments plus 16 new fragments stratified
across domains:

`abstract_01, methods_01, results_01, formula_01, med_abs_01,
med_methods_01, med_results_01, bio_results_02, phy_formula_01,
phy_results_01, mat_results_01, chem_formula_01, chem_results_01,
cs_abs_01, cs_results_01, cs_table_01, math_formula_01, stat_results_01,
geo_intro_01, geo_results_01` (`subset.json`).

### 1.3 Generation configuration (identical for both models)

- Greedy decoding (`do_sample=False`, no sampling), fixed by config;
  deterministic across sessions (verified in §4.3).
- MADLAD: prompt `"<2ru> " + text`, `max_new_tokens=512`, truncation 1024
  (T1-D convention, `<2xx>` marks the target language).
- Qwen3: official chat template, **non-thinking** (`enable_thinking=False`),
  system prompt demanding verbatim preservation of numbers/LaTeX/citations,
  `max_new_tokens=512`.
- GGUF route: `llama-cli -st -rea off --temp 0 --top-k 1 --seed 13 -n 512`,
  same system prompt via `-sysf`; non-thinking enforced by `--reasoning off`
  (verified: no `[Start thinking]` blocks in output).

### 1.4 Integrity checks v2 (false-negative fixes, no weakening)

`integrity2.py` extends T1-D `integrity.py`. All normalizations apply
**symmetrically** to source and translation, so real losses still fail:

1. **Numbers:** RU grouping via space/NBSP and via dot (`13.000`→`13000`),
   decimal comma (`0,89`→`0.89`), unicode superscripts (`10⁻⁷`→`10^-7`),
   **subscripts (`CO₂`→`CO2`)** — the last fixed a phantom "missing 2" on
   `methods_01` in both T1-D and T2.
2. **Citations:** en/em-dash inside `[..]` normalized (`[15–32]`==`[15-32]`).
3. **Formulas:** whitespace collapsed and RU decimal comma localized inside
   `$…$` (`$6,02 \times 10^{-3}$` == `$6.02 \times 10^{-3}$`); command tokens
   and exponents still compared exactly.
4. **Number words:** a missing numeral 1–10 counts as resolved only when a
   curated RU word form appears at word boundaries (e.g. `5`→«пяти»);
   reported separately, never silently ignored.
5. **Author-year false positives:** a stopword filter excludes prose matches
   like "The 2023" (surname-like tokens are never filtered).

Observed effect of the fixes (recomputed offline from stored translations,
`recheck_integrity.py`): Qwen3 `methods_01` False→True; MADLAD `formula_01`
and `geo_results_01` False→True. No previously-failing fragment was flipped
without a verified localization-equivalence explanation.

---

## 2. Results

### 2.1 MADLAD-400-3B-MT (bf16, transformers, 20-fragment subset)

| Metric | Value |
|---|---|
| Strict integrity (v2) | **17/20** |
| Real failures | 3 — all **silent sentence drops** (early-EOS class) |
| Dropped fragments | `med_results_01` (1/2 sent; lost 23%, Grade 3-4), `bio_results_02` (1/2; lost 2.7-fold), `geo_intro_01` (1/2; lost CH4→4) |
| Peak RSS | **5,182.9 MB** (T1-D: 5,207 MB — consistent) |
| RSS after load | 1,006 MB (mmap; pages fault in during generation) |
| Private commit (Task Manager) | **~9.8 GB** — see §5 |
| Load time | 22.7 s (first process of the day, incl. torch import) |
| Total / median / range | 2,050.6 s / 99.9 s / 61.9–149.5 s **(under load, §0.1)** |
| Output tok/s (recomputed) | median 0.87 **(under load)** |

Expert pass (single reviewer, semantics/terminology):

- **Strong points:** better natural-science terminology than Qwen3 on this
  corpus — «SDS-полиакриламидный гель» (correct; Qwen3 produced «полимеразную»),
  «красное смещение» (correct red-shift; Qwen3: «в сторону красных длин волн»),
  «предельная прочность … 1042 МПа» (correct unit; Qwen3 rewrote MPa→ГПа),
  «постоянная равновесия» (correct; Qwen3: «кинетическая константа»),
  «ортозамещение», «альдегидный синглет».
- **Defects:** «ацетата мировила» for phorbol myristate acetate (PMA);
  «Замешательство» for perplexity; «вниз по течению» for downstream;
  «Супернанты» (calque); ε partially localized inside prose math
  («T >= L/эпсильон»); untranslated leftovers («odds ratio», «CI», «eV»,
  «nm», «NMR»); «гигатонн» coinage. Minor.

### 2.2 Qwen3-1.7B (non-thinking, bf16, transformers, 20-fragment subset)

| Metric | Value |
|---|---|
| Strict integrity (v2) | **19/20** |
| Real failures | 1 — `math_formula_01`: LaTeX rewritten (`$\epsilon = 10^{-6}$` → «ε = 10^{-6}»); value preserved, markup altered. Kept as a failure under strict rules; expert severity: low |
| Sentence drops | **0/20** |
| Peak RSS | **3,378.1 MB** (T1-D: 3,666 MB — consistent) |
| RSS after load | 349.3 MB |
| Load time | 2.34 s (weights OS-cached) |
| Total / median / range | 2,457.9 s / 114.1 s / 95.6–177.7 s **(under load, §0.1)** |
| Output tok/s (recomputed) | median 0.78 **(under load)** |

Expert pass:

- **Strong points:** fluency, correct statistics handling (Latin `p`, `SE`,
  `n` preserved), «коэффициент риска» for hazard ratio, consistent «мг/кг»
  across fragments, LaTeX verbatim on `formula_01`/`phy_formula_01`/
  `chem_formula_01` (with one boundary restructuring:
  `$R = 8.314\ \text{J}/(\text{mol}\cdot\text{K})$`).
- **Defects (genuine, recorded):**
  - «Эллекторические клетки» (`methods_01`) — reproduces the T1-D degradation
    byte-identically (§4.3);
  - semantic inversions: «Мы сжигаем 7B преподавателя» (distill → "burn"),
    «Кинетическая константа» for **equilibrium** constant (`chem_formula_01`);
  - **unit distortion:** 1,042 MPa → «1,042 ГПа» (`mat_results_01`) — passes
    automated integrity (digits intact) but is a factual error;
  - script mixing: «寿命» inside `phy_results_01`, «Перplexity» (`cs_abs_01`),
    «Перmafrost-почвы» (`geo_intro_01`);
  - terminology: «ортотипное замещение», «алдегида», untranslated «Grade 3-4».

### 2.3 Qwen3 GGUF quantization probe (llama.cpp b13467, gate fragments)

| Variant | Integrity | Gen tok/s | Wall/frag (incl. process start) | Measured peak RSS | Quality notes |
|---|---|---|---|---|---|
| **Q8_0** (official, hash-verified) | 3/3 | 2.6–4.3 | 33.6–57.5 s | 6,265–6,334 MB* | `abstract_01` **byte-identical** to the torch bf16 baseline; `formula_01` restructures units into LaTeX (values intact) |
| **Q4_K_M** (community, hash-verified) | 3/3 | 2.8–3.1 | 47.4–50.0 s | 6,155–6,285 MB* | No degeneration (contrast: community MADLAD Q4_0 was garbage in T1-D); minor degradations: «наш модель», «туморов», «в открытой версии» for "publicly available", condensed `formula_01` clause |

\* RSS as polled from the llama-cli process; includes mmap'd weight pages, so
it overstates true private footprint. Treat as an upper bound, not a
comparison figure vs the torch route.

**Same-session speed finding (valid comparison, §0.1 rule):** under the
current load, llama.cpp generated at 2.6–4.3 tok/s while the resident torch
bf16 route ran at 0.78–0.87 tok/s → **~3–5× speedup** for the GGUF route.
Cost: per-call process start (~10–20 s) unless served via `llama-server`.
Q4_K_M showed no speed advantage over Q8_0 within noise on this CPU.

---

## 3. Comparison

| Dimension | MADLAD-400-3B-MT bf16 | Qwen3-1.7B non-think bf16 | Qwen3 GGUF Q8_0 |
|---|---|---|---|
| Strict integrity (T2 subset) | 17/20 | **19/20** | 3/3 (gate) |
| Silent sentence drops | **3/20 (15%)** | 0/20 | 0 observed |
| Pooled drops (T1-D + T2) | 4/32 (12.5%) | 0/32 | — |
| LaTeX | verbatim (RU decimal localization inside `$…$` accepted by v2) | verbatim, 1 rewrite | verbatim (+ unit restructuring) |
| Expert terminology | better natural-science terms | better fluency; inversions & script mixing | ≈ baseline bf16 |
| Factual/unit distortion | none observed | 1 (MPa→ГПа) | none observed |
| Peak RSS | 5,183 MB | **3,378 MB** | ~1.8 GB weights (RSS polled 6.3 GB incl. mmap) |
| Private commit | **~9.8 GB** | not measured precisely (peak RSS 3.4 GB) | ~2–2.5 GB (expected, not fully isolated) |
| Load | 22.7 s cold-ish | 2.3 s (cached) | ~5–15 s per process |
| Speed (same session, under load) | 0.87 tok/s | 0.78 tok/s | **2.6–4.3 tok/s** |
| Resident-on-16GB feasibility (§5) | **No** (with typical desktop load) | Yes | Yes |

Quality delta significance (§4.4): the integrity difference (17 vs 19 of 20)
and the drop-rate difference (pooled 4/32 vs 0/32, one-sided Fisher
p ≈ 0.057) are **not conclusive at α = 0.05** on the current sample. No
statistical quality winner is declared; the recommendation in §7 rests on
defect-severity asymmetry (silent omission vs terminological error), the
resource envelope, and the availability of a verified speedup — with
explicit confirmation conditions in §8.

---

## 4. Error statistics and stability

### 4.1 Error classes observed (T2 subset, expert + automated)

| Error class | MADLAD | Qwen3 |
|---|---|---|
| Silent sentence/content drop | 3 fragments | 0 |
| Missing numbers (real) | 3 fragments (23, 3, 4 / 1, 2.7 / 4) | 0 |
| Missing/rewritten LaTeX (real) | 0 (after v2 fixes) | 1 (markup rewrite) |
| Unit/factual distortion | 0 | 1 (MPa→ГПа) |
| Semantic inversion | 0 | 2 («сжигаем», «кинетическая константа») |
| Terminology errors | ~3 | ~4 |
| Script mixing / foreign chars | 0 | 3 fragments (寿命, Перplexity, Перmafrost) |
| Localization inconsistency (minor) | 3 | 2 |

### 4.2 Automated vs expert layers (kept separate per task §4)

- **Automated integrity** detects: drops, missing numbers/citations/
  author-years/formulas, extra numbers. It does **not** detect semantic
  inversions, unit rewrites, or script mixing — the Qwen3 MPa→ГПа case
  passes automated checks. Expert pass is mandatory for production use.
- **Expert pass** (single reviewer, this spike): semantics, terminology,
  readability. Examples fixed in §2.
- **Readability** (subjective): Qwen3 reads more fluently; MADLAD is more
  literal but technically precise. Preference was **not** used as evidence
  of accuracy anywhere in this report.

### 4.3 Stability of repeated runs (determinism)

Regression check: for all 4 shared regression fragments, T2 translations are
**byte-identical to T1-D outputs** for both models (greedy decoding is
deterministic across sessions, different days, different memory loads):

- MADLAD: `abstract_01`, `methods_01`, `results_01`, `formula_01` — 4/4 identical.
- Qwen3: same 4 ids — 4/4 identical (including the `methods_01`
  degradation, reproduced exactly).

This is the stability evidence available in resource mode; run-to-run
variance of greedy CPU inference was not otherwise observed.

### 4.4 Statistical confidence

- Drops: MADLAD 4/32 vs Qwen3 0/32 pooled → one-sided Fisher exact
  p ≈ 0.057 — **borderline, not conclusive**.
- Strict integrity: 17/20 vs 19/20 → p ≈ 0.46 — not significant.
- Conclusion: with n = 20 per model, quality differences between the two
  models cannot be declared statistically significant. Confirming the
  observed direction requires ≥ 100 fragments per model or a paired expert
  evaluation (§8).

---

## 5. Resources: does MADLAD fit 16 GB alongside ResearchOS?

Measured facts (confirmed; load-independent where noted):

- MADLAD bf16 peak RSS: **5,183 MB** (T2) / 5,207 MB (T1-D) — consistent.
- But the process **private commit reached ~9.8 GB** (fp32 shards mmap'd +
  bf16 copy + generation workspace). On this machine (11.9 GB visible) with
  a typical desktop (~10 GB in use), free RAM fell below 1 GB and the system
  paged continuously: 61.9–149.5 s/fragment, ~0.87 tok/s, no OOM.
- Qwen3 bf16: peak RSS 3,378 MB (private commit not measured precisely);
  completed all 20 fragments under the same pressure without OOM (sys free
  min 544 MB).
- Qwen3 GGUF Q8_0: 1.83 GB weights; comfortably resident; 3–5× faster
  generation than the torch route in the same session.

**Verdict:** on a 16 GB machine running ResearchOS (API + worker +
PostgreSQL ≈ 1–2 GB) plus a normal desktop (IDE/browser), **MADLAD bf16 is
not viable as a resident translator** — the bf16 weights alone are 5.9 GB
and the fp32 checkpoint is 11.76 GB, and measured commit (~9.8 GB) leaves
no headroom alongside ResearchOS + IDE; it only ran at T1-D speeds (~30 s/
fragment) when ~6+ GB was free. It remains usable as an **offline batch**
tool behind mandatory completeness validation. Qwen3 (bf16 or GGUF Q8_0)
fits the envelope with margin.

---

## 6. Confirmed facts vs preliminary speed figures

**Confirmed (resource-level; load-independent):**

- peak RSS / commit / load-time memory for all routes (§5);
- no-OOM completion of 20-fragment runs for both models under pressure;
- determinism across sessions (§4.3);
- integrity/quality results (§2, §4);
- GGUF Q8_0/Q4_K_M availability, hashes, gate integrity (§2.3).

**Preliminary (invalid for cross-session comparison with T1-D, §0.1):**

- all per-fragment latencies, totals and tok/s for the MADLAD and Qwen3
  torch runs;
- cold/warm startup separation was **not** cleanly measured in T2 (first
  process of the day: MADLAD 22.7 s incl. torch import; Qwen3 2.3 s with
  warm OS cache). T1-D references: MADLAD load 11.9–16.1 s; Qwen3 0.55–1.31 s;
- the GGUF-vs-torch speedup (3–5×) is a **same-session** observation under
  load; absolute throughput on an idle machine is unmeasured in T2.

---

## 7. Recommendation (primary + reserve local translator)

Framed per §4.4: the quality gap is **directionally observed but not
statistically conclusive**; the recommendation combines defect severity,
the resource envelope, and verified speedup availability.

1. **Primary local translator: Qwen3-1.7B, non-thinking.**
   - Route preference: **GGUF Q8_0 via llama.cpp** (official Apache-2.0,
     hash-verified; ~3–5× faster generation than torch bf16 in-session;
     gate output byte-identical to the torch baseline) served via
     `llama-server` to amortize process start; torch bf16 as fallback where
     the llama.cpp route is unavailable.
   - Mandatory: `enable_thinking=False` / `--reasoning off`; hard-invariant
     integrity validation (integrity v2 rules) behind every run; expert
     spot-checks for the defect classes automation cannot see (unit
     rewrites, semantic inversions, script mixing — §2.2, §4.2).
   - Conditions from T1-D still apply: executor-isolated inference,
     heavy-dependency gate per AGENTS.md §2/§11.
2. **Reserve local translator: MADLAD-400-3B-MT bf16 — offline/batch only.**
   - Better natural-science terminology and verbatim LaTeX, but 12.5%
     pooled silent-drop rate and a ~9.8 GB commit make it unsuitable as a
     resident component on 16 GB alongside ResearchOS (§5).
   - If used: batch mode + mandatory completeness validation (sentence
     counts, number/citation coverage) with automatic re-translation of
     failed fragments (chunking fallback, per T1-D).
3. **Q4_K_M:** acceptable only with expert spot-checks (minor but real
   degradations, §2.3); prefer Q8_0. No speed benefit observed on this CPU.
4. **M2M100-418M** remains not recommended (T1-D §4). OPUS-MT en-ru stays
   the negative baseline; Argos stays on hold (license gate, T1-A).

---

## 8. Limitations and re-experiment conditions

**Limitations of this spike:**

- Resource-assessment mode (§0.1): all torch-route timings/tok/s are under
  desktop memory load and **not comparable to T1-D**; no full-corpus runs.
- n = 20 fragments per model; quality deltas are not statistically
  conclusive (§4.4).
- Single-reviewer expert pass; no second annotator, no inter-annotator
  agreement measurement.
- `doc.json` (25 paragraphs) prepared but not run; the 20-fragment runs serve
  as the document-level proxy. Cross-paragraph terminology consistency was
  checked expert-wise only: «мг/кг» and «опухоли» were consistent across
  Qwen3 fragments (the «туморов» slip belongs to the Q4_K_M gate output,
  §2.3).
- Chunking and generation-parameter sweeps (max_new_tokens, thread counts,
  placeholder protection) were **not** performed in T2 (deferred; T1-D data
  covers chunking necessity for M2M/OPUS only).
- bf16-vs-fp32 quality delta not isolated (same caveat as T1-D).
- GGUF RSS figures include mmap'd weight pages (§2.3 footnote).
- Qwen3 private commit was not measured precisely (only peak RSS 3,378 MB).

**Conditions for the deferred experiments (separate re-run):**

1. **Trustworthy throughput benchmark:** free ≥ 6–7 GB RAM (close browser /
   extra IDE windows), idle machine, then repeat: full 52-fragment corpus +
   `doc.json` run for both models, cold/warm startup with cleared file cache,
   3× rerun stability, thread sweep (4/6/12), and the GGUF-vs-torch speedup
   on an idle system.
2. **Statistical quality confirmation:** extend the corpus to ≥ 100 fragments
   per model (or paired expert evaluation with a second reviewer) before
   declaring a quality winner.
3. **Q4_K_M full-corpus validation** if the Q4 route is ever preferred over
   Q8_0 (currently: no speed benefit, minor quality cost).

---

## 9. Reproduction (Windows PowerShell, sandbox only)

```powershell
$spike = "$env:USERPROFILE\.researchos-spike\t2"
$py = "$env:USERPROFILE\.researchos-spike\t1d\venv\Scripts\python.exe"
$env:PYTHONIOENCODING = 'utf-8'
Set-Location $spike

# corpus assembly (regression copied verbatim from T1-D)
& $py make_corpus.py

# model runs (incremental save; safe to abort)
Start-Process $py -ArgumentList 't2_bench.py','madlad','subset' -WindowStyle Hidden `
  -RedirectStandardOutput "$spike\logs\madlad_subset.log" `
  -RedirectStandardError  "$spike\logs\madlad_subset_err.log"
Start-Process $py -ArgumentList 't2_bench.py','qwen','subset' -WindowStyle Hidden `
  -RedirectStandardOutput "$spike\logs\qwen_subset.log" `
  -RedirectStandardError  "$spike\logs\qwen_subset_err.log"

# integrity recomputation after rule updates (no model re-run)
& $py recheck_integrity.py

# GGUF quantization probe (gate = 3 fragments)
& $py bench_gguf.py q8_0 3
& $py bench_gguf.py q4_k_m 3

# aggregation + T1-D regression comparison
& $py summarize_t2.py
```

Sandbox artifacts (outside the repo): `fragments.json` (52), `doc.json` (25
paragraphs), `subset.json`, `integrity2.py`, `t2_bench.py`, `bench_gguf.py`,
`recheck_integrity.py`, `summarize_t2.py`, `make_corpus.py`,
`new_fragments.py`, `doc_paras.py`, `dl_gguf.py`, `dl_q4.py`,
`results/*.json`, `results/*_review.txt`, `logs/*`. Environment: T1-D venv
reused (torch 2.16.0+cpu, transformers 4.56.2, psutil), llama.cpp b13467.
Project `pyproject.toml`, `uv.lock`, `.env`, code and DB untouched; no
commit/push.

---

## 10. Sources

- T1-A: `docs/translation_model_feasibility.md`; T1-B:
  `docs/translation_opus_optimization.md`; T1-D:
  `docs/translation_local_model_benchmark.md`.
- HF API metadata + LFS sha256: `Qwen/Qwen3-1.7B-GGUF` (Q8_0, official),
  `rippertnt/Qwen3-1.7B-Q4_K_M-GGUF` (community, Apache-2.0 tag).
- llama.cpp b13467 CLI behavior: `-st`, `--reasoning off`, `llama-quantize`
  q8_0→q4_k_m refusal ("requantizing from type q8_0 is disabled").
- T2 sandbox: `C:\Users\vladp\.researchos-spike\t2\` (results, logs, load
  snapshots).
