"""Heuristic (rule-based) structuring implementations.

Pure-Python, deterministic and infrastructure-free: no database, storage,
HTTP or FastAPI involvement. The heuristic package may be replaced by a
different :class:`~researchos.documents.structuring.base.DocumentStructurer`
implementation without touching any consumer.
"""

from .segmenter import STRUCTURER_NAME, STRUCTURER_VERSION, HeuristicSegmenter

__all__ = [
    "STRUCTURER_NAME",
    "STRUCTURER_VERSION",
    "HeuristicSegmenter",
]
