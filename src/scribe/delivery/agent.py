"""Local agent delivery sink backed by an IPC bridge."""

from __future__ import annotations

from typing import Protocol

from scribe.delivery.base import DeliveryOutcome, DeliveryStatus


class AgentBridge(Protocol):
    """Transport abstraction for delivering transcripts to a connected local agent."""

    def has_connected_agent(self) -> bool: ...

    def send_transcript(self, session_id: str, text: str, *, timeout_s: float) -> bool: ...


class AgentDeliverySink:
    """DeliverySink that forwards transcripts to a connected loopback agent client."""

    def __init__(self, *, bridge: AgentBridge, ack_timeout_s: float = 2.0) -> None:
        self._bridge = bridge
        self._ack_timeout_s = ack_timeout_s

    @property
    def destination(self) -> str:
        return "agent"

    def deliver(self, session_id: str, text: str) -> DeliveryOutcome:
        if not text:
            return DeliveryOutcome(
                destination=self.destination,
                status=DeliveryStatus.SKIPPED_NO_SPEECH,
                detail="No text to deliver.",
            )

        if not self._bridge.has_connected_agent():
            return DeliveryOutcome(
                destination=self.destination,
                status=DeliveryStatus.NO_AGENT_CONNECTED,
                detail="No local agent client is connected to the loopback IPC server.",
            )

        try:
            acknowledged = self._bridge.send_transcript(
                session_id,
                text,
                timeout_s=self._ack_timeout_s,
            )
        except Exception as exc:
            return DeliveryOutcome(
                destination=self.destination,
                status=DeliveryStatus.FAILED,
                detail=f"Agent delivery failed: {exc}",
            )

        if acknowledged:
            return DeliveryOutcome(
                destination=self.destination,
                status=DeliveryStatus.AGENT_ACKNOWLEDGED,
                detail="Transcript acknowledged by connected local agent.",
            )

        return DeliveryOutcome(
            destination=self.destination,
            status=DeliveryStatus.FAILED,
            detail=f"Connected agent did not acknowledge within {self._ack_timeout_s:.1f}s.",
        )
