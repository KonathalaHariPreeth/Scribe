"""Core session lifecycle and routing enums."""

from __future__ import annotations

from enum import StrEnum


class RoutingMode(StrEnum):
    """Explicit final-transcript routing mode."""

    TYPE = "type"
    AGENT = "agent"
    BOTH = "both"


class SessionState(StrEnum):
    """Session lifecycle state (independent from EngineReadiness)."""

    IDLE = "idle"
    LISTENING = "listening"
    TRANSCRIBING = "transcribing"
    DELIVERING = "delivering"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"
