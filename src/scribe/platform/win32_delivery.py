"""Clipboard-safe cursor delivery for Windows (ctypes + testable backend protocol)."""

from __future__ import annotations

import ctypes
import sys
import time
from dataclasses import dataclass
from typing import Any, Protocol

from scribe.config import DeliveryConfig
from scribe.delivery.base import DeliveryOutcome, DeliveryStatus
from scribe.platform.hotkey_parser import MODIFIER_VK_CODES, HotkeySpec, parse_hotkey
from scribe.platform.win32_focus import FocusTarget, get_foreground_target

CF_TEXT = 1
CF_OEMTEXT = 7
CF_UNICODETEXT = 13
CF_LOCALE = 16
TEXT_ONLY_CLIPBOARD_FORMATS: frozenset[int] = frozenset(
    {CF_TEXT, CF_OEMTEXT, CF_UNICODETEXT, CF_LOCALE}
)

GMEM_MOVEABLE = 0x0002
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002

MODIFIER_SCAN_VKS: tuple[int, ...] = (
    0x11,  # VK_CONTROL
    0xA2,  # VK_LCONTROL
    0xA3,  # VK_RCONTROL
    0x10,  # VK_SHIFT
    0xA0,  # VK_LSHIFT
    0xA1,  # VK_RSHIFT
    0x12,  # VK_MENU
    0xA4,  # VK_LMENU
    0xA5,  # VK_RMENU
    0x5B,  # VK_LWIN
    0x5C,  # VK_RWIN
)

TERMINAL_EXECUTABLES: frozenset[str] = frozenset(
    {
        "windowsterminal.exe",
        "wt.exe",
        "cmd.exe",
        "powershell.exe",
        "pwsh.exe",
        "conhost.exe",
        "mintty.exe",
        "alacritty.exe",
        "wezterm-gui.exe",
    }
)


@dataclass(frozen=True, slots=True)
class ClipboardSnapshot:
    had_text: bool
    text: str | None
    sequence_number: int


class ClipboardPasteBackend(Protocol):
    """OS abstraction enabling cross-platform unit tests for delivery safety rules."""

    def get_foreground_target(self) -> FocusTarget | None: ...

    def list_clipboard_formats(self) -> set[int]: ...

    def read_clipboard_text(self) -> ClipboardSnapshot: ...

    def write_clipboard_text(self, text: str) -> int: ...

    def restore_clipboard(self, snapshot: ClipboardSnapshot, expected_sequence: int) -> bool: ...

    def wait_for_modifiers_released(self, timeout_s: float = 0.25) -> None: ...

    def send_shortcut(self, hotkey: HotkeySpec) -> None: ...


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_uint32),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_uint16),
        ("wScan", ctypes.c_uint16),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", ctypes.c_uint32),
        ("wParamL", ctypes.c_uint16),
        ("wParamH", ctypes.c_uint16),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", _MOUSEINPUT),
        ("ki", _KEYBDINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_uint32),
        ("union", _INPUT_UNION),
    ]


