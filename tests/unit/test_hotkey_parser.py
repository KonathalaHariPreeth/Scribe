"""Unit tests for hotkey parsing and toggle/hold/cancel state transitions."""

from __future__ import annotations

import pytest

from scribe.platform.hotkey_parser import (
    VK_ESCAPE,
    HotkeyAction,
    HotkeyError,
    HotkeyStateMachine,
    parse_hotkey,
)


def test_parse_hotkey_variants() -> None:
    spec = parse_hotkey("Ctrl+Shift+Space")
    assert spec.modifiers == frozenset({"ctrl", "shift"})
    assert spec.key == "space"
    assert spec.vk_code == 0x20

    f9 = parse_hotkey("Alt+F9")
    assert f9.modifiers == frozenset({"alt"})
    assert f9.vk_code == 0x78


def test_parse_hotkey_rejects_invalid_specs() -> None:
    with pytest.raises(HotkeyError):
        parse_hotkey("")
    with pytest.raises(HotkeyError):
        parse_hotkey("Ctrl+Shift")
    with pytest.raises(HotkeyError):
        parse_hotkey("Ctrl+A+B")


def test_toggle_state_machine_ignores_repeat_and_supports_escape_cancel() -> None:
    sm = HotkeyStateMachine(toggle=parse_hotkey("Ctrl+Shift+Space"))

    assert sm.on_key_event(0xA2, is_down=True) is None  # LCtrl
    assert sm.on_key_event(0xA0, is_down=True) is None  # LShift
    assert sm.on_key_event(0x20, is_down=True) is HotkeyAction.START
    # Key auto-repeat while still held must be ignored
    assert sm.on_key_event(0x20, is_down=True) is None
    assert sm.on_key_event(0x20, is_down=False) is None

    # Escape cancels while listening
    assert sm.on_key_event(VK_ESCAPE, is_down=True) is HotkeyAction.CANCEL
    assert sm.is_listening is False

    # Second toggle starts then stops cleanly
    assert sm.on_key_event(0x20, is_down=True) is HotkeyAction.START
    assert sm.on_key_event(0x20, is_down=False) is None
    assert sm.on_key_event(0x20, is_down=True) is HotkeyAction.STOP
    assert sm.is_listening is False


def test_hold_state_machine_stops_on_key_or_modifier_release() -> None:
    sm = HotkeyStateMachine(hold=parse_hotkey("Ctrl+Alt+Space"))

    sm.on_key_event(0xA2, is_down=True)
    sm.on_key_event(0xA4, is_down=True)
    assert sm.on_key_event(0x20, is_down=True) is HotkeyAction.START
    # Repeat while holding does not re-trigger
    assert sm.on_key_event(0x20, is_down=True) is None
    # Releasing main key stops
    assert sm.on_key_event(0x20, is_down=False) is HotkeyAction.STOP
    assert sm.is_listening is False

    # Starting again and releasing a modifier also stops
    assert sm.on_key_event(0x20, is_down=True) is HotkeyAction.START
    assert sm.on_key_event(0xA2, is_down=False) is HotkeyAction.STOP
    assert sm.is_listening is False
