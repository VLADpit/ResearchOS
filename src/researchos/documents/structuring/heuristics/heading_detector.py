"""Deterministic heading detection over extracted page lines.

Detection is a cascade of explainable rules applied to each line's
whitespace-stripped text, evaluated in this order:

1. Hard exclusions first: overly long lines, caption prefixes
   (``Figure``/``Table``/...), lines containing URLs or ``doi``, lines
   without at least two letters.
2. Numbered headings (``1``, ``1.1``, ``2.3.1`` followed by a short,
   sentence-free tail). Numbered *list items* and reference entries are
   rejected: their tails are long, comma-heavy or end with a sentence
   period.
3. A standalone line equal to a known section alias (case-insensitive).
4. ALL-CAPS lines of heading-like length.
5. Title-like lines: every word starts with a capital, short, and not
   sentence-punctuated.

There is deliberately no "any short line is a heading" rule: ordinary
short sentences, equations and fragments stay body text. The function is
pure and deterministic; the evidence kind is reported for explainability.
"""

import re
from dataclasses import dataclass

from ..dto import SourceLine
from .section_classifier import lookup_alias

#: Maximum stripped length accepted for any heading candidate.
MAX_HEADING_LENGTH = 80
#: Maximum number of words accepted in a numbered heading tail.
_MAX_TAIL_WORDS = 10
#: Sentence-ending characters that disqualify unnumbered heading signals.
_SENTENCE_ENDINGS = ".!?"

_NUMBERED_RE = re.compile(r"^(\d+(?:\.\d+)*)[.)]?\s+(\S.*)$")
_CAPTION_RE = re.compile(
    r"^(?:figure|fig|tables|table|listing|algorithm|exhibit|scheme|chart)\b",
    re.IGNORECASE,
)
_SOURCE_MARKER_RE = re.compile(r"https?://|\bdoi\b|\bpp\.\s*\d", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class HeadingCandidate:
    """One recognized heading line with detection metadata.

    Attributes:
        line: The source line the heading was detected on.
        level: 1-based heading depth; numbered headings use their numbering
            depth, unnumbered signals default to 1.
        evidence: Stable explanation of which rule fired (``"numbered"``,
            ``"alias"``, ``"uppercase"``, ``"title_case"``).
        numbering: Numeric components of a numbered heading
            (e.g. ``2.3.1`` -> ``(2, 3, 1)``), else ``None``.
        heading_text: Text passed to the section classifier: the tail after
            a numbering prefix, otherwise the whole stripped line.
    """

    line: SourceLine
    level: int
    evidence: str
    numbering: tuple[int, ...] | None
    heading_text: str


def _is_reference_or_list_tail(tail: str) -> bool:
    """Whether a numbered tail looks like a list item or reference entry.

    Rejects tails that read like prose or bibliographic entries:
    - More than 10 words (likely a sentence or paragraph).
    - Ends with a period and has at least 4 words (complete sentences).
    - Has two or more commas (bibliographic entries like "Author, Title, 2020").
    - Ends with a period and contains a digit (e.g. "1. Smith J 2020.").
    """
    words = tail.split()
    if len(words) > _MAX_TAIL_WORDS:
        return True
    if tail.endswith(".") and len(words) >= 4:
        return True
    if tail.count(", ") >= 2:
        return True
    if tail.endswith(".") and any(char.isdigit() for char in tail):
        return True
    return False


def _has_letters(text: str, minimum: int = 2) -> bool:
    """Whether *text* contains at least *minimum* alphabetic characters."""
    return sum(1 for char in text if char.isalpha()) >= minimum


def _is_all_uppercase(text: str) -> bool:
    """Whether every cased character of *text* is uppercase (>= 2 cased)."""
    cased = [char for char in text if char.isalpha()]
    if len(cased) < 2:
        return False
    return sum(1 for char in cased if char.isupper()) == len(cased)


def _is_title_case(text: str) -> bool:
    """Whether every word of *text* starts with an uppercase letter.

    Words without cased characters (digits, symbols) are tolerated; a word
    whose first cased character is lowercase disqualifies the line.
    """
    words = text.split()
    if not 1 <= len(words) <= 8:
        return False
    for word in words:
        for char in word:
            if char.isalpha():
                if not char.isupper():
                    return False
                break
    return True


def detect_heading(line: SourceLine) -> HeadingCandidate | None:
    """Return a heading candidate for *line*, or ``None`` when it is body text.

    Deterministic and side-effect free: the same line always yields the same
    outcome. Detection is kept separate from classification; aliases are
    consulted only as a detection signal here.
    """
    stripped = line.stripped_text
    if len(stripped) < 2 or len(stripped) > MAX_HEADING_LENGTH:
        return None
    if not _has_letters(stripped):
        return None
    if _CAPTION_RE.match(stripped) or _SOURCE_MARKER_RE.search(stripped):
        return None

    numbered = _NUMBERED_RE.match(stripped)
    if numbered is not None:
        numbering = tuple(int(part) for part in numbered.group(1).split("."))
        tail = numbered.group(2).strip()
        if not tail or not _has_letters(tail) or _is_reference_or_list_tail(tail):
            return None
        return HeadingCandidate(
            line=line,
            level=len(numbering),
            evidence="numbered",
            numbering=numbering,
            heading_text=tail,
        )

    # Headings with colons (e.g. "Results: An Overview") should be detected
    # before the sentence-ending check rejects them. Require very short length
    # (at most 4 words) and that the line starts with an uppercase letter.
    if (
        stripped.endswith(":")
        and len(stripped.split()) <= 4
        and len(stripped) <= MAX_HEADING_LENGTH
        and stripped[0].isupper()
    ):
        return HeadingCandidate(
            line=line, level=1, evidence="colon_terminated", numbering=None, heading_text=stripped
        )

    # Sentence-like lines (trailing period, comma-heavy prose) are never
    # headings for the unnumbered signals below.
    if stripped[-1] in _SENTENCE_ENDINGS or stripped.count(", ") >= 2:
        return None

    # Check aliases first (strong signal), then case-based heuristics.
    if lookup_alias(stripped) is not None:
        return HeadingCandidate(
            line=line, level=1, evidence="alias", numbering=None, heading_text=stripped
        )
    if _is_all_uppercase(stripped):
        return HeadingCandidate(
            line=line, level=1, evidence="uppercase", numbering=None, heading_text=stripped
        )
    if _is_title_case(stripped):
        return HeadingCandidate(
            line=line, level=1, evidence="title_case", numbering=None, heading_text=stripped
        )
    return None
