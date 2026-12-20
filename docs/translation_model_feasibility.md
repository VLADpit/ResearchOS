# ResearchOS T1-A — Local Translation Model Feasibility Spike

> **Status:** completed spike. All numbers below were **actually measured** on
> the target machine on 2026-12-18; nothing is estimated unless explicitly
> marked. No ResearchOS application code, `pyproject.toml`, `uv.lock`, `.env`,
> database or migration was touched. All spike artifacts live outside the
> repository in `C:\Users\vladp\.researchos-spike\t1a\`.
>
> **Test machine:** AMD Ryzen 5 7430 (6c/12t, CPU-only, no NVIDIA GPU
> available), 16 GB RAM, Windows 11, Python 3.12.15, isolated venv created
> with `uv venv` (dependencies installed with `uv pip install --python
> <spike-venv>`, the project environment was not modified).

---

## 1. What was tested

| Candidate | Version tested | Availability |
|---|---|---|
| Argos Translate EN→RU | library `argostranslate` (current PyPI), package `translate-en_ru` v1.9 (195.7 MB `.argosmodel`, 214 MB `model.bin`) | downloaded from argos-net.com via the official package index |
| OPUS-MT EN→RU | `Helsinki-NLP/opus-mt-en-ru` (306,991,893-byte `pytorch_model.bin`, ~77 M params, commit `bb09c99d`) | downloaded from Hugging Face |
| NLLB-200 distilled-600M | **not downloaded** — CC-BY-NC 4.0 requires separate justification (task constraint); not justified by this spike | — |

Corpus: 12 self-authored scientific fragments (abstract, introduction,
methods, results, discussion, caption, formula-dense, references — with
numbers, units, LaTeX formulas, citation markers) plus 2 stress fragments
(279-word dense paragraph; 105-word formula-heavy paragraph). Full text in
`fragments.json` / `stress.py` in the spike directory.

---

## 2. Licenses (verified)

| Component | License | Verification source | Verdict |
|---|---|---|---|
| `argostranslate` (code) | MIT **or** CC0 (dual) | <https://github.com/argosopentech/argos-translate> (repo README/license badge) | Clean for integration |
| Argos `translate-en_ru` v1.9 weights | **No license field anywhere.** The official package index (<https://raw.githubusercontent.com/argosopentech/argospm-index/main/index.json>) has only version/URL fields. The package's own `README.md` lists training corpora with **mixed and partly restrictive licenses**: ParaCrawl v8 (CC0), Tatoeba (CC-BY 2.0 FR), WikiMatrix/CCMatrix/GlobalVoices/MultiUN/News-Commentary/OpenSubtitles/TED (attribution/citation requirements), and **QED — "made public for RESEARCH purpose only … All rights reserved"** | inspected in the installed package: `models/packages/translate-en_ru-1_9/{metadata.json,README.md}` | **Unresolved.** Derived weights embed at least one research-only, all-rights-reserved corpus (QED) plus attribution-requiring corpora. Cannot be certified freely redistributable/commercially usable. |
| `Helsinki-NLP/opus-mt-en-ru` weights | **Apache-2.0** | <https://huggingface.co/Helsinki-NLP/opus-mt-en-ru> (license tag on the model card, re-checked during the spike) | Clean |
| `transformers`, `sentencepiece`, `torch` (CPU), `ctranslate2`, `psutil` | Apache-2.0 / BSD / custom-permissive (see each project) | standard project pages | Clean |

**Conclusion:** the only local candidate with an unconditionally clean model
license is **OPUS-MT en-ru**. Argos en→ru is technically excellent but its
weight license is contaminated (QED research-only + attribution corpora);
integration is blocked pending a license decision. NLLB-200 was not
downloaded (CC-BY-NC 4.0, out of spike scope).
Runtime stack: `torch 2.16.0+cpu`, `transformers 4.46.3` (pinned — see §6),
`sentencepiece`, `psutil`, `ctranslate2` (via argostranslate).
---

## 3. Measured performance (CPU, target machine)

Measured with `bench.py` (per-fragment wall clock, `psutil` process RSS);
raw JSON in `results/opus.json` and `results/argos.json`.

| Metric | Argos Translate | OPUS-MT (transformers, beam=4) |
|---|---|---|
| Model/package download size | 195.7 MB (`.argosmodel`) | ~307 MB (`pytorch_model.bin`; +563 MB after our safetensors re-save with duplicated tied embeddings) |
| Load time (incl. warm-up call) | **4.87 s** | **3.18 s** |
| Process RSS after load | 531.7 MB | 265.2 MB |
| Peak RSS during 12-fragment run | **540.4 MB** | **661.5 MB** |
| Total time, 12 fragments | **63.98 s** | **105.83 s** |
| Mean per fragment | ~5.3 s | ~8.8 s |
| Per-fragment range | 3.0–8.1 s | 2.9–17.1 s |
| Long fragment (279 words) | 44.92 s, output complete | 89.49 s, **output degenerate + truncated** (§5) |
| Formula-heavy fragment (105 words) | 17.36 s | 39.57 s |

Both models fit 16 GB RAM with a wide margin (peak < 0.7 GB, i.e. < 5% of
available memory; PostgreSQL + the app + a browser remain comfortably
co-resident). Speed is the real constraint: 3–17 s per paragraph on this CPU
means the existing strictly-sequential translation worker would spend minutes
on a typical article section — acceptable only with executor isolation and
per-segment budgets (`translation_arena_design.md` §6.4).

**Memory-limit caveat (honest limitation):** Windows cannot easily impose a
hard RSS cap on a single process without job objects/containers, so a strict
"works under X GB" test was not run. What was measured instead: peak RSS
under normal operation for both models (table above). Under a hypothetical
4 GB cap both would still fit; this is an inference from the measured peaks,
not a measurement.

## 4. Quality on the 12-fragment corpus (human inspection, single reviewer)

Qualitative scoring (no BLEU — self-authored fragments have no references);
criteria: terminology, meaning completeness, numbers/units, formulas,
citation markers, readability. Full outputs: `results/argos.txt`,
`results/opus.txt`.

### 4.1 Summary

| Criterion | Argos | OPUS-MT |
|---|---|---|
| Completeness (all sentences translated) | **12/12 complete** | **7/12 — drops trailing sentences** in 5 fragments (intro_02, results_01, discussion_01, caption_01; long stress fragment degenerates) |
| Terminology | Mostly correct literal renderings; occasional calques («предыдущее состояние техники» for "state of the art", «пакетные эффекты» for "batch effects") | Fluent but occasionally wrong: «сверхъестественные клетки» for "supernatants", «откорректировали модель» for "fine-tuned" |
| Numbers/units | Preserved; RU decimal comma (`0,89`); units sometimes spaced («° C», «мм рт. ст.») | Preserved on short fragments; **lost entirely with the dropped sentences** |
| LaTeX formulas | **Preserved nearly verbatim** (`$k = A \exp(-E_a/RT)$` intact; minor token-spacing noise like `E a`) | **Corrupted**: `$` → «долл.»/«долл. США», `\times` → «times», `exp` → «Exp», backslashes lost |
| Citation markers | `[3, 4]`, `[15-32]`, `(Smith et al., 2019)` preserved | Mostly preserved where sentences survive; «Jones» → «Johns» once |
| Readability | Acceptable, literal | More fluent per surviving sentence |

### 4.2 Representative example (results_01)

Source: *"Treatment reduced tumor volume by 42% relative to control (p <
0.001; n = 24). The effect persisted across doses of 10–50 mg/kg, with no
significant difference between the 25 mg/kg and 50 mg/kg groups (p = 0.31)."*

- **Argos (complete):** «Лечение уменьшило объем опухоли на 42% относительно
  контроля (р < 0,001; n = 24). Эффект сохранялся в дозах 10-50 мг/кг без
  существенной разницы между группами 25 мг/кг и 50 мг/кг (р = 0,31).»
- **OPUS-MT (second sentence dropped):** «Объем опухоли сократился на 42% по
  сравнению с показателем контроля (p <0,001; n = 24).» — **the dose-response
  result and the p = 0.31 comparison are simply gone.**

For a research-reading product, silent sentence loss is disqualifying-grade
## 5. Stress tests (long & formula-dense fragments)

Automated check (`stress.py`): numeric-token and `$...$`-formula presence,
verbatim comparison (strict — decimal-comma localization counts as "missing"
by construction; the production `validation.py` normalizes this properly).

| Check | Argos | OPUS-MT |
|---|---|---|
| 279-word fragment: output completeness | Complete to the final sentence | **Degenerates mid-text** («…в отношении к опу опу опух опух (FDRA < 0; log2FFC >).») and stops |
| 279-word fragment: numeric tokens found in output | 34 (all values present, comma-localized) | 20 of 32 (many lost with the truncated tail) |
| Formula-dense fragment: `$…$` spans in output | 7/7 present, LaTeX intact (`\exp`, `\times`, `10^{5}` verbatim) | 4/7 present, LaTeX corrupted («долл. США», «Exp», «times») |
| Peak RSS | 540 MB | 706 MB |
| Time | 44.92 s + 17.36 s | 89.49 s + 39.57 s |

**Finding:** OPUS-MT en-ru is not reliable on inputs beyond ~100–150 source
words: beam search degenerates and output truncation appears, while Argos
(story-level chunking via SBD + per-sentence decoding) stays complete. This
matches ResearchOS's paragraph-granularity contract (`translation_design.md`
§4.1) — paragraphs are the safe unit — but long "methods/results" paragraphs
exist in real papers, so chunking-by-sentence behavior matters.

## 6. Compatibility issues hit (and fixes) — must be planned for integration

1. **transformers ≥ 4.57 / 5.x cannot load the legacy
   `pytorch_model.bin`** of opus-mt-en-ru on Windows (cp1251 decode error in
   the legacy loader path; transformers 5 dropped the `translation` pipeline).
   **Fix applied in the spike:** pin `transformers==4.46.3`, and/or convert
   the checkpoint once to safetensors (`convert_safetensors.py`, trusted
   official weights; tied embeddings cloned).
2. **torch ≥ 2.6 `weights_only=True` default** breaks Argos's legacy `ewt.pt`
   load. **Fix:** shim `torch.load(..., weights_only=False)` in the provider
   wrapper (file ships inside the official argos-net package).
3. **Argos default SBD (stanza) also fails under torch 2.6** for the same
   reason. **Fix:** `ARGOS_CHUNK_TYPE=MINISBD` (regex/model-light sentence
   splitting) — used for all Argos measurements above. Consequence: Argos's
   sentence segmentation differs from its default stanza mode.
4. Argos runtime pulls `stanza`/spaCy-adjacent deps into the environment —
   a heavyweight-dependency concern for `uv.lock` (AGENTS.md §11) that must
   be weighed at integration time.

## 7. Reproduction commands (Windows PowerShell)

```powershell
# 1. Isolated environment (outside the repo; project env untouched)
$spike = "$env:USERPROFILE\.researchos-spike\t1a"
uv venv "$spike\venv" --python 3.12
$py = "$spike\venv\Scripts\python.exe"
uv pip install --python $py torch --index-url https://download.pytorch.org/whl/cpu
uv pip install --python $py "transformers==4.46.3" sentencepiece psutil argostranslate

