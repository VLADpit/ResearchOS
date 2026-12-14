"""Deterministic gold-draft builder for the segmentation benchmark corpus.

Task 05.13.3 (first annotation wave, draft). The heading plan in this module
is hand-curated from the committed ``pages.json`` texts following the
annotation rules of specification section 4:

- a heading is a single stripped line that introduces a section;
- ``label`` is a ``SectionLabel`` value; sections outside the ontology
  (``Case presentation``, ``Funding Statement``, ``Disclosures``,
  ``Author Contributions``, ``Objectives``, ``Problem Setting``) are
  annotated ``unclassified``;
- ``level`` is the numbering depth (``2.3`` -> 2), 1 for unnumbered lines;
- bibliography entries, figure captions, running headers and footers are
  never headings (rule 4), so they are absent from the plan;
- genuinely disputed lines are recorded in ``ambiguous_lines`` instead of
  the heading plan (rule 1 / specification 5.4).

This script never runs the segmenter: it only resolves each planned heading
to exact half-open code-point offsets by exact line matching against the
committed page text, so every span is verified against ``pages.json`` by
construction. Reruns are byte-identical. The output is a draft: semantic
label choices still require the human review and adjudication pass
(specification section 4, rule 6) before ``adjudicated`` may become true.

Run with: ``uv run python scripts/generate_gold_drafts.py``
"""

import json
import sys
from pathlib import Path
from typing import Final

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:  # direct script execution; pytest adds the root
    sys.path.insert(0, str(_ROOT))

from benchmarks.segmentation.evaluator import (  # noqa: E402
    GOLD_SCHEMA_VERSION,
    GoldDocument,
    validate_gold_document,
)

from researchos.documents.structuring import SectionLabel, SourcePageDTO  # noqa: E402
from researchos.documents.structuring.serialization import compute_input_sha256  # noqa: E402

CORPUS_DIR: Final = (
    Path(__file__).resolve().parent.parent / "benchmarks" / "segmentation" / "corpus"
)

#: Annotator recorded in every draft heading; the human adjudication pass
#: must replace or confirm it (specification 4, rule 6).
ANNOTATOR: Final = "cline-agent-draft"

#: Version of the annotation ruleset (specification 4, rule 7).
ANNOTATION_RULES_VERSION: Final = 1

#: One planned heading: ``(page_number, heading_line, label, level, occurrence)``.
#: ``occurrence`` is the 1-based index among identical stripped lines of the
#: page (abstract and body sections may repeat titles such as ``Methods``).
HeadingPlanEntry: Final = tuple[int, str, str, int, int]

#: One disputed line excluded from matching: ``(page_number, line_index, note)``.
AmbiguousPlanEntry: Final = tuple[int, int, str]

