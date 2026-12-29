from __future__ import annotations

import array

import pytest

from scribe.audio.wav_loader import LoadedAudio
from scribe.delivery.base import DeliveryOutcome, DeliveryStatus
from scribe.engines.base import (
    EngineCapabilities,
    EngineReadiness,
    ModelLoadError,
    TranscriptionResult,
)
from scribe.sessions.controller import SessionController
from scribe.sessions.types import RoutingMode, SessionState


class FakeSpeechEngine:
    """Test-only speech engine double (never used in runtime code)."""

    def __init__(self, *, text: str = "Hello local world.", fail: bool = False) -> None:
        self._text = text
        self._fail = fail
        self._readiness = EngineReadiness.UNLOADED

    @property
    def readiness(self) -> EngineReadiness:
        return self._readiness

    @property
    def capabilities(self) -> EngineCapabilities:
        return EngineCapabilities(name="fake", backend="fake", cpu_only=True)

    def load(self) -> float:
        self._readiness = EngineReadiness.READY
        return 1.0

    def warm_up(self) -> None:
        self.load()

    def transcribe(self, audio: LoadedAudio) -> TranscriptionResult:
        if self._fail:
            self._readiness = EngineReadiness.FAILED
            raise ModelLoadError("Simulated engine failure")
        if self._readiness is not EngineReadiness.READY:
            self.load()
        return TranscriptionResult(
            text=self._text,
            language="en",
            model_profile="fake-profile",
            audio_duration_s=audio.duration_s,
            load_ms=1.0,
            transcribe_ms=2.0,
        )

    def close(self) -> None:
        self._readiness = EngineReadiness.UNLOADED


class RecordingSink:
    def __init__(self, destination: str = "test_sink") -> None:
        self._destination = destination
        self.delivered: list[tuple[str, str]] = []

    @property
    def destination(self) -> str:
        return self._destination

    def deliver(self, session_id: str, text: str) -> DeliveryOutcome:
        self.delivered.append((session_id, text))
        return DeliveryOutcome(destination=self._destination, status=DeliveryStatus.STDOUT_WRITTEN)


def _sample_audio() -> LoadedAudio:
    return LoadedAudio(
        samples=array.array("f", [0.0] * 1600),
        sample_rate=16_000,
        duration_s=0.1,
        source_sample_rate=16_000,
        source_channels=1,
    )


def test_successful_session_lifecycle_and_delivery() -> None:
    engine = FakeSpeechEngine(text="  Dictated verbatim.  ")
    sink = RecordingSink()
    controller = SessionController(engine=engine, sinks=(sink,), mode=RoutingMode.TYPE)

    result = controller.transcribe_audio(_sample_audio())

    assert result.state is SessionState.COMPLETED
    assert result.text == "Dictated verbatim."
    assert len(sink.delivered) == 1
    assert sink.delivered[0][1] == "Dictated verbatim."
    assert controller.state is SessionState.IDLE
    assert controller.state_history == (
        SessionState.IDLE,
        SessionState.TRANSCRIBING,
        SessionState.DELIVERING,
        SessionState.COMPLETED,
        SessionState.IDLE,
    )


def test_no_speech_skips_delivery() -> None:
    engine = FakeSpeechEngine(text="   ")
    sink = RecordingSink()
    controller = SessionController(engine=engine, sinks=(sink,))

    result = controller.transcribe_audio(_sample_audio())

    assert result.state is SessionState.COMPLETED
    assert result.text == ""
    assert len(sink.delivered) == 0
    assert result.outcomes[0].status is DeliveryStatus.SKIPPED_NO_SPEECH


def test_engine_failure_blocks_delivery_and_returns_idle() -> None:
    engine = FakeSpeechEngine(fail=True)
    sink = RecordingSink()
    controller = SessionController(engine=engine, sinks=(sink,))

    result = controller.transcribe_audio(_sample_audio())

    assert result.state is SessionState.FAILED
    assert result.error == "Simulated engine failure"
    assert len(sink.delivered) == 0
    assert controller.state is SessionState.IDLE


def test_at_most_one_delivery_per_session_destination() -> None:
    engine = FakeSpeechEngine()
    sink = RecordingSink()
    controller = SessionController(engine=engine, sinks=(sink,))

    first = controller.deliver_once("s-fixed", sink, "once")
    assert first.status is DeliveryStatus.STDOUT_WRITTEN
    with pytest.raises(RuntimeError, match="Duplicate delivery blocked"):
        controller.deliver_once("s-fixed", sink, "twice")
