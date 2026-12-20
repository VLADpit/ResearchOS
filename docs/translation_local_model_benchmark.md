# ResearchOS T1-D — Local Translation Model Benchmark

> **Status:** completed spike (2026-12-19). All numbers below were **actually
> measured** on the target machine (AMD Ryzen 5 7430, 6c/12t, CPU-only,
> ~12.5 GB visible RAM, Windows 11, Python 3.12.15), in the isolated T1-D
> sandbox `C:\Users\vladp\.researchos-spike\t1d\`. No ResearchOS code,
> `pyproject.toml`, `uv.lock`, `.env`, DB or migrations were touched.
> Benchmark data (12 fragments + 2 stress fragments) is unchanged from T1-A
> (`fragments.json`, integrity checks from `integrity.py`). All downloaded
> weights verified by SHA256 against HF LFS ids.
>
> Baselines: T1-A (`docs/translation_model_feasibility.md`) and T1-B
> (`docs/translation_opus_optimization.md`). OPUS-MT en-ru remains the negative
> baseline (excluded at T1-B); Argos remains on hold (license gate failed at T1-A).

---

## 0. Scope and order

Benchmark order (strict): 1) MADLAD-400-3B-MT → 2) M2M100-418M → 3) Qwen3-1.7B.
Gate set per model: 3 identical fragments (`abstract_01`, `results_01`,
`formula_01` — coverage of numbers/units, completeness, LaTeX). Models that pass
technical + integrity gates are extended to the full 12 fragments; models with
critical content loss or resource problems are not extended.

## 1. Licenses (verified 2026-12-18, HF API / model cards)

| Component | License | Verification source |
|---|---|---|
| `google/madlad400-3b-mt` weights | **Apache-2.0** | model card front-matter `license: apache-2.0`; HF API tag `license:apache-2.0` |
| `mtsdurica/madlad400-3b-mt-Q4_0-GGUF` (community conversion) | Apache-2.0 (tag), `base_model: google/madlad400-3b-mt` | HF API tags |
| `facebook/m2m100_418M` | **MIT** | HF API `cardData.license: mit` + tag `license:mit` |
| `Qwen/Qwen3-1.7B` | **Apache-2.0** | HF API tag `license:apache-2.0` |
| Runtime: torch 2.16.0+cpu, transformers 4.56.2, psutil, llama.cpp b13467 (MIT), hf_xet | permissive | project pages |

## 2. Formats & CPU-inference options assessed (pre-download)

### MADLAD-400-3B-MT (`google/madlad400-3b-mt`)

- Official weights: `model.safetensors`, **11,761,587,872 bytes, F32**, 2.94 B params.
  fp32 in RAM (~11.8 GB) does not fit the 12.5 GB visible budget with any headroom.
- Official repo ships **GGUF quantizations**: `model-q2k.gguf` (965,486,240 B),
  `model-q3k.gguf` (1,264,101,024 B), `model-q4k.gguf` (1,654,597,280 B).
- Community GGUF: `mtsdurica/madlad400-3b-mt-Q4_0-GGUF` (1,728,363,584 B,
  apache-2.0, llama.cpp-tagged), `MisterAI/madlad400-3b-mt-Q4_K_M-GGUF`
  (1,858,130,016 B), CTranslate2 int8 variants exist (`Heng666/madlad400-3b-ct2-int8`)
  but were not used (T1-B showed CT2 conversions can silently degenerate).

**Measured GGUF findings (llama.cpp b13467 win-cpu-x64, greedy, seed 13):**

- Official `model-q4k.gguf` (SHA256 verified `ea6e5531…`): **fails to load** —
  `gguf_init_from_reader: tensor name 42 is too long: 68 >= 64`. The official GGUF
  files keep long HF tensor names that current llama.cpp rejects. (Consistent with
  the unanswered "How to use the gguf files?" discussion on the model repo.)
- Community `madlad400-3b-mt-q4_0.gguf` (mtsdurica, SHA256 verified `e1ab52bd…`):
  **loads and runs** (Q4_0, ~3.0 tok/s generation on this CPU) but output is
  **degenerate garbage** («|||תזתזתז…» for "Hello world. Numbers 10-20 mg/kg.") —
  the conversion artifact is broken, not the runtime.

**Decision:** benchmark MADLAD only via the official safetensors weights loaded
into transformers with **bfloat16** cast on CPU (≈5.9 GB weights in RAM;
load-time RAM cost measured below). This is the only verified-correct route.

## 3. MADLAD-400-3B-MT — measurements

**Route used:** official `model.safetensors` (SHA256 `66ff5f8f…a76d4`, matches HF
LFS id) loaded via transformers 4.56.2, `dtype=torch.bfloat16` on CPU.
Prompt convention: the `<2xx>` prefix marks the **target** language — input is
`"<2ru> " + text` (verified: `"<2en>"` makes the model echo English).

**Quantization investigation (task requirement):**

| Variant | Size | Result on this machine |
|---|---|---|
| official `model.safetensors` F32 | 11.76 GB | downloaded; bf16 cast in RAM (only verified-correct route) |
| official `model-q2k/q3k/q4k.gguf` | 0.97/1.26/1.65 GB | **unusable** — llama.cpp b13467 rejects: `tensor name too long (68 >= 64)` |
| community `mtsdurica/…-Q4_0-GGUF` | 1.73 GB | loads (~3 tok/s) but **degenerate output** («|||תזתזת…») — broken conversion |

**Performance (bench_madlad_torch.py, greedy, max_new_tokens=512, truncation 1024):**

| Metric | Value |
|---|---|
| Load time | 11.9–16.1 s (first import included) |
| RSS after load | 170–635 MB (safetensors mmap; pages fault in during generation) |
| **Peak RSS (12-fragment run)** | **5,207 MB** (~42% of visible RAM) |
| Gate fragments | abstract_01 20.4–30.8 s; results_01 24.2–31.2 s; formula_01 38.6–43.9 s |
| Full 12 fragments | **365.6 s total**, 23.4–43.9 s per fragment |
| Stress: 279-word fragment | **288.1 s, output complete** (552 input tokens) |
| Stress: formula-heavy | 110.7 s |

**Quality/integrity (12 fragments, strict T1-A rules):**

- Completeness: 11/12 fragments fully complete. **One real content loss:**
  `abstract_02` — first sentence ("Climate feedback loops amplify regional
  warming…") silently dropped (ratio 0.5).
- Numbers/units: preserved throughout with RU localization (`0,89 Å`, `13 000 г`,
  `10–50 мг/кг`). Strict-check misses (`13.000`, `1,3×10⁻⁷`) are normalization
  false negatives — values present in RU format.
- **LaTeX: preserved essentially verbatim** — `$k = A \exp(-E_a / RT)$`,
  `$6.02 \times 10^{-3}$`, `\Delta`, `\exp`, `\times` intact on all fragments and
  both stress fragments (contrast: OPUS-MT corrupted these in every config, T1-B §3).
- Citations/author-year: preserved (`[3, 4]`, `[15–32]`, `(Smith et al., 2019;
  Jones & Lee, 2021)`).
- Terminology: good; occasional literal calques.
- Strict integrity score: 10/12 (failures analyzed above: 1 real drop, 2
  localization false negatives).

**Verdict: MADLAD-400-3B-MT PASSES technical + integrity gates** (with the
single-sentence-drop caveat on `abstract_02` — the same early-EOS class of
defect as OPUS-MT but at ~1/5 the rate and without LaTeX corruption).

## 4. M2M100-418M — measurements

**Route:** official `facebook/m2m100_418M` standard 418M checkpoint
(`pytorch_model.bin`, SHA256 `d907ea45…87ed1`, size/hash-exact), transformers
4.56.2 fp32 CPU. Language codes are `en`/`ru` for this tokenizer.
**Critical API fact:** `forced_bos_token_id` must be passed to `generate()`
explicitly — without it the model outputs arbitrary languages (observed:
Portuguese/Vietnamese output for EN→RU in the first stress run; those results
were discarded and re-run).

**Performance (same-session comparison only; T1-B §5 timing caveat applies):**

| Config | Gate results | Full 12 | Peak RSS |
|---|---|---|---|
| beam=4 whole-paragraph | abstract 1/3 sent (**drops**), results 2/2, formula 2/2; 12.2–21.3 s | not run (gate failed completeness) | 2,338 MB |
| greedy (b1) whole-paragraph | abstract 1/3 (**drops**), results 2/2, formula 1/2 (**drops**); 4.1–8.7 s | not run | 2,250 MB |
| sentence-chunked greedy | 3/3, 2/2, 2/2; 6.6–9.1 s | **93.2 s total**, all 12 complete | **2,252 MB** |

Load 0.8 s (OS-cached weights), RSS after load 372 MB. Stress: 279-word 68.4 s
(complete), formula-heavy 20.6 s.

**Quality/integrity (chunk config, 12 fragments):**

- Completeness: 12/12 with chunking (same fix pattern as OPUS-MT T1-B §1);
  whole-paragraph mode drops sentences under both beam settings.
- Strict integrity: **8/12**. Failures: `methods_01` (`13 000` false negative),
  `results_02` ("fewer than 5 words" → «менее пяти слов» — value as word),
  `formula_01` (**real loss**: `$1.3 \times 10^{-7}$` absent), `references_01`
  (`[15–32]` → `[15-32]`, en-dash→hyphen).
- **LaTeX partially corrupted**: `\approx` → «\около», `\times` → «\час» inside
  `$…$` (observed in gate chunk and formula_heavy stress) — same defect class as
  OPUS-MT, though milder (`\exp`, `\Delta` usually survive).
- Terminology weak/literal: «весы» for weights, «Архений» for Arrhenius,
  «Супернататы», «двойное соотношение шансов», «учитывая биас публикации».

**Verdict: M2M100-418M PASSES technical gates but NOT the quality gate for
scientific text** — real formula loss, partial LaTeX corruption, weak
terminology; completeness only via per-sentence chunking (~4× more calls).

## 5. Qwen3-1.7B — measurements

**Route:** official `Qwen/Qwen3-1.7B` (shards `model-00001-of-00002.safetensors`
SHA256 `169ad53e…0ed5`, `model-00002-of-00002.safetensors` SHA256 `912becff…f9`,
both hash-exact), transformers 4.56.2, `dtype=torch.bfloat16` CPU. Chat template
via `apply_chat_template`; **non-thinking** via `enable_thinking=False`; system
prompt instructs verbatim preservation of numbers/LaTeX/citations; greedy
(`do_sample=False`), max_new_tokens=512 (non-think) / 2048 (think).

**Performance:**

| Metric | Value |
|---|---|
| Load time | 0.55–1.31 s (cached shards) |
| RSS after load | ~348 MB (mmap) |
| **Peak RSS** | **3,666 MB** (12-frag) / 3,556 MB (think) |
| Gate (non-think) | 33.3 / 31.9 / 39.7 s |
| Full 12 (non-think) | **953.4 s total**, typical 27.5–44.4 s; one outlier 576.0 s (abstract_01 re-run; host-level noise — T1-B §5 caveat) |
| Stress: 279-word | 245.0 s, complete, formulas preserved |
| Stress: formula-heavy | 88.6 s |
| Thinking (3-frag set) | abstract_01 422.3 s; results_01 30,687.9 s wall (host sleep/hibernation included — reported as measured, flagged unreliable); formula_01 207.3 s |

**Quality/integrity (non-thinking, 12 fragments):**

- Completeness: 12/12.
- Strict integrity: **11/12** — only `methods_01` fails, and it is a genuine
  quality degradation («Эллекторические клетки» for "Cells", missing token `2`).
- **LaTeX: best of all three models.** `\exp`, `\times`, `\Delta`, `\approx`,
  `10^{5}` verbatim on gate and stress. Only span *boundary* restructuring
  observed (`$K \approx 3.8 \times 10^{5}$`) — content identical.
- Terminology strong: «Аррениуса», «супернатанты», «доменная адаптация», Latin
  `p`/`n` preserved in statistics.
- **Thinking mode: not suitable.** Reasoning blocks inflate output (sentence
  ratios 26–50 vs 2–3), minutes per fragment, semantic drift ("Treatment" →
  «Облучение»), LaTeX **rewritten** into equivalent-but-different forms
  (`\exp\left(-\frac{E_a}{RT}\right)`, `6,02`) — fails verbatim preservation.

**Verdict: Qwen3-1.7B (non-thinking) PASSES technical + integrity gates** —
best integrity and terminology of the three; latency is the main cost.

## 6. Comparison with baselines (OPUS-MT, Argos)

Same 12+2 fragment corpus and integrity rules as T1-A/T1-B. OPUS-MT numbers
from T1-B §5 (`torch_chunk` best config); Argos from T1-A §3–5 (on hold,
license gate).

| Model | Completeness (whole-para) | Complete (chunked) | Strict integrity | LaTeX | Terminology | Peak RSS | 12-frag time |
|---|---|---|---|---|---|---|---|
| **Argos** (hold) | 12/12 | — | best of T1-A pair | verbatim | literal but sound | 540 MB | 64.0 s |
| **OPUS-MT** (negative baseline) | 7/14 | 14/14 | 8/14 | **corrupted in every config** | fluent, occasional errors | 383–706 MB | 388.4 s |
| **MADLAD-3B bf16** | 11/12 (1 drop) | not needed | **10/12** (1 real drop + 2 false negatives) | **verbatim** | good | **5,207 MB** | 365.6 s |
| **M2M100-418M** | drops (b1 & b4) | 12/12 | 8/12 (1 real formula loss) | partially corrupted | weak | 2,252 MB | 93.2 s |
| **Qwen3-1.7B non-think** | 12/12 | — | **11/12** (1 real degradation) | **verbatim (best)** | **strong** | 3,666 MB | 953.4 s |

Key contrasts:

- The T1-B "formula corruption is model-intrinsic for Marian" finding does
  **not** generalize: MADLAD and Qwen3 preserve LaTeX verbatim on the same
  fragments where OPUS-MT produced «долл. США»/«Exp»/«times».
- Sentence-dropping (early EOS) reproduces on OPUS-MT and M2M100 (both fixed
  only by chunking) and occurs rarely on MADLAD (1/12); Qwen3 showed none.
- Placeholder-protection experiments are out of scope here (T1-B §2 showed the
  channel untrustworthy for Marian); the LLM-class models copy protected
  constructs naturally, but that was not swept — recorded as unverified.

## 7. Verdict for the Translation Arena

1. **Qwen3-1.7B (non-thinking, Apache-2.0) — recommended local candidate.**
   Best integrity (11/12 strict; only one genuine degradation), verbatim LaTeX,
   strong scientific terminology, fits RAM (peak 3.7 GB). Conditions:
   `enable_thinking=False` mandatory; executor-isolated inference
   (arena design §6.4); 27–45 s/paragraph latency budget; heavy-dependency
   gate (PyTorch/Transformers) still applies per AGENTS.md §2/§11. Thinking
   mode excluded (drift + rewrite + minutes/fragment).
2. **MADLAD-400-3B-MT (Apache-2.0) — viable second local candidate.**
   Verbatim LaTeX, good terminology, complete on stress; but 5.2 GB peak RSS,
   ~30 s/fragment, and an observed silent sentence drop → must sit behind the
   existing hard-invariant validation. No working GGUF/int8 route on this
   machine (official GGUF unloadable; community Q4_0 degenerate) — integration
   would mean the 11.76 GB fp32 checkpoint cast to bf16, which is a heavy
   artifact for packaging.
3. **M2M100-418M — not recommended.** Fastest and lightest, but fails the
   scientific-text quality gate (formula loss, `\times`/`\approx` corruption,
   weak terminology) and needs chunking for completeness — no advantage over
   the negative baseline it would replace.
4. **OPUS-MT en-ru** stays the negative baseline (T1-B); **Argos** stays on
   hold pending the license decision (T1-A §2) — its measured numbers remain
   the quality/speed reference for any re-test.

Suggested Arena pairing: ≥1 cloud provider (existing OpenAI-compatible path) +
**Qwen3-1.7B non-thinking** as the first local slot, with MADLAD as an optional
third local slot if the 5.2 GB footprint is accepted. All conclusions rest on a
single-reviewer pass over 12 self-authored fragments — the T2 corpus (40–60
licensed segments) must confirm before any integration decision.

## 8. Limitations

- Single-reviewer qualitative pass; strict integrity rules count RU decimal
  localization as "missing" (production `validation.py` normalizes this —
  false negatives are called out per-fragment above).
- CPU timing variance is large across sessions and even within this session
  (576 s outlier; think-mode wall time polluted by host sleep) — compare
  configs within one session only (T1-B §5).
- Qwen3 was run in bf16 (not fp32) to fit RAM; bf16-vs-fp32 quality delta not
  isolated. MADLAD likewise bf16-cast from official fp32 weights.
- Qwen3 GGUF/int8 quantization was not measured (out of budget); only the
  official bf16 safetensors route.
- Thread-count tuning, hard memory capping, and placeholder-protection sweeps
  were not performed (same honest gaps as T1-A/T1-B).

## 9. Reproduction (Windows PowerShell, sandbox only)

```powershell
$spike = "$env:USERPROFILE\.researchos-spike\t1d"
$py = "$spike\venv\Scripts\python.exe"
$env:PYTHONIOENCODING = 'utf-8'
Set-Location $spike

