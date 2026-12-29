"""Loopback IPC security guards and JSON envelope serialization."""

from __future__ import annotations

import hmac
import json
import secrets
import time
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "::1", "localhost"})


class IpcSecurityError(ValueError):
    """Raised when an IPC binding or authentication invariant is violated."""


class IpcProtocolError(ValueError):
    """Raised when an incoming IPC JSON frame is malformed."""


class IpcMessageType(StrEnum):
    HELLO = "hello"
    STATUS = "status"
    TRANSCRIPT = "transcript"
    ACK = "ack"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class IpcEnvelope:
    type: IpcMessageType
    payload: dict[str, Any]
    ts: float
    session_id: str | None = None

    def to_json(self) -> str:
        body: dict[str, Any] = {
            "type": self.type.value,
            "ts": self.ts,
            "payload": self.payload,
        }
        if self.session_id is not None:
            body["session_id"] = self.session_id
        return json.dumps(body, separators=(",", ":"))

    @classmethod
    def create(
        cls,
        msg_type: IpcMessageType,
        payload: dict[str, Any],
        *,
        session_id: str | None = None,
    ) -> IpcEnvelope:
        return cls(
            type=msg_type,
            payload=payload,
            ts=round(time.time(), 3),
            session_id=session_id,
        )

    @classmethod
    def from_json(cls, raw: str) -> IpcEnvelope:
        try:
            data: Any = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise IpcProtocolError(f"Invalid IPC JSON payload: {exc}") from exc

        if not isinstance(data, dict):
            raise IpcProtocolError("IPC frame must be a JSON object.")

        raw_type = data.get("type")
        if not isinstance(raw_type, str):
            raise IpcProtocolError("IPC frame missing string 'type'.")
        try:
            msg_type = IpcMessageType(raw_type)
        except ValueError as exc:
            raise IpcProtocolError(f"Unsupported IPC message type: '{raw_type}'.") from exc

        raw_payload = data.get("payload")
        if not isinstance(raw_payload, dict):
            raise IpcProtocolError("IPC frame 'payload' must be a JSON object.")

        raw_ts = data.get("ts", 0.0)
        if isinstance(raw_ts, bool) or not isinstance(raw_ts, (int, float)):
            raise IpcProtocolError("IPC frame 'ts' must be a number.")

        raw_session_id = data.get("session_id")
        if raw_session_id is not None and not isinstance(raw_session_id, str):
            raise IpcProtocolError("IPC frame 'session_id' must be a string or null.")

        return cls(
            type=msg_type,
            payload=raw_payload,
            ts=float(raw_ts),
            session_id=raw_session_id,
        )


def assert_loopback_host(host: str) -> str:
    """Enforce loopback-only IPC binding (127.0.0.1, ::1, or localhost)."""
    normalized = host.strip().lower()
    if normalized not in LOOPBACK_HOSTS:
        raise IpcSecurityError(
            f"Refusing non-loopback IPC bind host '{host}'. "
            "Only 127.0.0.1, ::1, or localhost is permitted."
        )
    return normalized


def generate_session_token() -> str:
    """Create a cryptographically random ephemeral token for local IPC auth."""
    return secrets.token_urlsafe(32)


def verify_bearer_token(provided: str | None, expected: str) -> bool:
    """Verify an Authorization header or raw token in constant time."""
    if not provided or not expected:
        return False
    candidate = provided.strip()
    if candidate.lower().startswith("bearer "):
        candidate = candidate[7:].strip()
    if not candidate:
        return False
    return hmac.compare_digest(candidate, expected)
