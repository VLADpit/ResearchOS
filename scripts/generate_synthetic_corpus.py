"""Deterministic generator for the synthetic benchmark corpus (set B).

Implements the four fixed stress scenarios of specification section 3:

- ``synth-001`` (B1): deeply nested numbered headings (``1.``, ``2.3``,
  ``4.1.2``);
- ``synth-002`` (B2): running headers and footers plus numbered
  bibliographic entries;
- ``synth-003`` (B3): mixed English/Russian headings with Unicode content;
- ``synth-004`` (B4): a document without any headings, including empty and
  whitespace-only pages.

All content is literal and generated without any language model, so reruns
produce byte-identical ``pages.json`` files and identical page digests.
License-clean by construction (``project-internal``).

Run with: ``uv run python scripts/generate_synthetic_corpus.py``
"""

import json
from pathlib import Path

CORPUS_DIR = Path(__file__).resolve().parent.parent / "benchmarks" / "segmentation" / "corpus"

#: Scenario documents: doc_id -> list of pages, each page a list of lines.
SYNTHETIC_PAGES: dict[str, list[list[str]]] = {
    "synth-001": [
        [
            "1. Introduction",
            "This synthetic stress document exercises deeply nested section numbering.",
            "Every heading line is produced by a deterministic generator without any language model.",
            "2. Background",
            "2.1. Early approaches",
            "Early approaches relied on handcrafted rule tables.",
            "2.2. Recent advances",
            "Recent advances use learned representations of document layout.",
            "2.3. Open problems",
            "Open problems remain in deterministic reproducibility of generated corpora.",
            "3. Method",
            "3.1. Data",
            "3.1.1. Sources",
            "All sources are synthetic and license-clean by construction.",
            "3.1.2. Cleaning",
            "Cleaning removes duplicate lines and trailing whitespace.",
            "3.2. Model",
            "The model is a fixed two-column lookup table.",
        ],
        [
            "4. Experiments",
            "4.1. Setup",
            "Experiments compare three segmenter configurations on the same input.",
            "4.1.1. Metrics",
            "Metrics are exact string matching over heading spans.",
            "4.1.2. Repetitions",
            "Each configuration runs three times to verify determinism.",
            "4.2. Results",
            "Results are identical across all repetitions.",
            "5. Conclusion",
            "Nested numbering scenarios are fully covered by this document.",
        ],
    ],
    "synth-002": [
        [
            "Synthetic Benchmark Document - Page 1",
            "1. Introduction",
            "This document carries running headers and footers on every page.",
            "Header and footer lines are not section headings.",
            "2. Methods",
            "The generator emits headers and footers as ordinary text lines.",
            "Prepared for internal benchmarking only - Page 1",
        ],
        [
            "Synthetic Benchmark Document - Page 2",
            "3. Results",
            "All headers and footers repeat deterministically across pages.",
            "Prepared for internal benchmarking only - Page 2",
        ],
        [
            "Synthetic Benchmark Document - Page 3",
            "4. References",
            "[1] A. Author. Synthetic reference one. Journal of Tests, 2026.",
            "[2] B. Author and C. Author. Synthetic reference two. Journal of Tests, 2026.",
            "[3] D. Author. Synthetic reference three. Journal of Tests, 2026.",
            "[4] E. Author, F. Author and G. Author. Synthetic reference four. Journal of Tests, 2026.",
            "Prepared for internal benchmarking only - Page 3",
        ],
    ],
    "synth-003": [
        [
            "Abstract / Аннотация",
            "This document mixes English and Russian headings with Unicode content.",
            "1. Introduction / Введение",
            "Текст на русском языке: юникод, длинное тире — и символы 例子.",
            "Methods / Методы",
            "Emoji \U0001f600 and combining \u00e9 stay intact in the extracted text.",
        ],
        [
            "Результаты — Results",
            "Both languages appear in heading lines and body paragraphs.",
            "Заключение / Conclusion",
            "Unicode handling is verified by corpus tests.",
        ],
    ],
    "synth-004": [
        [
            "This document has no headings at all by design.",
            "It is a stress case for documents without recognizable section structure.",
            "Paragraphs are ordinary text lines separated by blank lines.",
        ],
        [""],
        ["  \t "],
    ],
}


def documents_to_payload(pages: list[list[str]]) -> list[dict[str, str]]:
    """Render line-pages into the ``pages.json`` payload shape."""
    return [
        {"page_number": index, "text": "\n".join(lines)} for index, lines in enumerate(pages, 1)
    ]


def build_all_documents() -> dict[str, list[dict[str, str]]]:
    """Build every synthetic document payload deterministically."""
    return {doc_id: documents_to_payload(pages) for doc_id, pages in SYNTHETIC_PAGES.items()}


def main() -> None:
    for doc_id, payload in sorted(build_all_documents().items()):
        target = CORPUS_DIR / doc_id
        target.mkdir(parents=True, exist_ok=True)
        (target / "pages.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(f"wrote {target / 'pages.json'}")


if __name__ == "__main__":
    main()
