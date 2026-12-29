"""CPU-only offline speech engine backed by whisper.cpp via pywhispercpp."""

from __future__ import annotations

import gc
import importlib.util
import time
from pathlib import Path
from typing import Any

from scribe.audio.wav_loader import LoadedAudio
from scribe.engines.base import (
    EngineCapabilities,
    EngineReadiness,
    MissingRuntimeError,
    ModelLoadError,
    TranscriptionResult,
)
from scribe.models import ModelProfile


def is_whispercpp_available() -> tuple[bool, str]:
    """Check whether optional pywhispercpp + numpy packages are importable."""
    missing: list[str] = []
    if importlib.util.find_spec("pywhispercpp") is None:
        missing.append("pywhispercpp")
    if importlib.util.find_spec("numpy") is None:
        missing.append("numpy")
    if missing:
        return (
            False,
            f"Missing optional package(s): {', '.join(missing)}. "
            'Install with: python -m pip install ".[whispercpp]"',
        )
    return True, "pywhispercpp and numpy are available"


class WhisperCppEngine:
    """Offline CPU-only whisper.cpp recognizer using an explicitly imported local model."""

    def __init__(
        self,
        *,
        profile: ModelProfile,
        model_path: Path,
        cpu_threads: int = 4,
        language: str | None = None,
    ) -> None:
        self._profile = profile
        self._model_path = model_path
        self._cpu_threads = cpu_threads
        self._language = language
        self._readiness = EngineReadiness.UNLOADED
        self._model: Any = None
        self._last_load_ms: float | None = None

    @property
    def readiness(self) -> EngineReadiness:
        return self._readiness

    @property
    def capabilities(self) -> EngineCapabilities:
        return EngineCapabilities(
            name=f"whispercpp:{self._profile.id}",
            backend="pywhispercpp",
            cpu_only=True,
            required_sample_rate=16_000,
            required_channels=1,
            offline_only=True,
        )

    def load(self) -> float:
        """Load the verified local GGML model onto CPU. Never downloads artifacts."""
        if self._readiness is EngineReadiness.READY and self._model is not None:
            return 0.0

        available, detail = is_whispercpp_available()
        if not available:
            self._readiness = EngineReadiness.FAILED
            raise MissingRuntimeError(detail)

        if not self._model_path.is_file():
            self._readiness = EngineReadiness.FAILED
            raise ModelLoadError(
                f"Refusing to load missing model file '{self._model_path}'. "
                "Scribe never downloads models implicitly."
            )

        self._readiness = EngineReadiness.LOADING
        start = time.perf_counter()
        try:
            from pywhispercpp.model import Model

            language = "en" if self._profile.english_only else "auto"
            self._model = Model(
                model=str(self._model_path.resolve()),
                redirect_whispercpp_logs_to=None,
                context_params={"use_gpu": False},
                n_threads=self._cpu_threads,
                language=language,
                print_progress=False,
                print_realtime=False,
                print_timestamps=False,
            )
        except Exception as exc:
            self._model = None
            self._readiness = EngineReadiness.FAILED
            raise ModelLoadError(
                f"Failed to load local GGML model '{self._model_path.name}' on CPU: {exc}"
            ) from exc

        elapsed_ms = (time.perf_counter() - start) * 1000.0
        self._last_load_ms = elapsed_ms
        self._readiness = EngineReadiness.READY
        return elapsed_ms

    def warm_up(self) -> None:
        """Run a short silent buffer through the loaded model to warm CPU caches."""
        if self._readiness is not EngineReadiness.READY or self._model is None:
            self.load()
        import numpy as np

        silence = np.zeros(16_000, dtype=np.float32)
        self._model.transcribe(silence)

    def transcribe(self, audio: LoadedAudio) -> TranscriptionResult:
        """Transcribe normalized 16 kHz mono float32 audio on CPU."""
        if audio.sample_rate != self.capabilities.required_sample_rate:
            raise ValueError(
                f"Expected {self.capabilities.required_sample_rate} Hz audio, "
                f"got {audio.sample_rate} Hz."
            )

        load_ms: float | None = None
        if self._readiness is not EngineReadiness.READY or self._model is None:
            load_ms = self.load()

        import numpy as np

        samples = np.asarray(audio.samples, dtype=np.float32)
        if samples.size == 0:
            return TranscriptionResult(
                text="",
                language=(self._language or ("en" if self._profile.english_only else "auto")),
                model_profile=self._profile.id,
                audio_duration_s=audio.duration_s,
                load_ms=load_ms,
                transcribe_ms=0.0,
            )

        start = time.perf_counter()
        target_lang = self._language or ("en" if self._profile.english_only else "auto")
        cpp_lang = "" if target_lang == "auto" else target_lang
        segments = self._model.transcribe(samples, language=cpp_lang)
        transcribe_ms = (time.perf_counter() - start) * 1000.0

        parts = [seg.text.strip() for seg in segments if getattr(seg, "text", "").strip()]
        text = " ".join(parts).strip()

        return TranscriptionResult(
            text=text,
            language=(self._language or ("en" if self._profile.english_only else "auto")),
            model_profile=self._profile.id,
            audio_duration_s=audio.duration_s,
            load_ms=load_ms,
            transcribe_ms=transcribe_ms,
        )

    def close(self) -> None:
        """Release the underlying whisper.cpp context."""
        self._model = None
        self._readiness = EngineReadiness.UNLOADED
        gc.collect()