class Win32ClipboardPasteBackend:
    """Native Win32 clipboard and SendInput backend."""

    def __init__(self, *, open_retries: int = 12, retry_delay_s: float = 0.015) -> None:
        self._open_retries = open_retries
        self._retry_delay_s = retry_delay_s

    @staticmethod
    def _apis() -> tuple[Any, Any]:
        if sys.platform != "win32":
            raise RuntimeError("Win32ClipboardPasteBackend is only supported on Windows.")
        windll: Any = getattr(ctypes, "windll", None)
        if windll is None:
            raise RuntimeError("ctypes.windll is unavailable.")

        user32 = windll.user32
        kernel32 = windll.kernel32

        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.OpenClipboard.restype = ctypes.c_int
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = ctypes.c_int
        user32.EmptyClipboard.argtypes = []
        user32.EmptyClipboard.restype = ctypes.c_int
        user32.EnumClipboardFormats.argtypes = [ctypes.c_uint32]
        user32.EnumClipboardFormats.restype = ctypes.c_uint32
        user32.GetClipboardData.argtypes = [ctypes.c_uint32]
        user32.GetClipboardData.restype = ctypes.c_void_p
        user32.SetClipboardData.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
        user32.SetClipboardData.restype = ctypes.c_void_p
        user32.GetClipboardSequenceNumber.argtypes = []
        user32.GetClipboardSequenceNumber.restype = ctypes.c_uint32
        user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        user32.GetAsyncKeyState.restype = ctypes.c_int16
        user32.SendInput.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int]
        user32.SendInput.restype = ctypes.c_uint32

        kernel32.GlobalAlloc.argtypes = [ctypes.c_uint32, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.restype = ctypes.c_int
        kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
        kernel32.GlobalFree.restype = ctypes.c_void_p
        return user32, kernel32

    def _open_clipboard(self, user32: Any) -> None:
        for _ in range(self._open_retries):
            if user32.OpenClipboard(None):
                return
            time.sleep(self._retry_delay_s)
        raise RuntimeError("Could not open Windows clipboard (locked by another process).")

    def get_foreground_target(self) -> FocusTarget | None:
        return get_foreground_target()

    def list_clipboard_formats(self) -> set[int]:
        user32, _ = self._apis()
        self._open_clipboard(user32)
        formats: set[int] = set()
        try:
            fmt = int(user32.EnumClipboardFormats(0))
            while fmt != 0:
                formats.add(fmt)
                fmt = int(user32.EnumClipboardFormats(fmt))
        finally:
            user32.CloseClipboard()
        return formats

    def read_clipboard_text(self) -> ClipboardSnapshot:
        user32, kernel32 = self._apis()
        self._open_clipboard(user32)
        try:
            seq = int(user32.GetClipboardSequenceNumber())
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return ClipboardSnapshot(had_text=False, text=None, sequence_number=seq)
            locked = kernel32.GlobalLock(ctypes.c_void_p(handle))
            if not locked:
                return ClipboardSnapshot(had_text=False, text=None, sequence_number=seq)
            try:
                text = ctypes.wstring_at(locked)
            finally:
                kernel32.GlobalUnlock(ctypes.c_void_p(handle))
            return ClipboardSnapshot(had_text=True, text=text, sequence_number=seq)
        finally:
            user32.CloseClipboard()

    def _set_unicode_text_locked(self, user32: Any, kernel32: Any, text: str) -> None:
        encoded = (text + "\x00").encode("utf-16-le")
        hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
        if not hmem:
            raise RuntimeError("GlobalAlloc failed while writing clipboard.")
        locked = kernel32.GlobalLock(ctypes.c_void_p(hmem))
        if not locked:
            kernel32.GlobalFree(ctypes.c_void_p(hmem))
            raise RuntimeError("GlobalLock failed while writing clipboard.")
        try:
            ctypes.memmove(locked, encoded, len(encoded))
        finally:
            kernel32.GlobalUnlock(ctypes.c_void_p(hmem))

        if not user32.SetClipboardData(CF_UNICODETEXT, ctypes.c_void_p(hmem)):
            kernel32.GlobalFree(ctypes.c_void_p(hmem))
            raise RuntimeError("SetClipboardData failed while writing transcript.")

    def write_clipboard_text(self, text: str) -> int:
        user32, kernel32 = self._apis()
        self._open_clipboard(user32)
        try:
            if not user32.EmptyClipboard():
                raise RuntimeError("EmptyClipboard failed.")
            self._set_unicode_text_locked(user32, kernel32, text)
            return int(user32.GetClipboardSequenceNumber())
        finally:
            user32.CloseClipboard()

    def restore_clipboard(self, snapshot: ClipboardSnapshot, expected_sequence: int) -> bool:
        user32, kernel32 = self._apis()
        if int(user32.GetClipboardSequenceNumber()) != expected_sequence:
            return False
        self._open_clipboard(user32)
        try:
            if int(user32.GetClipboardSequenceNumber()) != expected_sequence:
                return False
            if not user32.EmptyClipboard():
                return False
            if snapshot.had_text and snapshot.text is not None:
                self._set_unicode_text_locked(user32, kernel32, snapshot.text)
            return True
        finally:
            user32.CloseClipboard()

    def wait_for_modifiers_released(self, timeout_s: float = 0.25) -> None:
        user32, _ = self._apis()
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if not any(int(user32.GetAsyncKeyState(vk)) & 0x8000 for vk in MODIFIER_SCAN_VKS):
                return
            time.sleep(0.015)

    def send_shortcut(self, hotkey: HotkeySpec) -> None:
        user32, _ = self._apis()
        ordered_mods = [
            MODIFIER_VK_CODES[m] for m in ("ctrl", "shift", "alt", "win") if m in hotkey.modifiers
        ]
        events: list[tuple[int, int]] = [(vk, 0) for vk in ordered_mods]
        events.append((hotkey.vk_code, 0))
        events.append((hotkey.vk_code, KEYEVENTF_KEYUP))
        events.extend((vk, KEYEVENTF_KEYUP) for vk in reversed(ordered_mods))

        array_type = _INPUT * len(events)
        inputs = array_type()
        for idx, (vk, flags) in enumerate(events):
            inputs[idx].type = INPUT_KEYBOARD
            inputs[idx].union.ki.wVk = vk
            inputs[idx].union.ki.wScan = 0
            inputs[idx].union.ki.dwFlags = flags
            inputs[idx].union.ki.time = 0
            inputs[idx].union.ki.dwExtraInfo = 0

        sent = int(user32.SendInput(len(events), ctypes.byref(inputs), ctypes.sizeof(_INPUT)))
        if sent != len(events):
            raise RuntimeError(
                f"SendInput delivered {sent}/{len(events)} key events "
                "(target window may be running elevated)."
            )


class WindowsCursorDeliverySink:
    """Clipboard-safe cursor paste delivery sink adhering to DeliveryConfig policies."""

    def __init__(
        self,
        *,
        config: DeliveryConfig,
        backend: ClipboardPasteBackend | None = None,
        paste_settle_s: float = 0.08,
    ) -> None:
        self._config = config
        self._backend: ClipboardPasteBackend = backend or Win32ClipboardPasteBackend()
        self._paste_settle_s = paste_settle_s
        self._expected_target: FocusTarget | None = None
        self._host_map: dict[str, str] = {
            host.lower(): shortcut for host, shortcut in config.host_profiles.items()
        }

    @property
    def destination(self) -> str:
        return "cursor"

    def set_expected_target(self, target: FocusTarget | None) -> None:
        """Record the foreground window active when dictation began."""
        self._expected_target = target

    def resolve_paste_shortcut(self, process_name: str) -> HotkeySpec:
        shortcut = self._host_map.get(process_name.lower(), "Ctrl+V")
        return parse_hotkey(shortcut)

    def deliver(self, session_id: str, text: str) -> DeliveryOutcome:
        del session_id
        if not text:
            return DeliveryOutcome(
                destination=self.destination,
                status=DeliveryStatus.SKIPPED_NO_SPEECH,
                detail="No text to deliver.",
            )

        current_target = self._backend.get_foreground_target()
        if (
            self._config.focus_change_policy == "abort"
            and self._expected_target is not None
            and (current_target is None or current_target.hwnd != self._expected_target.hwnd)
        ):
            expected_name = (
                self._expected_target.process_name or f"hwnd={self._expected_target.hwnd}"
            )
            actual_name = (
                current_target.process_name
                if current_target is not None
                else "no foreground window"
            )
            return DeliveryOutcome(
                destination=self.destination,
                status=DeliveryStatus.TARGET_CHANGED,
                detail=(
                    f"Aborted paste: foreground window changed from '{expected_name}' "
                    f"to '{actual_name}'."
                ),
            )

        process_name = current_target.process_name if current_target is not None else ""
        payload = text
        if process_name.lower() in TERMINAL_EXECUTABLES and ("\n" in payload or "\r" in payload):
            if self._config.terminal_multiline_policy == "reject":
                return DeliveryOutcome(
                    destination=self.destination,
                    status=DeliveryStatus.FAILED,
                    detail=(
                        f"Blocked multiline paste into terminal '{process_name}' "
                        "(terminal_multiline_policy='reject')."
                    ),
                )
            payload = " ".join(payload.splitlines()).strip()

        try:
            formats = self._backend.list_clipboard_formats()
            if (
                self._config.clipboard_policy == "text_only_strict"
                and formats
                and not formats.issubset(TEXT_ONLY_CLIPBOARD_FORMATS)
            ):
                return DeliveryOutcome(
                    destination=self.destination,
                    status=DeliveryStatus.UNSUPPORTED_CLIPBOARD,
                    detail=(
                        "Refused to overwrite non-text clipboard content "
                        "(clipboard_policy='text_only_strict')."
                    ),
                )

            snapshot = self._backend.read_clipboard_text()
            shortcut = self.resolve_paste_shortcut(process_name)
            self._backend.wait_for_modifiers_released()

            post_write_seq = self._backend.write_clipboard_text(payload)
            try:
                self._backend.send_shortcut(shortcut)
                if self._paste_settle_s > 0:
                    time.sleep(self._paste_settle_s)
            finally:
                restored = self._backend.restore_clipboard(snapshot, post_write_seq)
        except Exception as exc:
            return DeliveryOutcome(
                destination=self.destination,
                status=DeliveryStatus.FAILED,
                detail=f"Cursor paste failed: {exc}",
            )

        restore_note = "clipboard restored" if restored else "clipboard modified externally"
        target_label = process_name or "active window"
        return DeliveryOutcome(
            destination=self.destination,
            status=DeliveryStatus.PASTE_SENT,
            detail=f"Pasted via {shortcut.raw} into {target_label} ({restore_note}).",
        )
