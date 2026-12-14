"""Alias-based section classification.

Classification is a pure lookup: the heading text is normalized (case,
punctuation, whitespace) and matched against a deliberately small alias
table. The original heading text is never modified; unmatched headings map
to ``unclassified``. The table covers common English scientific headings
and a reasonable initial set of Russian equivalents, and is intentionally
kept small so it stays reviewable and easy to extend.
"""

from ..dto import (
    ClassificationEvidence,
    SectionClassificationDTO,
    SectionLabel,
)

CLASSIFICATION_METHOD = "alias-map-1"
PREAMBLE_METHOD = "none"

#: Characters stripped from both ends of a heading before alias lookup.
_TRIMMED_PUNCTUATION = " \t\r\n.:,;!?"


def _normalize(text: str) -> str:
    """Return a comparison key: casefolded, trimmed and whitespace-collapsed.

    Normalization is used *only* for alias lookup. It never affects stored
    heading text or provenance offsets.
    """
    collapsed = " ".join(text.split())
    return collapsed.casefold().strip(_TRIMMED_PUNCTUATION)


# Normalized alias -> label. Extend by adding entries; keys must already be
# normalized (lowercase, no surrounding punctuation).
_ALIAS_TO_LABEL: dict[str, SectionLabel] = {
    # Abstract / summary
    "abstract": SectionLabel.ABSTRACT,
    "summary": SectionLabel.ABSTRACT,
    "аннотация": SectionLabel.ABSTRACT,
    "резюме": SectionLabel.ABSTRACT,
    "краткое содержание": SectionLabel.ABSTRACT,
    # Introduction
    "introduction": SectionLabel.INTRODUCTION,
    "introduction (in)": SectionLabel.INTRODUCTION,
    "введение": SectionLabel.INTRODUCTION,
    "вводная часть": SectionLabel.INTRODUCTION,
    # Background
    "background": SectionLabel.BACKGROUND,
    # Related work
    "related work": SectionLabel.RELATED_WORK,
    "related research": SectionLabel.RELATED_WORK,
    "literature review": SectionLabel.RELATED_WORK,
    "state of the art": SectionLabel.RELATED_WORK,
    "обзор литературы": SectionLabel.RELATED_WORK,
    # Methods
    "method": SectionLabel.METHODS,
    "methods": SectionLabel.METHODS,
    "methodology": SectionLabel.METHODS,
    "методы": SectionLabel.METHODS,
    "методология": SectionLabel.METHODS,
    # Materials
    "materials": SectionLabel.MATERIALS,
    "materials and methods": SectionLabel.MATERIALS,
    "материалы": SectionLabel.MATERIALS,
    "материалы и методы": SectionLabel.MATERIALS,
    # Experiments
    "experiment": SectionLabel.EXPERIMENTS,
    "experiments": SectionLabel.EXPERIMENTS,
    "experimental setup": SectionLabel.EXPERIMENTS,
    "эксперимент": SectionLabel.EXPERIMENTS,
    "экспериментальная часть": SectionLabel.EXPERIMENTS,
    # Results
    "results": SectionLabel.RESULTS,
    "findings": SectionLabel.RESULTS,
    "результаты": SectionLabel.RESULTS,
    # Discussion
    "discussion": SectionLabel.DISCUSSION,
    "обсуждение": SectionLabel.DISCUSSION,
    # Limitations
    "limitations": SectionLabel.LIMITATIONS,
    "study limitations": SectionLabel.LIMITATIONS,
    "ограничения": SectionLabel.LIMITATIONS,
    "ограничения исследования": SectionLabel.LIMITATIONS,
    # Conclusion
    "conclusion": SectionLabel.CONCLUSION,
    "conclusions": SectionLabel.CONCLUSION,
    "concluding remarks": SectionLabel.CONCLUSION,
    "вывод": SectionLabel.CONCLUSION,
    "выводы": SectionLabel.CONCLUSION,
    "заключение": SectionLabel.CONCLUSION,
    # Acknowledgements
    "acknowledgements": SectionLabel.ACKNOWLEDGEMENTS,
    "acknowledgments": SectionLabel.ACKNOWLEDGEMENTS,
    "благодарности": SectionLabel.ACKNOWLEDGEMENTS,
    # References
    "references": SectionLabel.REFERENCES,
    "bibliography": SectionLabel.REFERENCES,
    "список литературы": SectionLabel.REFERENCES,
    "библиография": SectionLabel.REFERENCES,
}


def lookup_alias(heading_text: str) -> SectionLabel | None:
    """Return the label for *heading_text* when its normalized form is known.

    Used both by the classifier and by the heading detector as a strong
    detection signal (a standalone line equal to a known alias is a
    heading). Returns ``None`` for unknown headings.
    """
    return _ALIAS_TO_LABEL.get(_normalize(heading_text))


def classify_heading(heading_text: str) -> SectionClassificationDTO:
    """Classify an already-detected heading; never modifies its text."""
    label = lookup_alias(heading_text)
    if label is None:
        return SectionClassificationDTO(
            label=SectionLabel.UNCLASSIFIED.value,
            method=CLASSIFICATION_METHOD,
            evidence=ClassificationEvidence.UNKNOWN_HEADING.value,
        )
    return SectionClassificationDTO(
        label=label.value,
        method=CLASSIFICATION_METHOD,
        evidence=ClassificationEvidence.ALIAS_MATCH.value,
    )


def classify_preamble() -> SectionClassificationDTO:
    """Classify the text block before the first recognized heading."""
    return SectionClassificationDTO(
        label=SectionLabel.UNCLASSIFIED.value,
        method=PREAMBLE_METHOD,
        evidence=ClassificationEvidence.NO_HEADING_PREAMBLE.value,
    )