# MADLAD (official safetensors -> bf16)
& $py bench_madlad_torch.py 3      # gate
& $py bench_madlad_torch.py 12     # full
& $py stress_madlad_torch.py

# M2M100-418M
& $py bench_transformers.py m2m b4 3
& $py bench_transformers.py m2m b1 3
& $py bench_transformers.py m2m chunk 12
& $py stress_m2m.py

# Qwen3-1.7B
& $py bench_transformers.py qwen nothink 3
& $py bench_transformers.py qwen nothink 12
& $py stress_qwen.py
& $py bench_transformers.py qwen think 3
```

Sandbox artifacts (outside the repo): `bench_madlad_torch.py`,
`bench_transformers.py`, `bench_madlad.py` (llama-cli route), `stress_*.py`,
`dl_resume.py`, `fragments.json`, `integrity.py`, `results/*.json`, `logs/*`.
Environment: isolated venv, torch 2.16.0+cpu, transformers 4.56.2, psutil,
sentencepiece, hf_xet; llama.cpp b13467 win-cpu-x64 prebuilt binaries.
Project `pyproject.toml`, `uv.lock`, `.env`, code and DB untouched.

## 10. Sources

- T1-A: `docs/translation_model_feasibility.md`; T1-B: `docs/translation_opus_optimization.md`.
- HF API model metadata (licenses, file sizes, LFS sha256): `google/madlad400-3b-mt`,
  `facebook/m2m100_418M`, `Qwen/Qwen3-1.7B`, `mtsdurica/madlad400-3b-mt-Q4_0-GGUF`.
- MADLAD model card (Apache-2.0; `<2xx>` target-language token convention).
- llama.cpp b13467 release binaries; GGUF reader error `tensor name too long: 68 >= 64`.
- In-repo: `docs/translation_arena_design.md` §2/§6.4, `docs/translation_design.md` §4–5/§10.