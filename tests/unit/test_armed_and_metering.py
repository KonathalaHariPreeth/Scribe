"""Unit tests for ArmedHotkeyStateMachine and live audio level/pitch metering."""

from __future__ import annotations

from scribe.audio.metered_capture import compute_level_and_pitch
from scribe.platform.armed_hotkeys import (
    VK_ESCAPE,
    VK_R,
    VK_RETURN,
    VK_SPACE,
    ArmedEvent,
    ArmedHotkeyStateMachine,
    ArmedState,
)
from scribe.platform.hotkey_parser import parse_hotkey


def _state(sm: ArmedHotkeyStateMachine) -> ArmedState:
    return sm.state


def test_armed_hotkey_flow_arm_record_stop_and_cancel() -> None:
    spec = parse_hotkey("Ctrl+Shift+Space")
    assert spec is not None
    sm = ArmedHotkeyStateMachine(spec)

    # Idle: normal R and Enter pass through untouched
    assert sm.on_key_down(VK_R, frozenset()) == (None, False)
    sm.on_key_up(VK_R)
    assert sm.on_key_down(VK_RETURN, frozenset()) == (None, False)
    sm.on_key_up(VK_RETURN)

    # Ctrl+Shift+Space arms the top-center orb
    assert sm.on_key_down(VK_SPACE, spec.modifiers) == (ArmedEvent.ARM, True)
    sm.on_key_up(VK_SPACE)
    assert _state(sm) is ArmedState.ARMED

    # R starts recording and is swallowed
    assert sm.on_key_down(VK_R, frozenset({"shift"})) == (ArmedEvent.START, True)
    assert _state(sm) is ArmedState.RECORDING
    assert sm.on_key_up(VK_R) == (ArmedEvent.STOP, True)

    # Releasing R returns to ARMED, so a subsequent Enter is not swallowed
    assert _state(sm) is ArmedState.ARMED
    assert sm.on_key_down(VK_RETURN, frozenset()) == (None, False)
    sm.on_key_up(VK_RETURN)
    assert sm.on_key_down(VK_ESCAPE, frozenset()) == (ArmedEvent.DISMISS, True)
    sm.on_key_up(VK_ESCAPE)
    assert _state(sm) is ArmedState.IDLE

    # Arm -> Shift+R -> Esc cancels cleanly
    sm.on_key_down(VK_SPACE, spec.modifiers)
    sm.on_key_up(VK_SPACE)
    assert sm.on_key_down(VK_R, frozenset({"shift"})) == (ArmedEvent.START, True)
    assert _state(sm) is ArmedState.RECORDING
    assert sm.on_key_down(VK_ESCAPE, frozenset()) == (ArmedEvent.CANCEL, True)
    sm.on_key_up(VK_ESCAPE)
    assert _state(sm) is ArmedState.ARMED
    assert sm.on_key_down(VK_ESCAPE, frozenset()) == (ArmedEvent.DISMISS, True)
    sm.on_key_up(VK_ESCAPE)
    assert _state(sm) is ArmedState.IDLE


def test_compute_level_and_pitch_distinguishes_silence_and_voice() -> None:
    assert compute_level_and_pitch([0.0] * 256) == (0.0, 0.0)
    loud_high = [0.18 if i % 2 == 0 else -0.18 for i in range(256)]
    level, pitch = compute_level_and_pitch(loud_high)
    assert level > 0.8
    assert pitch > 0.8
