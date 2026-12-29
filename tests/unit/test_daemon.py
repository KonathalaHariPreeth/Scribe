"""Unit tests for DictationDaemon lifecycle without hardware audio or Win32 hooks."""

from __future__ import annotations

import io

from scribe.audio.wav_loader import LoadedAudio
from scribe.daemon import DaemonEvent, DictationDaemon
from scribe.delivery.base import DeliveryOutcome, DeliveryStatus
from scribe.engines.base import EngineCapabilities, EngineReadiness, TranscriptionResult
from scribe.platform.hotkey_parser import HotkeyAction
from scribe.platform.win32_focus import FocusTarget


class FakeEngine:
    def __init__(self, transcript: str = "hello world") -> None:
        self.transcript = transcript
        self.loaded = False
        self.warmed = False
        self.closed = False

    @property
    def readiness(self) -> EngineReadiness:
        return EngineReadiness.READY

    @property
    def capabilities(self) -> EngineCapabilities:
        return EngineCapabilities(name="fake", backend="fake", cpu_only=True)

    def load(self) -> float:
        self.loaded = True
        return 0.0

    def warm_up(self) -> None:
        self.warmed = True

    def transcribe(self, audio: LoadedAudio) -> TranscriptionResult:
        return TranscriptionResult(
            text=self.transcript,
            language="en",
            model_profile="fake",
            audio_duration_s=audio.duration_s,
            load_ms=None,
            transcribe_ms=12.5,
        )

    def close(self) -> None:
        self.closed = True


class FakeRecorder:
    def __init__(self, duration_s: float = 1.5) -> None:
        self.duration_s = duration_s
        self._recording = False
        self.cancelled = False

    @property
    def is_recording(self) -> bool:
        return self._recording

    def start(self) -> None:
        self._recording = True

    def stop(self) -> LoadedAudio:
        self._recording = False
        return LoadedAudio(
            samples=[0.0] * int(self.duration_s * 16000),
            sample_rate=16000,
            duration_s=self.duration_s,
            source_sample_rate=16000,
            source_channels=1,
        )

    def cancel(self) -> None:
        self._recording = False
        self.cancelled = True


class FakeHotkeyListener:
    def __init__(self) -> None:
        self.idle_resets = 0

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def force_idle(self) -> None:
        self.idle_resets += 1


class FakeSink:
    def __init__(self) -> None:
        self.delivered: list[str] = []

    @property
    def destination(self) -> str:
        return "fake"

    def deliver(self, session_id: str, text: str) -> DeliveryOutcome:
        del session_id
        self.delivered.append(text)
        return DeliveryOutcome(
            destination=self.destination,
            status=DeliveryStatus.PASTE_SENT,
            detail="ok",
        )


def test_daemon_start_stop_transcribes_and_delivers() -> None:
    engine = FakeEngine("test dictation")
    recorder = FakeRecorder(duration_s=2.0)
    listener = FakeHotkeyListener()
    sink = FakeSink()
    log_buf = io.StringIO()

    daemon = DictationDaemon(
        engine=engine,
        recorder=recorder,
        hotkey_listener=listener,
        sink=sink,
        focus_provider=lambda: FocusTarget(hwnd=1, pid=1, process_name="notepad.exe"),
        status_stream=log_buf,
    )

    daemon.process_event(DaemonEvent(kind=HotkeyAction.START.value))
    assert recorder.is_recording is True

    result = daemon.process_event(DaemonEvent(kind=HotkeyAction.STOP.value))
    assert result is not None
    assert result.text == "test dictation"
    assert sink.delivered == ["test dictation"]


def test_daemon_cancel_discards_without_delivery() -> None:
    engine = FakeEngine("should not run")
    recorder = FakeRecorder(duration_s=2.0)
    listener = FakeHotkeyListener()
    sink = FakeSink()

    daemon = DictationDaemon(
        engine=engine,
        recorder=recorder,
        hotkey_listener=listener,
        sink=sink,
        focus_provider=lambda: None,
        status_stream=io.StringIO(),
    )

    daemon.process_event(DaemonEvent(kind=HotkeyAction.START.value))
    daemon.process_event(DaemonEvent(kind=HotkeyAction.CANCEL.value))
    assert recorder.cancelled is True
    assert sink.delivered == []
    assert listener.idle_resets == 1
