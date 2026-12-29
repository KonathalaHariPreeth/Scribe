"""SessionController owning state transitions and at-most-one delivery."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from scribe.audio.wav_loader import LoadedAudio
from scribe.delivery.base import DeliveryOutcome, DeliverySink, DeliveryStatus
from scribe.engines.base import SpeechEngine, TranscriptionResult
from scribe.sessions.types import RoutingMode, SessionState
from scribe.text.processor import TextProcessor, VerbatimTextProcessor


class SessionBusyError(RuntimeError):
    """Raised when a new trigger arrives while a session is still active."""


@dataclass(frozen=True)
class SessionResult:
    """Final record of a completed or failed dictation session."""

    session_id: str
    state: SessionState
    mode: RoutingMode
    text: str
    transcription: TranscriptionResult | None
    outcomes: tuple[DeliveryOutcome, ...]
    error: str | None = None


class SessionController:
    """Coordinates recognition, text processing, and at-most-one destination delivery."""

    def __init__(
        self,
        *,
        engine: SpeechEngine,
        text_processor: TextProcessor | None = None,
        sinks: tuple[DeliverySink, ...] = (),
        mode: RoutingMode = RoutingMode.TYPE,
    ) -> None:
        self._engine = engine
        self._text_processor: TextProcessor = text_processor or VerbatimTextProcessor()
        self._sinks = sinks
        self._mode = mode
        self._state = SessionState.IDLE
        self._delivered_keys: set[tuple[str, str]] = set()
        self._state_history: list[SessionState] = [SessionState.IDLE]

    @property
    def state(self) -> SessionState:
        return self._state

    @property
    def state_history(self) -> tuple[SessionState, ...]:
        return tuple(self._state_history)

    def _transition(self, new_state: SessionState) -> None:
        self._state = new_state
        self._state_history.append(new_state)

    def deliver_once(self, session_id: str, sink: DeliverySink, text: str) -> DeliveryOutcome:
        """Guarantee at-most-one delivery attempt per (session_id, destination)."""
        key = (session_id, sink.destination)
        if key in self._delivered_keys:
            raise RuntimeError(
                f"Duplicate delivery blocked for session '{session_id}' "
                f"to destination '{sink.destination}'."
            )
        self._delivered_keys.add(key)
        return sink.deliver(session_id, text)

    def transcribe_audio(self, audio: LoadedAudio) -> SessionResult:
        """Execute a complete offline transcription + delivery session."""
        if self._state is not SessionState.IDLE:
            raise SessionBusyError(
                f"Cannot start new session while controller is in state '{self._state.value}'."
            )

        session_id = f"s-{uuid.uuid4().hex[:12]}"
        latched_mode = self._mode
        self._transition(SessionState.TRANSCRIBING)

        try:
            transcription = self._engine.transcribe(audio)
        except Exception as exc:
            self._transition(SessionState.FAILED)
            self._transition(SessionState.IDLE)
            return SessionResult(
                session_id=session_id,
                state=SessionState.FAILED,
                mode=latched_mode,
                text="",
                transcription=None,
                outcomes=(),
                error=str(exc),
            )

        final_text = self._text_processor.process(transcription.text)

        if not final_text:
            outcomes = tuple(
                DeliveryOutcome(
                    destination=sink.destination,
                    status=DeliveryStatus.SKIPPED_NO_SPEECH,
                    detail="No speech detected in audio.",
                )
                for sink in self._sinks
            )
            self._transition(SessionState.COMPLETED)
            self._transition(SessionState.IDLE)
            return SessionResult(
                session_id=session_id,
                state=SessionState.COMPLETED,
                mode=latched_mode,
                text="",
                transcription=transcription,
                outcomes=outcomes,
            )

        self._transition(SessionState.DELIVERING)
        collected: list[DeliveryOutcome] = []
        had_exception = False
        error_msg: str | None = None

        for sink in self._sinks:
            try:
                outcome = self.deliver_once(session_id, sink, final_text)
            except Exception as exc:
                had_exception = True
                error_msg = str(exc)
                outcome = DeliveryOutcome(
                    destination=sink.destination,
                    status=DeliveryStatus.FAILED,
                    detail=str(exc),
                )
            collected.append(outcome)

        final_state = SessionState.FAILED if had_exception else SessionState.COMPLETED
        self._transition(final_state)
        self._transition(SessionState.IDLE)

        return SessionResult(
            session_id=session_id,
            state=final_state,
            mode=latched_mode,
            text=final_text,
            transcription=transcription,
            outcomes=tuple(collected),
            error=error_msg,
        )
