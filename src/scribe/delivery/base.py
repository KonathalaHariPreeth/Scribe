"""DeliverySink contract and per-destination outcome types."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, TextIO


class DeliveryStatus(StrEnum):
    """Explicit per-destination delivery outcome."""

    STDOUT_WRITTEN = "stdout_written"
    PASTE_SENT = "paste_sent"
    AGENT_ACKNOWLEDGED = "agent_acknowledged"
    TARGET_CHANGED = "target_changed"
    UNSUPPORTED_CLIPBOARD = "unsupported_clipboard"
    NO_AGENT_CONNECTED = "no_agent_connected"
    SKIPPED_NO_SPEECH = "skipped_no_speech"
    FAILED = "failed"


@dataclass(frozen=True)
class DeliveryOutcome:
    """Result returned by a single DeliverySink."""

    destination: str
    status: DeliveryStatus
    detail: str = ""


class DeliverySink(Protocol):
    """Accepts a final transcript for one destination and reports an explicit outcome."""

    @property
    def destination(self) -> str: ...

    def deliver(self, session_id: str, text: str) -> DeliveryOutcome: ...


class StdoutDeliverySink:
    """M1 headless CLI sink that writes the final transcript to a text stream."""

    def __init__(self, stream: TextIO | None = None) -> None:
        self._stream = stream or sys.stdout

    @property
    def destination(self) -> str:
        return "stdout"

    def deliver(self, session_id: str, text: str) -> DeliveryOutcome:
        del session_id
        self._stream.write(text + "\n")
        self._stream.flush()
        return DeliveryOutcome(
            destination=self.destination,
            status=DeliveryStatus.STDOUT_WRITTEN,
        )
