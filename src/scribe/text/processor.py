"""TextProcessor contract and default verbatim processor."""

from __future__ import annotations

from typing import Protocol


class TextProcessor(Protocol):
    """Transforms final transcripts under an explicit, opt-in profile."""

    @property
    def profile_name(self) -> str: ...

    def process(self, text: str) -> str: ...


class VerbatimTextProcessor:
    """Default Scribe text processor: preserves spoken words, punctuation, and case."""

    @property
    def profile_name(self) -> str:
        return "verbatim"

    def process(self, text: str) -> str:
        return text.strip()
