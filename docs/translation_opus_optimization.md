# ResearchOS T1-B — OPUS-MT EN→RU Optimization & Integrity Spike

> **Status:** completed spike. All numbers below were measured on the T1-A
> machine (AMD Ryzen 5 7430, 16 GB RAM, CPU-only) on 2026-12-18, in the
> isolated T1-A sandbox (`C:\Users\vladp\.researchos-spike\t1a\`). No
> ResearchOS code, dependencies, `.env`, DB or migrations were touched.
> Benchmark data (12 fragments + 2 stress fragments) is **unchanged** from
> T1-A (`fragments.json`, `stress.py`).
>
> **Verdict up front: OPUS-MT en-ru is NOT recommended for T1 integration.**
> Sentence-chunking fixes the completeness defect, but the two remaining
> defects (LaTeX/formula corruption, unreliable placeholder protection) are
> model-intrinsic and were **not** fixable without masking — and the
> CTranslate2 optimization path is broken for this checkpoint (§4). Details
> and evidence below; nothing is papered over.

---

## 1. Root cause of the T1-A text loss

T1-A observed OPUS-MT silently dropping trailing sentences in 5/12 fragments.
Diagnosis in this spike:

- **Not a length cap.** The model's `generation_config.json` carries
  `max_length=512`, `num_beams=4`; all test fragments tokenize below 512
  tokens (the 279-word stress fragment is 424 tokens). `max_position_embeddings`
  is also 512, and no fragment exceeded it in the non-stress set.
- **Beam-search / early-EOS degeneracy.** The drops occur identically with
  `num_beams=4` and `num_beams=1` (greedy): the model emits EOS after the
  first sentence(s) on out-of-domain scientific text. Measured: whole-paragraph
  generation completes only 7/14 fragments under both beam settings.
- **Sentence-level chunking fixes completeness.** Splitting each fragment into
  sentences and translating each sentence separately (`torch_chunk` config)
  produced **14/14 fragments with matching sentence counts** (e.g. the 279-word
  stress fragment: 11/11 sentences; `results_01`: both sentences restored —
  see §6 example). Cost: 2–4× more model calls, i.e. slower (§5).

**Conclusion:** the loss is a decoding behavior of the model on out-of-domain
input, not a configuration error. It is *mitigated* (not eliminated) by
chunking — per-sentence outputs can still differ in quality, and chunk
boundaries interact with cross-sentence context (the model gets no neighbors).

## 2. Placeholder protection: implemented, tested, unreliable

Implementation (`integrity.py`): before translation, formulas (`$…$`),
bracketed citations (`[3, 4]`), author-year mentions (`(Smith et al., 2021)`)
and numeric spans with unit tails are replaced by unique placeholders
(`ARG{i}ENDARG`); after translation every placeholder must appear **exactly
once, unmodified** — missing, duplicated or corrupted placeholders make the
restore **fail loudly** (never silently "restored").

Measured result across 3 protected configs (42 fragment runs):

| Config | Fragments with intact placeholders | Dominant failure |
|---|---|---|
| `torch_b4_prot` | 1/14 | duplication (`dup=1` in 9 fragments) |
| `torch_b1_prot` | 2/14 | duplication (7), deletion (4) |
| `torch_chunk_prot` | 4/14 | duplication (7), deletion (3) |

**Root cause:** Marian's SentencePiece tokenizer splits `ARG0ENDARG` into
English-looking pieces that the model then translates, deletes, or duplicates
## 3. Formula / number / citation integrity (unprotected paths)

Integrity checks (`integrity.py`, normalized decimal-comma comparison) on the
best non-protected config (`torch_chunk`, sentence-chunked greedy):

| Check | Result (14 fragments) |
|---|---|
| Sentence completeness | 14/14 fragments at ratio ≥ 0.8 |
| Numeric tokens | 8/14 fragments fully preserved; failures concentrate in formula-dense text (LaTeX mangles digits inside `$…$`) |
| Bracketed citations | 13/14 preserved; 1 failure (`references_01`) |
| Author-year mentions | 13/14 preserved; 1 name corruption («Jones» → «Johns» class errors) |
| Delimited formulas | **6/14 fully preserved — the dominant defect** |

The formula defect is model-intrinsic: the tokenizer/model treats `$` as a
currency marker («долл.»/«долл. США»), translates `\times` → «times»,
`exp` → «Exp», and drops backslashes — **inside and outside placeholders**
(placeholders only protect the exact `$…$` span when they survive, and §2
shows they usually don't). This was observed identically in T1-A and in all
T1-B configs; no configuration fixed it.

## 4. CTranslate2 optimization: attempted, broken for this checkpoint

What was tried (all in the sandbox):

1. `ctranslate2.converters.TransformersConverter` (CT2 4.9.4) under
   transformers 5.27.1 — conversion succeeded, **output degenerate**
   (repetitive garbage: «Мир привет привет мира …» for "Hello world.").
2. Same converter under transformers 4.46.3 with a narrow shim stripping the
   `dtype` kwarg CT2 4.9.4 passes — conversion succeeded, **output still
   degenerate** (repetition of «10-20 мг/кг» fragments).

Verification chain proving the breakage is in the *converted artifact*, not
the environment:

- Vocabulary verified consistent: CT2 `shared_vocabulary.json` ids match the
  tokenizer round-trip (`id160='▁He'`, `id564='▁world'`, `id3='.'`); source
  SentencePiece pieces all resolve in the CT2 vocab.
- The source weights are fine: transformers 5.x generates correctly from the
  same safetensors directory («Hello world. Numbers 10-20 mg/kg.» →
  «Здравствуйте, мир. 10-20 мг/кг.»).
- The CT2 *runtime* is fine: the Argos Translate en→ru model (also
  CTranslate2) ran correctly on this machine in T1-A.
- Likely root cause (hypothesis, not proven): the converter's `MarianMTLoader`
  (BART-family) does not faithfully capture this checkpoint's
  **static/sinusoidal position embeddings** (`static_position_embeddings:
  true` in `config.json`), producing a decoder whose attention is broken →
  repetitive degeneration.

**Consequences:** int8 quantization, thread-count sweeps (`inter_threads` /
`intra_threads`) and the CT2 speed/RAM comparison **could not be measured** —
they would measure a broken model. Recorded as a limitation, not guessed.
Alternative CT2 routes (pre-converted community weights, custom converter)
were out of scope (no extra large downloads).

## 5. Configuration comparison (measured, same session)

All configs: transformers 4.46.3, torch 2.16.0+cpu, local safetensors,
beam settings as noted, 14 fragments (12 + 2 stress). Raw JSON:
`results/opt_torch_*.json`.

| Config | Total time (14 frag) | Peak RSS | Complete (sent ≥ 0.8) | Integrity OK | Notes |
|---|---|---|---|---|---|
| `torch_b4` (T1-A baseline conditions) | 387.8 s | 435 MB | 7/14 | 3/14 | trailing-sentence drops; slow on stress frags (144 s / 133 s) |
| `torch_b1` (greedy) | 179.6 s | 433 MB | 7/14 | 3/14 | same drops, ~2× faster than b4 |
| `torch_chunk` (sentence chunked, greedy) | 388.4 s | 383 MB | **14/14** | 8/14 | completeness fixed; formulas still corrupted |
| `torch_b4_prot` | 206.2 s | 695 MB | 10/14 | 1/14 | placeholders dup/miss in 13/14 |
| `torch_b1_prot` | 99.8 s | 632 MB | 7/14 | 1/14 | same |
| `torch_chunk_prot` | 119.7 s | 618 MB | **14/14** | 2/14 | completeness fixed; placeholders dup/miss in 10/14 |

Load time 11–15 s (torch, first import included); RSS after load ≈ 265 MB
(T1-A). **Measurement-variance caveat:** identical `torch_b4` conditions
measured 105.8 s in T1-A vs 387.8 s in this session — a ~3.7× swing with no
code change on the path (differences: truncation 1024→512, local safetensors).
Treat absolute CPU timings as noisy across sessions; compare configs **within
one session only**. Thread-count effects were not isolated (out of budget);
marked unverified.

## 6. Examples (same fragment, two configs)

`results_01` — *"Treatment reduced tumor volume by 42% relative to control
(p < 0.001; n = 24). The effect persisted across doses of 10–50 mg/kg, with
no significant difference between the 25 mg/kg and 50 mg/kg groups
(p = 0.31)."*

## 7. Reproduction (Windows PowerShell, sandbox only)

```powershell
$spike = "$env:USERPROFILE\.researchos-spike\t1a"
$py = "$spike\venv\Scripts\python.exe"
Set-Location $spike
$env:HF_HUB_DISABLE_SYMLINKS_WARNING = '1'

# one-time Marian -> CTranslate2 conversion (result: broken model, §4)
& $py optimize.py convert

# configuration matrix (each run writes results\opt_<config>.json)
& $py optimize.py torch_b4
& $py optimize.py torch_b1
& $py optimize.py torch_chunk
& $py optimize.py torch_b4_prot
& $py optimize.py torch_b1_prot
& $py optimize.py torch_chunk_prot

# analysis / evidence helpers
& $py analyze.py          # per-fragment integrity + placeholder summary
& $py smoke_vocab.py      # CT2 vocabulary consistency check
```

Spike artifacts (outside the repo): `integrity.py`, `optimize.py`,
`analyze.py`, `smoke_ct2.py`, `smoke_vocab.py`, `results/opt_*.json`.
Environment note: the sandbox venv currently pins `transformers==4.46.3`
(required for the legacy checkpoint on Windows); CT2 conversion requires
`transformers==5.27.1` plus the `dtype` shim in `optimize.py convert`.

## 8. Limitations

- Quality/integrity judgments are automated proxies (normalized numeric
  multisets, citation/formula presence, sentence ratios) plus spot human
  inspection — not a full human evaluation.
- CPU timing variance across sessions is large (§5 caveat); no thread-count
  isolation was performed.
- The CT2 root cause (static position embeddings hypothesis) is explicitly a
  hypothesis; the *fact* of degenerate output is measured, the mechanism is
  not proven.
- Placeholder templates were not swept beyond `ARG{i}ENDARG` (three formats
  were defined; the chosen one was used for the matrix — alternatives remain
  untested and, given §2, unlikely to fix model-side duplication).

## 9. Conclusion

**OPUS-MT en-ru is excluded from the T1 recommended set.**

- The completeness defect is *mitigable* only via sentence chunking, at 2–4×
  latency cost and without cross-sentence context.
- The formula/LaTeX corruption is model-intrinsic, reproduces in every
  configuration, and cannot be fixed by placeholder protection (placeholders
  themselves are duplicated/deleted by the model in ~70–90% of fragments).
  Masking this with more post-processing would violate the spike's honesty
  rule and ResearchOS's preservation contract.
- The CTranslate2 int8 optimization path is unavailable for this checkpoint
  (converted artifact degenerate; verified across two transformers versions).
- Apache-2.0 licensing remains clean, so the model may stay in the Arena as a
  *bench-only* candidate for completeness of the comparison, but it must not
  be a default ResearchOS translator: on scientific text it would fail the
  existing hard-invariant validation (formulas/numbers) at a high rate.

Practical consequence for T1 planning: the local-translator slot remains
**open** — the decision now hinges on the Argos license question (T1-A §2)
and on cloud providers through the existing OpenAI-compatible provider,
which currently has no measured local defects of this class.

---

## 10. Sources

- T1-A report: `docs/translation_model_feasibility.md` (baseline measurements, Argos/NLLB license findings).
- Model card & license: <https://huggingface.co/Helsinki-NLP/opus-mt-en-ru> (Apache-2.0).
- Model config facts: `config.json` / `generation_config.json` of the downloaded checkpoint (`max_length=512`, `num_beams=4`, `static_position_embeddings=true`, `max_position_embeddings=512`).
- CT2 converter/loader behavior: installed `ctranslate2==4.9.4` (`converters/transformers.py`, `MarianMTLoader`).
- `torch_b4` (3.5 s, **second sentence lost**): «Объем опухоли сократился на
  42% по сравнению с показателем контроля (p <0,001; n = 24).»
- `torch_chunk` (20.0 s, complete): «Лечение сократило объем опухоли на 42% по
  сравнению с контролем (p <0,001; n = 24). Воздействие сохранялось в дозах
  10-50 мг/кг, при этом не было отмечено существенной разницы между 25 мг/кг
  и 50 мг/кг групп (p = 0,31).»

`formula_heavy` — `torch_chunk` (27.7 s): completeness restored, but LaTeX is
still corrupted: «$\\Delta H = -92,2 долл. США кДж/моль», «Exp(---Delta G /
RT)», «3,8 · times 10 ≥ {5} долл.» — the model-level defect from §3, unfixed
by chunking.
under beam search. The placeholder channel is therefore **not trustworthy for
this model**; per the task rule, this is recorded as a defect, not patched
with another post-processing layer. Any future integration must treat
placeholder corruption as a hard verification failure (which the spike
implementation already does), meaning most formula/citation-dense paragraphs
would be rejected — i.e. protection would mostly convert corruption into
rejections rather than into correct translations.