"""Hotkey string parsing, virtual-key mapping, and toggle/hold state machine."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

VK_ESCAPE = 0x1B

MODIFIER_ALIASES: dict[str, str] = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "shift": "shift",
    "alt": "alt",
    "menu": "alt",
    "win": "win",
    "windows": "win",
    "super": "win",
    "meta": "win",
}

MODIFIER_VK_CODES: dict[str, int] = {
    "ctrl": 0x11,
    "shift": 0x10,
    "alt": 0x12,
    "win": 0x5B,
}

VK_TO_MODIFIER: dict[int, str] = {
    0x11: "ctrl",
    0xA2: "ctrl",  # VK_LCONTROL
    0xA3: "ctrl",  # VK_RCONTROL
    0x10: "shift",
    0xA0: "shift",  # VK_LSHIFT
    0xA1: "shift",  # VK_RSHIFT
    0x12: "alt",
    0xA4: "alt",  # VK_LMENU
    0xA5: "alt",  # VK_RMENU
    0x5B: "win",  # VK_LWIN
    0x5C: "win",  # VK_RWIN
}

SPECIAL_KEY_VK_CODES: dict[str, int] = {
    "space": 0x20,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "backspace": 0x08,
    "insert": 0x2D,
    "delete": 0x2E,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "pause": 0x13,
    "capslock": 0x14,
    "numlock": 0x90,
    "scrolllock": 0x91,
    ";": 0xBA,
    "=": 0xBB,
    ",": 0xBC,
    "-": 0xBD,
    ".": 0xBE,
    "/": 0xBF,
    "`": 0xC0,
    "[": 0xDB,
    "\\": 0xDC,
    "]": 0xDD,
    "'": 0xDE,
}


class HotkeyError(ValueError):
    """Raised when a hotkey specification cannot be parsed or bound."""


class HotkeyAction(StrEnum):
    START = "start"
    STOP = "stop"
    CANCEL = "cancel"


@dataclass(frozen=True, slots=True)
class HotkeySpec:
    raw: str
    modifiers: frozenset[str]
    key: str
    vk_code: int


def modifier_name_for_vk(vk_code: int) -> str | None:
    """Return canonical modifier name ('ctrl', 'shift', 'alt', 'win') for a Win32 VK code."""
    return VK_TO_MODIFIER.get(vk_code)


def _key_name_to_vk(key: str) -> int:
    lower = key.lower()
    if lower in SPECIAL_KEY_VK_CODES:
        return SPECIAL_KEY_VK_CODES[lower]
    if len(lower) == 1 and "a" <= lower <= "z":
        return ord(lower.upper())
    if len(lower) == 1 and "0" <= lower <= "9":
        return ord(lower)
    if lower.startswith("f") and lower[1:].isdigit():
        fn_num = int(lower[1:])
        if 1 <= fn_num <= 24:
            return 0x6F + fn_num
    raise HotkeyError(f"Unsupported hotkey key token: '{key}'.")


def parse_hotkey(spec: str) -> HotkeySpec:
    """Parse a hotkey chord such as 'Ctrl+Shift+Space' or 'Ctrl+V' into a HotkeySpec."""
    cleaned = spec.strip()
    if not cleaned:
        raise HotkeyError("Hotkey specification cannot be empty.")

    tokens = [part.strip() for part in cleaned.split("+") if part.strip()]
    if not tokens:
        raise HotkeyError(f"Invalid hotkey specification: '{spec}'.")

    modifiers: set[str] = set()
    main_key: str | None = None
    for token in tokens:
        lower = token.lower()
        if lower in MODIFIER_ALIASES:
            modifiers.add(MODIFIER_ALIASES[lower])
        else:
            if main_key is not None:
                raise HotkeyError(
                    f"Hotkey '{spec}' has multiple non-modifier keys ('{main_key}', '{token}')."
                )
            main_key = lower

    if main_key is None:
        raise HotkeyError(f"Hotkey '{spec}' must include a non-modifier trigger key.")

    vk_code = _key_name_to_vk(main_key)
    return HotkeySpec(
        raw=cleaned,
        modifiers=frozenset(modifiers),
        key=main_key,
        vk_code=vk_code,
    )


class HotkeyStateMachine:
    """Deterministic state machine for toggle, hold (push-to-talk), and Escape cancel."""

    def __init__(
        self,
        *,
        toggle: HotkeySpec | None = None,
        hold: HotkeySpec | None = None,
    ) -> None:
        if toggle is None and hold is None:
            raise HotkeyError("At least one hotkey (toggle or hold) must be configured.")
        self._toggle = toggle
        self._hold = hold
        self._pressed_modifier_vks: dict[str, set[int]] = {
            "ctrl": set(),
            "shift": set(),
            "alt": set(),
            "win": set(),
        }
        self._listening = False
        self._active_mode: str | None = None
        self._toggle_latched = False

    @property
    def is_listening(self) -> bool:
        return self._listening

    def _active_modifiers(self) -> frozenset[str]:
        return frozenset(name for name, vks in self._pressed_modifier_vks.items() if vks)

    def force_idle(self) -> None:
        """Synchronize state back to idle after timeout, cancel, or capture failure."""
        self._listening = False
        self._active_mode = None

    def on_key_event(self, vk_code: int, *, is_down: bool) -> HotkeyAction | None:
        """Process a single low-level keyboard transition and return any triggered action."""
        mod = modifier_name_for_vk(vk_code)
        if mod is not None:
            if is_down:
                self._pressed_modifier_vks[mod].add(vk_code)
            else:
                self._pressed_modifier_vks[mod].discard(vk_code)
                if (
                    self._listening
                    and self._active_mode == "hold"
                    and self._hold is not None
                    and mod in self._hold.modifiers
                    and mod not in self._active_modifiers()
                ):
                    self._listening = False
                    self._active_mode = None
                    return HotkeyAction.STOP
            return None

        if not is_down:
            if self._toggle is not None and vk_code == self._toggle.vk_code:
                self._toggle_latched = False
            if (
                self._listening
                and self._active_mode == "hold"
                and self._hold is not None
                and vk_code == self._hold.vk_code
            ):
                self._listening = False
                self._active_mode = None
                return HotkeyAction.STOP
            return None

        if vk_code == VK_ESCAPE and self._listening:
            self._listening = False
            self._active_mode = None
            return HotkeyAction.CANCEL

        mods = self._active_modifiers()

        if (
            self._toggle is not None
            and vk_code == self._toggle.vk_code
            and mods == self._toggle.modifiers
        ):
            if self._toggle_latched:
                return None
            self._toggle_latched = True
            if not self._listening:
                self._listening = True
                self._active_mode = "toggle"
                return HotkeyAction.START
            self._listening = False
            self._active_mode = None
            return HotkeyAction.STOP

        if (
            self._hold is not None
            and vk_code == self._hold.vk_code
            and mods == self._hold.modifiers
            and not self._listening
        ):
            self._listening = True
            self._active_mode = "hold"
            return HotkeyAction.START

        return None