# 2. Argos package (models land under the spike dir)
$env:ARGOS_PACKAGES_DIR = "$spike\models\packages"
$env:XDG_DATA_HOME      = "$spike\models"
$env:XDG_CACHE_HOME     = "$spike\models\cache"
& $py -c "from argostranslate.package import update_package_index, install_package_for_language_pair as i; update_package_index(); print(i('en','ru'))"

# 3. OPUS-MT weights + one-time safetensors conversion
$env:HF_HOME = "$spike\models\hf_cache"
& $py -c "from huggingface_hub import snapshot_download; snapshot_download('Helsinki-NLP/opus-mt-en-ru')"
& $py "$spike\convert_safetensors.py"   # writes models\opus-mt-en-ru-local\

# 4. Benchmarks (from the spike directory: bench.py, stress.py, fragments.json)
$env:HF_HUB_DISABLE_SYMLINKS_WARNING = '1'
## 8. Limitations of this spike

- Quality assessment is a **single-reviewer qualitative pass over 12
  self-authored fragments** — indicative, not statistically significant. The
  T2 benchmark corpus (40–60 licensed segments, `translation_arena_design.md`
  §3) must confirm these findings at scale.
- Only one configuration per model was measured (Argos: default CTranslate2
  CPU settings, beam=4, MiniSBD; OPUS-MT: beam=4, fp32). Quantization (int8),
  thread tuning and CTranslate2 conversion of OPUS-MT were **not** measured
  and could change speed/RAM materially.
