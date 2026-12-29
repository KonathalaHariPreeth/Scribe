"""Win32 hotkey listener: Arm (shortcut) -> Shift or Shift+R (hold) -> release/Enter (stop)."""

from __future__ import annotations

import contextlib
import ctypes
import sys
import threading
from collections.abc import Callable
from ctypes import wintypes
from enum import StrEnum
from typing import Any

from scribe.platform.hotkey_parser import HotkeySpec
from scribe.platform.win32_hotkeys import HotkeyHookError

WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_QUIT = 0x0012
LLKHF_INJECTED = 0x10

VK_RETURN = 0x0D
VK_ESCAPE = 0x1B
VK_SPACE = 0x20
VK_R = 0x52
VK_CONTROL = 0x11
VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3
VK_SHIFT = 0x10
VK_LSHIFT = 0xA0
VK_RSHIFT = 0xA1
VK_MENU = 0x12
VK_LMENU = 0xA4
VK_RMENU = 0xA5
VK_LWIN = 0x5B
VK_RWIN = 0x5C

_SHIFT_VKS = {VK_SHIFT, VK_LSHIFT, VK_RSHIFT}
_MODIFIER_VKS = {
    VK_CONTROL,
    VK_LCONTROL,
    VK_RCONTROL,
    VK_SHIFT,
    VK_LSHIFT,
    VK_RSHIFT,
    VK_MENU,
    VK_LMENU,
    VK_RMENU,
    VK_LWIN,
    VK_RWIN,
}

_NAMED_VKS: dict[str, int] = {
    "space": VK_SPACE,
    "enter": VK_RETURN,
    "return": VK_RETURN,
    "esc": VK_ESCAPE,
    "escape": VK_ESCAPE,
}


def _key_name_to_vk(key: str) -> int:
    low = key.strip().lower()
    if low in _NAMED_VKS:
        return _NAMED_VKS[low]
    if len(low) == 1 and ("a" <= low <= "z" or "0" <= low <= "9"):
        return ord(low.upper())
    if low.startswith("f") and low[1:].isdigit():
        num = int(low[1:])
        if 1 <= num <= 24:
            return 0x6F + num
    raise ValueError(f"Unsupported key name for Win32 VK lookup: {key!r}")


class ArmedState(StrEnum):
    IDLE = "idle"
    ARMED = "armed"
    RECORDING = "recording"


class ArmedEvent(StrEnum):
    ARM = "arm"
    DISMISS = "dismiss"
    START = "start"
    STOP = "stop"
    CANCEL = "cancel"


class ArmedHotkeyStateMachine:
    """State machine: Arm (shortcut) -> Shift or Shift+R (hold) -> release/Enter (stop)."""

    def __init__(self, arm_spec: HotkeySpec) -> None:
        self._arm_spec = arm_spec
        self._arm_vk = _key_name_to_vk(arm_spec.key)
        self._state = ArmedState.IDLE
        self._held_keys: set[int] = set()
        self._shift_r_active = False
        self._shift_hold_active = False

    @property
    def state(self) -> ArmedState:
        return self._state

    def force_idle(self) -> None:
        self._state = ArmedState.IDLE
        self._held_keys.clear()
        self._shift_r_active = False
        self._shift_hold_active = False

    def _has_shift(self, modifiers: frozenset[str]) -> bool:
        return "shift" in modifiers or any(vk in self._held_keys for vk in _SHIFT_VKS)

    def _matches_arm_shortcut(self, vk: int, modifiers: frozenset[str]) -> bool:
        return vk == self._arm_vk and modifiers == self._arm_spec.modifiers

    def on_key_down(
        self,
        vk: int,
        modifiers: frozenset[str],
    ) -> tuple[ArmedEvent | None, bool]:
        """Process a key-down and return (event, swallow_key)."""
        is_repeat = vk in self._held_keys
        self._held_keys.add(vk)

        if is_repeat:
            swallow_repeat = self._matches_arm_shortcut(vk, modifiers) or (
                self._state is ArmedState.RECORDING and vk in (VK_R, VK_RETURN)
            )
            return None, swallow_repeat

        if self._state is ArmedState.IDLE:
            if self._matches_arm_shortcut(vk, modifiers):
                self._state = ArmedState.ARMED
                return ArmedEvent.ARM, True
            return None, False

        if self._state is ArmedState.ARMED:
            if (
                vk in _SHIFT_VKS
                and "ctrl" not in modifiers
                and "alt" not in modifiers
                and "win" not in modifiers
            ):
                self._state = ArmedState.RECORDING
                self._shift_hold_active = True
                self._shift_r_active = False
                return ArmedEvent.START, False
            if (
                vk == VK_R
                and self._has_shift(modifiers)
                and "ctrl" not in modifiers
                and "alt" not in modifiers
            ):
                self._state = ArmedState.RECORDING
                self._shift_r_active = True
                self._shift_hold_active = False
                return ArmedEvent.START, True
            if vk == VK_ESCAPE or self._matches_arm_shortcut(vk, modifiers):
                self._state = ArmedState.IDLE
                self._shift_r_active = False
                self._shift_hold_active = False
                return ArmedEvent.DISMISS, True
            return None, False

        if vk == VK_RETURN or self._matches_arm_shortcut(vk, modifiers):
            self._state = ArmedState.ARMED
            self._shift_r_active = False
            self._shift_hold_active = False
            return ArmedEvent.STOP, True
        if vk == VK_ESCAPE:
            self._state = ArmedState.ARMED
            self._shift_r_active = False
            self._shift_hold_active = False
            return ArmedEvent.CANCEL, True
        return None, False

    def on_key_up(self, vk: int) -> tuple[ArmedEvent | None, bool]:
        """Release Shift or R to stop recording and return to the armed orb."""
        was_swallowed = vk == VK_R and self._shift_r_active
        self._held_keys.discard(vk)

        if self._state is ArmedState.RECORDING and (
            self._shift_r_active or self._shift_hold_active
        ):
            shift_still_down = any(k in self._held_keys for k in _SHIFT_VKS)
            r_still_down = VK_R in self._held_keys
            should_stop = (self._shift_hold_active and not shift_still_down) or (
                self._shift_r_active and (vk == VK_R or not shift_still_down or not r_still_down)
            )
            if should_stop:
                self._state = ArmedState.ARMED
                self._shift_r_active = False
                self._shift_hold_active = False
                return ArmedEvent.STOP, was_swallowed
        return None, was_swallowed


