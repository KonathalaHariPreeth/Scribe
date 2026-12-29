"""Warm-RAM headless dictation daemon orchestrating hotkeys, mic capture, and delivery."""

from __future__ import annotations

import queue
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TextIO

from scribe.audio.mic_capture import AudioCaptureError, AudioRecorder
from scribe.delivery.base import DeliveryOutcome, DeliverySink, DeliveryStatus
from scribe.engines.base import EngineError, SpeechEngine
from scribe.platform.hotkey_parser import HotkeyAction
from scribe.platform.win32_delivery import WindowsCursorDeliverySink
from scribe.platform.win32_focus import FocusTarget, get_foreground_target
from scribe.platform.win32_hotkeys import HotkeyListener
from scribe.sessions.controller import SessionController, SessionResult
from scribe.sessions.types import RoutingMode, SessionState


@dataclass(frozen=True, slots=True)
class DaemonEvent:
    kind: str
    detail: str = ""


class DictationDaemon:
    """Headless foreground daemon keeping the speech model warm in RAM across utterances."""

    def __init__(
        self,
        *,
        engine: SpeechEngine,
        recorder: AudioRecorder,
        hotkey_listener: HotkeyListener,
        sink: DeliverySink | None = None,
        sinks: Sequence[DeliverySink] | None = None,
        mode: RoutingMode = RoutingMode.TYPE,
        warm_up_on_start: bool = True,
        focus_provider: Callable[[], FocusTarget | None] = get_foreground_target,
        status_stream: TextIO | None = None,
    ) -> None:
        self._engine = engine
        self._recorder = recorder
        self._hotkey_listener = hotkey_listener
        resolved_sinks: tuple[DeliverySink, ...] = (
            tuple(sinks) if sinks is not None else ((sink,) if sink is not None else ())
        )
        self._sink = sink if sink is not None else (resolved_sinks[0] if resolved_sinks else None)
        self._sinks = resolved_sinks
        self._controller = SessionController(engine=engine, sinks=resolved_sinks, mode=mode)
        self._warm_up_on_start = warm_up_on_start
        self._focus_provider = focus_provider
        self._status_stream: TextIO = status_stream if status_stream is not None else sys.stderr

        self._events: queue.Queue[DaemonEvent] = queue.Queue()
        self._stop_event = threading.Event()
        self._captured_target: FocusTarget | None = None
        self._results: list[SessionResult] = []

    @property
    def results(self) -> tuple[SessionResult, ...]:
        return tuple(self._results)

    def _log(self, message: str) -> None:
        self._status_stream.write(f"{message}\n")
        self._status_stream.flush()

    def handle_hotkey_action(self, action: HotkeyAction) -> None:
        """Enqueue a hotkey transition onto the daemon's single worker loop."""
        self._events.put(DaemonEvent(kind=action.value))

    def handle_max_duration(self) -> None:
        """Enqueue an automatic stop when max_utterance_s is reached."""
        self._events.put(DaemonEvent(kind="max_duration"))

    def request_shutdown(self) -> None:
        """Signal the daemon loop to exit cleanly."""
        self._stop_event.set()
        self._events.put(DaemonEvent(kind="shutdown"))

    def process_event(self, event: DaemonEvent) -> SessionResult | None:
        """Handle a single lifecycle event (exposed for deterministic unit testing)."""
        if event.kind == HotkeyAction.START.value:
            self._on_start()
            return None
        if event.kind in (HotkeyAction.STOP.value, "max_duration"):
            if event.kind == "max_duration":
                self._hotkey_listener.force_idle()
            return self._on_stop(reason=event.kind)
        if event.kind == HotkeyAction.CANCEL.value:
            self._on_cancel()
            return None
        return None

    def _on_start(self) -> None:
        if self._recorder.is_recording:
            return
        self._captured_target = self._focus_provider()
        try:
            self._recorder.start()
        except AudioCaptureError as exc:
            self._hotkey_listener.force_idle()
            self._log(f"[ERROR] Could not start microphone capture: {exc}")
            return

        target_name = (
            self._captured_target.process_name
            if self._captured_target and self._captured_target.process_name
            else "active window"
        )
        self._log(
            f"[LISTENING] Target: {target_name} (press hotkey again to finish, Esc to cancel)"
        )

    def _on_cancel(self) -> None:
        if self._recorder.is_recording:
            self._recorder.cancel()
        self._captured_target = None
        self._hotkey_listener.force_idle()
        self._log("[CANCELLED] Audio discarded.")

    def _on_stop(self, *, reason: str) -> SessionResult | None:
        if not self._recorder.is_recording:
            return None

        audio = self._recorder.stop()
        target = self._captured_target
        self._captured_target = None

        if audio.duration_s < 0.15:
            self._log("[SKIPPED] Utterance too short (<0.15s).")
            return None

        limit_note = " (max duration reached)" if reason == "max_duration" else ""
        self._log(f"[TRANSCRIBING] {audio.duration_s:.2f}s captured{limit_note}...")

        for sink in self._sinks:
            if isinstance(sink, WindowsCursorDeliverySink):
                sink.set_expected_target(target)

        try:
            result = self._controller.transcribe_audio(audio)
        except EngineError as exc:
            self._log(f"[ERROR] Engine failed: {exc}")
            return None

        self._results.append(result)
        self._report_result(result)
        return result

    def _report_result(self, result: SessionResult) -> None:
        if result.state is SessionState.FAILED:
            self._log(f"[FAILED] {result.error or 'Unknown transcription error.'}")
            return

        tr = result.transcription
        ms = f"{tr.transcribe_ms:.0f}ms" if tr is not None else "n/a"
        if not result.text:
            self._log(f"[NO_SPEECH] ({ms})")
            return

        if not result.outcomes:
            self._log(f"[COMPLETED] ({ms}) {result.text}")
            return

        for outcome in result.outcomes:
            self._log(self._format_outcome(outcome, ms=ms, text=result.text))

    def _format_outcome(self, outcome: DeliveryOutcome, *, ms: str, text: str) -> str:
        if outcome.status is DeliveryStatus.STDOUT_WRITTEN:
            return f"[DRY_RUN] ({ms}) Delivered to stdout."
        if outcome.status is DeliveryStatus.PASTE_SENT:
            return f"[DELIVERED] ({ms}) {outcome.detail}"
        if outcome.status is DeliveryStatus.TARGET_CHANGED:
            return f"[ABORTED] ({ms}) {outcome.detail}"
        if outcome.status is DeliveryStatus.UNSUPPORTED_CLIPBOARD:
            return f"[BLOCKED] ({ms}) {outcome.detail}"
        if outcome.status is DeliveryStatus.AGENT_ACKNOWLEDGED:
            return f"[AGENT_ACK] ({ms}) {outcome.detail}"
        if outcome.status is DeliveryStatus.NO_AGENT_CONNECTED:
            return f"[NO_AGENT] ({ms}) {outcome.detail}"
        if outcome.status is DeliveryStatus.SKIPPED_NO_SPEECH:
            return f"[NO_SPEECH] ({ms})"
        return f"[DELIVERY_ERROR] ({ms}) {outcome.detail or text}"

    def run_forever(self) -> int:
        """Warm the model, start global hotkeys, and block until Ctrl+C or shutdown."""
        if self._warm_up_on_start:
            t0 = time.perf_counter()
            self._engine.load()
            self._engine.warm_up()
            warm_ms = (time.perf_counter() - t0) * 1000.0
            self._log(f"[READY] Model warm in RAM ({warm_ms:.0f}ms). Press Ctrl+C to quit.")
        else:
            self._log("[READY] Engine configured for lazy load. Press Ctrl+C to quit.")

        self._hotkey_listener.start()
        try:
            while not self._stop_event.is_set():
                try:
                    event = self._events.get(timeout=0.2)
                except queue.Empty:
                    continue
                if event.kind == "shutdown":
                    break
                self.process_event(event)
        except KeyboardInterrupt:
            self._log("\n[STOPPING] Shutting down Scribe...")
        finally:
            self._hotkey_listener.stop()
            if self._recorder.is_recording:
                self._recorder.cancel()
            self._engine.close()
        return 0
