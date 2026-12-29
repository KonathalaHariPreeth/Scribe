"""Unit tests for loopback IPC protocol, auth guards, and AgentDeliverySink."""

from __future__ import annotations

import pytest

from scribe.audio.wav_loader import LoadedAudio
from scribe.delivery.agent import AgentDeliverySink
from scribe.delivery.base import DeliveryOutcome, DeliveryStatus
from scribe.engines.base import EngineCapabilities, EngineReadiness, TranscriptionResult
from scribe.ipc.protocol import (
    IpcEnvelope,
    IpcMessageType,
    IpcProtocolError,
    IpcSecurityError,
    assert_loopback_host,
    generate_session_token,
    verify_bearer_token,
)
from scribe.sessions.controller import SessionController
from scribe.sessions.types import RoutingMode


class FakeAgentBridge:
    def __init__(
        self,
        *,
        connected: bool = True,
        ack: bool = True,
        raise_error: bool = False,
    ) -> None:
        self.connected = connected
        self.ack = ack
        self.raise_error = raise_error
        self.sent: list[tuple[str, str]] = []

    def has_connected_agent(self) -> bool:
        return self.connected

    def send_transcript(self, session_id: str, text: str, *, timeout_s: float) -> bool:
        del timeout_s
        if self.raise_error:
            raise RuntimeError("socket closed")
        self.sent.append((session_id, text))
        return self.ack


class StubCursorSink:
    def __init__(self) -> None:
        self.delivered: list[str] = []

    @property
    def destination(self) -> str:
        return "cursor"

    def deliver(self, session_id: str, text: str) -> DeliveryOutcome:
        del session_id
        self.delivered.append(text)
        return DeliveryOutcome(destination="cursor", status=DeliveryStatus.PASTE_SENT)


class StubEngine:
    @property
    def readiness(self) -> EngineReadiness:
        return EngineReadiness.READY

    @property
    def capabilities(self) -> EngineCapabilities:
        return EngineCapabilities(name="stub", backend="stub", cpu_only=True)

    def load(self) -> float:
        return 0.0

    def warm_up(self) -> None:
        pass

    def transcribe(self, audio: LoadedAudio) -> TranscriptionResult:
        return TranscriptionResult(
            text="open terminal",
            language="en",
            model_profile="stub",
            audio_duration_s=audio.duration_s,
            load_ms=None,
            transcribe_ms=5.0,
        )

    def close(self) -> None:
        pass


def test_loopback_host_enforcement() -> None:
    assert assert_loopback_host("127.0.0.1") == "127.0.0.1"
    assert assert_loopback_host("LOCALHOST") == "localhost"
    assert assert_loopback_host("::1") == "::1"

    for bad_host in ("0.0.0.0", "192.168.1.10", "example.com", ""):
        with pytest.raises(IpcSecurityError):
            assert_loopback_host(bad_host)


def test_bearer_token_verification() -> None:
    token = generate_session_token()
    assert len(token) >= 32
    assert verify_bearer_token(token, token) is True
    assert verify_bearer_token(f"Bearer {token}", token) is True
    assert verify_bearer_token("Bearer wrong-token", token) is False
    assert verify_bearer_token(None, token) is False
    assert verify_bearer_token("", token) is False


def test_ipc_envelope_roundtrip_and_validation() -> None:
    env = IpcEnvelope.create(
        IpcMessageType.TRANSCRIPT,
        {"text": "hello agent"},
        session_id="s-123",
    )
    decoded = IpcEnvelope.from_json(env.to_json())
    assert decoded.type is IpcMessageType.TRANSCRIPT
    assert decoded.payload == {"text": "hello agent"}
    assert decoded.session_id == "s-123"

    with pytest.raises(IpcProtocolError):
        IpcEnvelope.from_json("not json")
    with pytest.raises(IpcProtocolError):
        IpcEnvelope.from_json('{"type": "unknown", "payload": {}}')


def test_agent_delivery_sink_outcomes() -> None:
    no_client = AgentDeliverySink(bridge=FakeAgentBridge(connected=False))
    assert no_client.deliver("s-1", "hi").status is DeliveryStatus.NO_AGENT_CONNECTED
    assert no_client.deliver("s-1", "").status is DeliveryStatus.SKIPPED_NO_SPEECH

    ok_bridge = FakeAgentBridge(connected=True, ack=True)
    ok_sink = AgentDeliverySink(bridge=ok_bridge)
    assert ok_sink.deliver("s-2", "run tests").status is DeliveryStatus.AGENT_ACKNOWLEDGED
    assert ok_bridge.sent == [("s-2", "run tests")]

    timeout_sink = AgentDeliverySink(bridge=FakeAgentBridge(connected=True, ack=False))
    assert timeout_sink.deliver("s-3", "run tests").status is DeliveryStatus.FAILED

    err_sink = AgentDeliverySink(bridge=FakeAgentBridge(connected=True, raise_error=True))
    assert err_sink.deliver("s-4", "run tests").status is DeliveryStatus.FAILED


def test_both_mode_delivers_to_cursor_and_agent() -> None:
    cursor = StubCursorSink()
    bridge = FakeAgentBridge(connected=True, ack=True)
    agent = AgentDeliverySink(bridge=bridge)

    controller = SessionController(
        engine=StubEngine(),
        sinks=(cursor, agent),
        mode=RoutingMode.BOTH,
    )
    audio = LoadedAudio(
        samples=[0.0] * 1600,
        sample_rate=16000,
        duration_s=0.1,
        source_sample_rate=16000,
        source_channels=1,
    )
    result = controller.transcribe_audio(audio)
    assert cursor.delivered == ["open terminal"]
    assert len(bridge.sent) == 1
    assert [o.status for o in result.outcomes] == [
        DeliveryStatus.PASTE_SENT,
        DeliveryStatus.AGENT_ACKNOWLEDGED,
    ]