class _KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class ArmedWin32HotkeyListener:
    """Win32 WH_KEYBOARD_LL listener: Arm -> Shift or Shift+R (hold) -> release to stop."""

    def __init__(
        self,
        *,
        arm_spec: HotkeySpec,
        on_event: Callable[[ArmedEvent], None],
    ) -> None:
        self._machine = ArmedHotkeyStateMachine(arm_spec)
        self._on_event = on_event
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._ready = threading.Event()
        self._error: Exception | None = None
        self._hook_proc_ref: object | None = None

    def force_idle(self) -> None:
        self._machine.force_idle()

    def start(self) -> None:
        if sys.platform != "win32":
            raise HotkeyHookError("Win32 keyboard hooks are only supported on Windows.")
        if self._thread is not None and self._thread.is_alive():
            return
        self._ready.clear()
        self._error = None
        self._thread = threading.Thread(
            target=self._run_loop, name="scribe-armed-hook", daemon=True
        )
        self._thread.start()
        if not self._ready.wait(timeout=3.0):
            raise HotkeyHookError("Timed out initializing Win32 keyboard hook.")
        if self._error is not None:
            raise HotkeyHookError(str(self._error))

    def stop(self) -> None:
        windll = getattr(ctypes, "windll", None)
        if self._thread_id is not None and windll is not None:
            with contextlib.suppress(OSError):
                windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
            self._thread_id = None

    def _current_modifiers(self, user32: Any) -> frozenset[str]:
        mods: set[str] = set()
        if user32.GetAsyncKeyState(VK_CONTROL) & 0x8000:
            mods.add("ctrl")
        if user32.GetAsyncKeyState(VK_SHIFT) & 0x8000:
            mods.add("shift")
        if user32.GetAsyncKeyState(VK_MENU) & 0x8000:
            mods.add("alt")
        if (user32.GetAsyncKeyState(VK_LWIN) & 0x8000) or (
            user32.GetAsyncKeyState(VK_RWIN) & 0x8000
        ):
            mods.add("win")
        return frozenset(mods)

    def _run_loop(self) -> None:
        windll: Any = getattr(ctypes, "windll", None)
        if windll is None:
            self._error = OSError("Win32 windll unavailable.")
            self._ready.set()
            return
        user32: Any = windll.user32
        kernel32: Any = windll.kernel32
        self._thread_id = int(kernel32.GetCurrentThreadId())

        hook_type = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t,
            ctypes.c_int,
            wintypes.WPARAM,
            ctypes.c_ssize_t,
        )
        user32.SetWindowsHookExW.argtypes = [
            ctypes.c_int,
            hook_type,
            wintypes.HINSTANCE,
            wintypes.DWORD,
        ]
        user32.SetWindowsHookExW.restype = wintypes.HHOOK
        user32.CallNextHookEx.argtypes = [
            wintypes.HHOOK,
            ctypes.c_int,
            wintypes.WPARAM,
            ctypes.c_ssize_t,
        ]
        user32.CallNextHookEx.restype = ctypes.c_ssize_t
        user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]

        def _proc(n_code: int, w_param: int, l_param: int) -> int:
            if n_code >= 0:
                kb = ctypes.cast(l_param, ctypes.POINTER(_KBDLLHOOKSTRUCT)).contents
                if not (kb.flags & LLKHF_INJECTED):
                    vk = int(kb.vkCode)
                    if w_param in (WM_KEYDOWN, WM_SYSKEYDOWN) and (
                        vk not in _MODIFIER_VKS
                        or (self._machine.state is ArmedState.ARMED and vk in _SHIFT_VKS)
                    ):
                        mods = self._current_modifiers(user32)
                        event, swallow = self._machine.on_key_down(vk, mods)
                        if event is not None:
                            self._on_event(event)
                        if swallow:
                            return 1
                    elif w_param in (WM_KEYUP, WM_SYSKEYUP):
                        event, swallow = self._machine.on_key_up(vk)
                        if event is not None:
                            self._on_event(event)
                        if swallow:
                            return 1
            return int(user32.CallNextHookEx(None, n_code, w_param, l_param))

        cb = hook_type(_proc)
        self._hook_proc_ref = cb
        hook_handle = user32.SetWindowsHookExW(WH_KEYBOARD_LL, cb, None, 0)
        if not hook_handle:
            self._error = OSError("SetWindowsHookExW failed.")
            self._ready.set()
            return

        self._ready.set()
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            user32.UnhookWindowsHookEx(hook_handle)
            self._hook_proc_ref = None
