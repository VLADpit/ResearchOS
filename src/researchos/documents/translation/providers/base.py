"""Abstract translation provider contract (design contract §7.1).

The contract is transport-independent: it bundles exactly the data a provider
needs for one segment call (segment text, read-only neighboring context and
the glossary snapshot) and returns exactly one :class:`TranslationSegmentDTO`
per call. Providers never see the database, the ORM or other segments, and
they raise only ``TranslationProviderError`` subclasses (never raw HTTP
exceptions). Document-level aggregates
(:class:`~researchos.documents.translation.dto.TranslationResultDTO`) are
service outputs and are deliberately absent from this interface.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass

from ..dto import ParagraphContextDTO, TranslationSegmentDTO
from ..glossary import GlossaryEntryDTO


@dataclass(frozen=True, slots=True)
class TranslationSegmentRequest:
    """Provider input for exactly one segment (§4.1, §7.1).

    Attributes:
        paragraph_id: Full 64-hex positional identity key of the segment
            (§4.2); the provider echoes it back unchanged.
        kind: ``"heading"`` or ``"paragraph"`` (:data:`SEGMENT_KINDS`).
        text: Verbatim source text of the segment — untrusted content that
            must never override the provider's system task.
        source_language: ``"en"`` — fixed for this milestone.
        target_language: ``"ru"`` — fixed for this milestone.
        context: Read-only neighboring context (section heading/label,
            neighbors in total order, rolling previous translation), or
            ``None`` when not assembled.
        glossary: Normalized glossary snapshot (§6.1); may be empty.
    """

    paragraph_id: str
    kind: str
    text: str
    source_language: str
    target_language: str
    context: ParagraphContextDTO | None
    glossary: tuple[GlossaryEntryDTO, ...]


class TranslationProvider(ABC):
    """Abstract interface of segment-level translation providers (§7.1).

    Async, one segment per call: translation is I/O-bound for remote
    providers and batching into document-level calls would break the retry
    and lease semantics (§4.1). Implementations expose stable generation
    identity metadata (``provider_name``, ``provider_version``,
    ``model_name``) which the worker persists per run (§8.1, §8.2.1) and
    resolves by exact ``(name, version)`` match at claim time.
    """

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Stable provider identifier persisted in ``translation_runs``."""
        ...

    @property
    @abstractmethod
    def provider_version(self) -> str:
        """Exact implementation version; runs resolve it without fallback."""
        ...

    @property
    @abstractmethod
    def model_name(self) -> str:
        """Effective model resolved once at enqueue time (§8.2.1)."""
        ...

    @abstractmethod
    async def translate_segment(self, request: TranslationSegmentRequest) -> TranslationSegmentDTO:
        """Translate exactly one segment.

        Returns exactly one :class:`TranslationSegmentDTO` (§3.5) whose
        ``paragraph_id`` echoes the requested segment's identity key.
        Implementations never retry internally and raise only
        ``TranslationProviderError`` subclasses.
        """
        ...

    async def aclose(self) -> None:
        """Release underlying resources; default implementation is a no-op."""
        return None