- Hard memory-capping was not simulated (Windows limitation, §3 caveat).
- NLLB-200 and any LLM-class local model were not tested (license/scope).
- No cloud candidates were measured here (they are covered by the existing
  `OpenAICompatibleTranslationProvider` path).

## 9. Recommendation for T1 integration

**Recommended local candidate: OPUS-MT en-ru (Apache-2.0) — conditionally.**

- License is the cleanest of all local options; model is small (peak 662 MB)
  and fast to load (3.2 s).
- **Condition 1:** integrate only through the existing `TranslationProvider`
  contract with `asyncio.to_thread` isolation (§6.4 of the arena design), and
  only for **paragraph-sized inputs** — the measured sentence-dropping and
  LaTeX corruption (§4–5) mean every segment must pass the existing
  hard-invariant validation (`validation.py`), with rejection → retry → run
  failure exactly as the contract already prescribes. A high rejection rate
  on formula-dense paragraphs is expected and is a safety feature, not a bug.
- **Condition 2:** requires the heavyweight-dependency approval gate
  (`AGENTS.md` §2/§11: PyTorch/Transformers). Mitigation to evaluate at
  integration: CTranslate2-converted int8 weights (smaller runtime, no
  PyTorch) — **unverified, measure in T2**.

**Argos Translate: hold — license gate failed at T1-A.** Technically the more
faithful of the two on scientific text (complete outputs, verbatim formulas),
but the en→ru package embeds research-only/all-rights-reserved training data
(QED) with no license statement on the weights. Do **not** integrate until
either (a) a cleanly-licensed Argos en→ru rebuild appears, or (b) a legal
review explicitly accepts the provenance for ResearchOS's use case. Keep the
measured numbers as the baseline for any re-test.