HEADING_PLAN: Final[dict[str, list[HeadingPlanEntry]]] = {
    "real-001": [
        (1, "Abstract", "abstract", 1, 1),
        (1, "Background", "background", 1, 1),
        (1, "Methods", "methods", 1, 1),
        (1, "Results", "results", 1, 1),
        (1, "Conclusion", "conclusion", 1, 1),
        (1, "Introduction", "introduction", 1, 1),
        (2, "Methods", "methods", 1, 1),
        (2, "Cells, viruses, and reporter-based primary screening", "methods", 1, 1),
        (
            2,
            "Cytotoxicity, dose\u2013response, and multi-type antiviral validation",
            "methods",
            1,
            1,
        ),
        (2, "Time-of-addition and stage-specific analysis", "methods", 1, 1),
        (2, "Transcriptomic, proteomic, and integrative analysis", "methods", 1, 1),
        (3, "Genetic perturbation and mechanistic validation", "methods", 1, 1),
        (3, "Statistical analysis", "methods", 1, 1),
        (3, "Results", "results", 1, 1),
        (3, "Identification of flavopiridol by reporter-virus screening", "results", 1, 1),
        (4, "Flavopiridol inhibits HAdV3, HAdV5, and HAdV7 replication", "results", 1, 1),
        (4, "Flavopiridol acts predominantly after HAdV entry", "results", 1, 1),
        (4, "Multi-omics profiling of infection-specific flavopiridol responses", "results", 1, 1),
        (4, "CDK9 and TP73/p73 in flavopiridol-mediated HAdV5 restriction", "results", 1, 1),
        (5, "Effects of RPS9/RPS13 perturbation on HAdV5 replication", "results", 1, 1),
        (5, "Discussion", "discussion", 1, 1),
    ],
    "real-002": [
        (1, "Abstract", "abstract", 1, 1),
        (1, "Introduction", "introduction", 1, 1),
        (1, "Materials and methods", "materials", 1, 1),
        (2, "Results", "results", 1, 1),
        (2, "Discussion", "discussion", 1, 1),
        (3, "Conclusions", "conclusion", 1, 1),
        (3, "Acknowledgments", "acknowledgements", 1, 1),
        (3, "Funding Statement", "unclassified", 1, 1),
        (3, "Disclosures", "unclassified", 1, 1),
        (3, "Author Contributions", "unclassified", 1, 1),
        (3, "References", "references", 1, 1),
    ],
    "real-003": [
        (1, "Abstract", "abstract", 1, 1),
        (1, "Introduction", "introduction", 1, 1),
        (1, "Related work", "related_work", 1, 1),
        (2, "Contextual and structured modeling for ERC", "related_work", 1, 1),
        (2, "Explanation and emotion-cause reasoning", "related_work", 1, 1),
        (2, "Graph-to-text and counterfactual reasoning", "related_work", 1, 1),
        (2, "Positioning of GATOC-ERC", "related_work", 1, 1),
        (3, "Methodology", "methods", 1, 1),
        (3, "Task definition and problem setting", "methods", 1, 1),
        (3, "Framework overview", "methods", 1, 1),
        (3, "Dialogue graph context modeling", "methods", 1, 1),
        (3, "Graph-to-text reasoning interface", "methods", 1, 1),
        (4, "Counterfactual emotion-hypothesis verification", "methods", 1, 1),
        (4, "Experiments", "experiments", 1, 1),
        (4, "Datasets", "experiments", 1, 1),
        (5, "Evaluation metrics", "experiments", 1, 1),
        (5, "Baselines and state-of-the-art methods", "experiments", 1, 1),
        (5, "Implementation details", "experiments", 1, 1),
    ],
    "real-004": [
        (1, "Abstract", "abstract", 1, 1),
        (1, "Objectives", "unclassified", 1, 1),
        (1, "Methods", "methods", 1, 1),
        (1, "Results", "results", 1, 1),
        (1, "Conclusion", "conclusion", 1, 1),
        (1, "Introduction", "introduction", 1, 1),
        (1, "Methods", "methods", 1, 2),
        (1, "Datasets: HSE 2017 and 2018", "methods", 1, 1),
        (2, "Measures", "methods", 1, 1),
        (2, "Variable blocks", "methods", 1, 1),
        (2, "Regression procedure", "methods", 1, 1),
        (2, "Results", "results", 1, 1),
        (2, "Characteristics of the participants", "results", 1, 1),
        (2, "Linear regressions: individual block results", "results", 1, 1),
        (3, "Stepwise regression results", "results", 1, 1),
        (3, "Sensitivity analyses", "results", 1, 1),
        (4, "Discussion", "discussion", 1, 1),
        (4, "Comparisons with other studies in the literature", "discussion", 1, 1),
        (5, "Limitations", "limitations", 1, 1),
    ],
    "real-005": [
        (1, "Abstract", "abstract", 1, 1),
        (1, "Introduction", "introduction", 1, 1),
        (2, "Materials and methods", "materials", 1, 1),
        (2, "Statistical analysis", "methods", 1, 1),
        (2, "Results", "results", 1, 1),
        (3, "Discussion", "discussion", 1, 1),
        (4, "Conclusions", "conclusion", 1, 1),
        (4, "Disclosures", "unclassified", 1, 1),
        (4, "Author Contributions", "unclassified", 1, 1),
        (4, "References", "references", 1, 1),
    ],
    "real-006": [
        (1, "Abstract", "abstract", 1, 1),
        (1, "Introduction", "introduction", 1, 1),
        (1, "Methods", "methods", 1, 1),
        (1, "Results", "results", 1, 1),
        (1, "Discussion", "discussion", 1, 1),
        (1, "Introduction", "introduction", 1, 2),
        (2, "Experimental section", "experiments", 1, 1),
        (2, "Reagents and materials", "methods", 1, 1),
        (2, "Assembly validation of SP and SL", "experiments", 1, 1),
        (3, "miRNA detection procedure", "experiments", 1, 1),
        (3, "Statistical analysis", "methods", 1, 1),
        (3, "Results and discussion", "results", 1, 1),
        (3, "Working mechanism of the FEN1-guaranteed miRNA detection assay", "results", 1, 1),
        (4, "Probe design and feasibility validation", "results", 1, 1),
        (4, "Optimization of experimental conditions", "results", 1, 1),
        (4, "Detection performance of the proposed assay", "results", 1, 1),
        (5, "Stability and reproducibility of the proposed assay", "results", 1, 1),
        (
            5,
            "Analytical performance in spiked human serum and potential for clinical translation",
            "results",
            1,
            1,
        ),
    ],
    "real-007": [
        (1, "Abstract", "abstract", 1, 1),
        (1, "Introduction", "introduction", 1, 1),
        (1, "Case presentation", "unclassified", 1, 1),
        (1, "Discussion", "discussion", 1, 1),
        (1, "Embryological basis", "discussion", 1, 1),
        (1, "Surgical implications", "discussion", 1, 1),
        (2, "Other clinical implications", "discussion", 1, 1),
        (2, "Limitations", "limitations", 1, 1),
        (2, "Conclusions", "conclusion", 1, 1),
        (2, "Acknowledgments", "acknowledgements", 1, 1),
        (2, "Disclosures", "unclassified", 1, 1),
        (2, "Author Contributions", "unclassified", 1, 1),
        (2, "References", "references", 1, 1),
    ],
    "real-008": [
        (1, "Abstract", "abstract", 1, 1),
        (1, "1. Introduction", "introduction", 1, 1),
        (2, "2. Related Work", "related_work", 1, 1),
        (2, "2.1. Few-Shot Learning", "related_work", 2, 1),
        (2, "2.2. Class-Incremental Learning", "related_work", 2, 1),
        (2, "2.3. Few-Shot Class-Incremental Learning", "related_work", 2, 1),
        (3, "2.4. Parameter-Isolation Methods in Continual Learning", "related_work", 2, 1),
        (3, "3. Problem Setting", "unclassified", 1, 1),
        (3, "4. Methodology", "methods", 1, 1),
        (4, "4.1. Forward-Compatible Framework", "methods", 2, 1),
        (4, "4.2. Decoupling in Representation Learning for Parameter-Isolation", "methods", 2, 1),
        (4, "4.3. Model Selection Based on Uncertainty Quantification", "methods", 2, 1),
        (5, "5. Experiments", "experiments", 1, 1),
        (5, "5.1. Dataset", "experiments", 2, 1),
        (5, "5.2. Implementation Details", "experiments", 2, 1),
        (5, "5.3. Comparison with the State-of-the-Art Methods", "experiments", 2, 1),
        (5, "5.4. Parameter Analysis", "experiments", 2, 1),
    ],
    "synth-001": [
        (1, "1. Introduction", "introduction", 1, 1),
        (1, "2. Background", "background", 1, 1),
        (1, "2.1. Early approaches", "background", 2, 1),
        (1, "2.2. Recent advances", "background", 2, 1),
        (1, "2.3. Open problems", "background", 2, 1),
        (1, "3. Method", "methods", 1, 1),
        (1, "3.1. Data", "methods", 2, 1),
        (1, "3.1.1. Sources", "methods", 3, 1),
        (1, "3.1.2. Cleaning", "methods", 3, 1),
        (1, "3.2. Model", "methods", 2, 1),
        (2, "4. Experiments", "experiments", 1, 1),
        (2, "4.1. Setup", "experiments", 2, 1),
        (2, "4.1.1. Metrics", "experiments", 3, 1),
        (2, "4.1.2. Repetitions", "experiments", 3, 1),
        (2, "4.2. Results", "results", 2, 1),
        (2, "5. Conclusion", "conclusion", 1, 1),
    ],
    "synth-002": [
        (1, "1. Introduction", "introduction", 1, 1),
        (1, "2. Methods", "methods", 1, 1),
        (2, "3. Results", "results", 1, 1),
        (3, "4. References", "references", 1, 1),
    ],
    "synth-003": [
        (1, "Abstract / \u0410\u043d\u043d\u043e\u0442\u0430\u0446\u0438\u044f", "abstract", 1, 1),
        (
            1,
            "1. Introduction / \u0412\u0432\u0435\u0434\u0435\u043d\u0438\u0435",
            "introduction",
            1,
            1,
        ),
        (1, "Methods / \u041c\u0435\u0442\u043e\u0434\u044b", "methods", 1, 1),
        (
            2,
            "\u0420\u0435\u0437\u0443\u043b\u044c\u0442\u0430\u0442\u044b \u2014 Results",
            "results",
            1,
            1,
        ),
        (
            2,
            "\u0417\u0430\u043a\u043b\u044e\u0447\u0435\u043d\u0438\u0435 / Conclusion",
            "conclusion",
            1,
            1,
        ),
    ],
    # synth-004 (B4) has no headings by design: no plan entry.
}

