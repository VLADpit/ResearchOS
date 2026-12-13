"""Tests for the PaperProvider abstract interface."""

import pytest

from researchos.providers.base import PaperProvider


def test_paper_provider_is_abstract() -> None:
    """PaperProvider cannot be instantiated directly."""
    with pytest.raises(TypeError):
        PaperProvider()
