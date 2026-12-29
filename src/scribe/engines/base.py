"""Core SpeechEngine contract and readiness/result types."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from scribe.audio.wav_loader import LoadedAudio


class EngineError(Exception):
    """Base exception for speech recognition engine failures."""


class MissingRuntimeError(EngineError):
    """Raised when an optional inference runtime package is not installed."""


class ModelLoadError(EngineError):
    """Raised when loading a verified local model into memory fails."""


class EngineReadiness(StrEnum):
    """Lifecycle readiness of the speech recognizer (separate from session state)."""

    UNLOADED = "unloaded"
    LOADING = "loading"
    READY = "ready"
    FAILED = "failed"


@dataclass(frozen=True)
class EngineCapabilities:
    """Declared runtime properties of a SpeechEngine implementation."""

    name: str
    backend: str
    cpu_only: bool
    required_sample_rate: int = 16_000
    required_channels: int = 1
    offline_only: bool = True


@dataclass(frozen=True)
class TranscriptionResult:
    """Output of a single offline recognition pass."""

    text: str
    language: str
    model_profile: str
    audio_duration_s: float
    load_ms: float | None
    transcribe_ms: float


class SpeechEngine(Protocol):
    """Core recognizer contract owned by the Python core."""

    @property
    def readiness(self) -> EngineReadiness: ...

    @property
    def capabilities(self) -> EngineCapabilities: ...

    def load(self) -> float:
        """Load the configured local model into memory. Returns load duration in ms."""
        ...

    def warm_up(self) -> None:
        """Optionally warm up the loaded model without producing deliverable output."""
        ...

    def transcribe(self, audio: LoadedAudio) -> TranscriptionResult:
        """Run local transcription on normalized audio."""
        ...

    def close(self) -> None:
        """Release model resources and return readiness to UNLOADED."""
        ...