#: Genuinely disputed lines, excluded from all matching (specification 5.4).
#: Numbered bibliography entries, running headers and footers are decided by
#: rule 4 (never headings) and therefore are not ambiguous; only lines where a
#: reasonable second annotator could disagree are listed here.
AMBIGUOUS_LINES: Final[dict[str, list[AmbiguousPlanEntry]]] = {
    "real-003": [
        (
            1,
            9,
            "colon-terminated sentence introducing a contribution list; "
            "heading versus body prose disputed",
        ),
        (
            4,
            9,
            "short colon-terminated line introducing a displayed equation; "
            "heading versus body prose disputed",
        ),
    ],
    "real-008": [
        (
            5,
            1,
            "unnumbered title-case line inside a strictly numbered 4.x/5.x "
            "subsection scheme; subsection heading versus paragraph disputed",
        ),
    ],
}


def _resolve_heading_line(
    page_text: str, heading_line: str, occurrence: int
) -> tuple[int, int, int]:
    """Resolve a planned heading to ``(line_index, start_offset, end_offset)``.

    Locates the ``occurrence``-th stripped line equal to ``heading_line`` and
    returns the half-open code-point interval covering the stripped line text
    (leading indentation is excluded from the span). Raises ``ValueError``
    when the planned line does not exist on the page.
    """
    start = 0
    seen = 0
    for line_index, raw_line in enumerate(page_text.split("\n")):
        if raw_line.strip() == heading_line:
            seen += 1
            if seen == occurrence:
                span_start = start + len(raw_line) - len(raw_line.lstrip())
                return line_index, span_start, span_start + len(heading_line)
        start += len(raw_line) + 1
    raise ValueError(
        f"planned heading {heading_line!r} (occurrence {occurrence}) not found in page text"
    )


