"""Speech recognition engine contracts and CPU-first implementations."""

from scribe.engines.base import (
    EngineCapabilities,
    EngineError,
    EngineReadiness,
    MissingRuntimeError,
    ModelLoadError,
    SpeechEngine,
    TranscriptionResult,
)
from scribe.engines.whispercpp import WhisperCppEngine, is_whispercpp_available

__all__ = [
    "EngineCapabilities",
    "EngineError",
    "EngineReadiness",
    "MissingRuntimeError",
    "ModelLoadError",
    "SpeechEngine",
    "TranscriptionResult",
    "WhisperCppEngine",
    "is_whispercpp_available",
]