**NLLB-200 distilled-600M: not recommended without separate approval** —
CC-BY-NC 4.0 and the heaviest local option; its quality advantage over
OPUS-MT on scientific EN→RU is unproven and would have to be demonstrated on
the T2 corpus before any license debate is worth having.

**Practical default pairing for the Arena:** ≥1 cloud model through the
existing OpenAI-compatible provider (quality + glossary/prompt control, zero
local footprint) + OPUS-MT en-ru as the first local candidate behind the
validation gate. This gives immediate pairwise comparisons without waiting
for the local-model approval gate to close.

---

## 10. Sources

- <https://github.com/argosopentech/argos-translate> — library license (MIT/CC0), CTranslate2/OpenNMT, CPU defaults.
- <https://raw.githubusercontent.com/argosopentech/argospm-index/main/index.json> — package index (no license fields).
- Installed Argos package `translate-en_ru-1_9` `README.md`/`metadata.json` — corpus provenance incl. QED (research-only), ParaCrawl (CC0), Tatoeba (CC-BY 2.0 FR), OpenSubtitles/TED/MultiUN (attribution).
- <https://huggingface.co/Helsinki-NLP/opus-mt-en-ru> — Apache-2.0 license tag; newstest BLEU table (news domain).
- <https://huggingface.co/facebook/nllb-200-distilled-600M> — CC-BY-NC 4.0 (reason not downloaded).
- In-repo: `docs/translation_design.md` §4–5/§10 (granularity, invariants), `docs/translation_arena_design.md` §2/§6.4.
& $py bench.py opus
$env:ARGOS_CHUNK_TYPE = 'MINISBD'
& $py bench.py argos
& $py stress.py opus
& $py stress.py argos
```

Spike artifacts (not in the repo): `bench.py`, `stress.py`,
`convert_safetensors.py`, `fragments.json`, `results/*.json|txt`.
behavior unless guarded by the completeness/invariant validation ResearchOS
already mandates (`translation_design.md` §5, §10).