def _load_pages(doc_id: str) -> list[SourcePageDTO]:
    """Load one document's committed ``pages.json`` as source pages."""
    payload = json.loads((CORPUS_DIR / doc_id / "pages.json").read_text(encoding="utf-8"))
    if not isinstance(payload, list):
        raise ValueError(f"{doc_id}: pages.json must be a list")
    pages: list[SourcePageDTO] = []
    for item in payload:
        if not isinstance(item, dict):
            raise ValueError(f"{doc_id}: page entry must be an object")
        pages.append(SourcePageDTO(page_number=item["page_number"], text=item["text"]))
    return pages


def _load_manifest() -> dict[str, dict[str, object]]:
    """Load ``manifest.json`` keyed by ``doc_id``."""
    raw = json.loads((CORPUS_DIR / "manifest.json").read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("manifest.json must be a list")
    return {str(entry["doc_id"]): entry for entry in raw}


def build_gold_payload(doc_id: str) -> dict[str, object]:
    """Build the validated ``gold.json`` payload of one document.

    Every heading span is computed by exact line matching against the
    committed page text; the payload is then checked with
    :class:`~benchmarks.segmentation.evaluator.GoldDocument`,
    :func:`~benchmarks.segmentation.evaluator.validate_gold_document`, the
    manifest ``pages_sha256`` pin and a no-overlap invariant.
    """
    entry = _load_manifest()[doc_id]
    pages = _load_pages(doc_id)
    page_texts = {page.page_number: page.text for page in pages}

    headings: list[dict[str, object]] = []
    used_spans: set[tuple[int, int, int]] = set()
    for page_number, heading_line, label, level, occurrence in HEADING_PLAN.get(doc_id, []):
        line_index, start, end = _resolve_heading_line(
            page_texts[page_number], heading_line, occurrence
        )
        span_key = (page_number, start, end)
        if span_key in used_spans:
            raise ValueError(
                f"duplicate heading span in {doc_id}: page {page_number} [{start}, {end})"
            )
        used_spans.add(span_key)
        headings.append(
            {
                "page_number": page_number,
                "start_offset": start,
                "end_offset": end,
                "line_index": line_index,
                "label": SectionLabel(label).value,
                "level": level,
                "annotator": ANNOTATOR,
                "adjudicated": False,
            }
        )

    ambiguous = [
        {"page_number": page_number, "line_index": line_index, "note": note}
        for page_number, line_index, note in AMBIGUOUS_LINES.get(doc_id, [])
    ]

    gold_payload: dict[str, object] = {
        "schema_version": GOLD_SCHEMA_VERSION,
        "doc_id": doc_id,
        "split": entry["split"],
        "pages_sha256": entry["pages_sha256"],
        "headings": headings,
        "ambiguous_lines": ambiguous,
        "annotation_rules_version": ANNOTATION_RULES_VERSION,
    }
    gold = GoldDocument.model_validate(gold_payload)
    validate_gold_document(gold, pages)
    if gold.pages_sha256 != compute_input_sha256(pages):
        raise ValueError(f"{doc_id}: manifest pages_sha256 does not match the committed pages")
    return gold_payload


def build_all_gold_documents() -> dict[str, dict[str, object]]:
    """Build every corpus document's gold payload deterministically."""
    doc_ids = sorted(path.name for path in CORPUS_DIR.iterdir() if path.is_dir())
    return {doc_id: build_gold_payload(doc_id) for doc_id in doc_ids}


def main() -> None:
    for doc_id, payload in build_all_gold_documents().items():
        target = CORPUS_DIR / doc_id / "gold.json"
        target.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(f"wrote {target}")


if __name__ == "__main__":
    main()
