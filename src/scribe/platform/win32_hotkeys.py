"""Native Win32 low-level keyboard hook (WH_KEYBOARD_LL) for global hotkeys."""

from __future__ import annotations

import ctypes
import queue
import sys
import threading
from collections.abc import Callable
from typing import Any, Protocol

from scribe.platform.hotkey_parser import HotkeyAction, HotkeySpec, HotkeyStateMachine

WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_QUIT = 0x0012
LLKHF_INJECTED = 0x10


class HotkeyHookError(RuntimeError):
    """Raised when the native Windows keyboard hook cannot be installed."""


class HotkeyListener(Protocol):
    """Protocol implemented by Win32 and mock hotkey listeners."""

    def start(self) -> None: ...

    def stop(self) -> None: ...

    def force_idle(self) -> None: ...


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("message", ctypes.c_uint32),
        ("wParam", ctypes.c_size_t),
        ("lParam", ctypes.c_ssize_t),
        ("time", ctypes.c_uint32),
        ("pt", _POINT),
        ("lPrivate", ctypes.c_uint32),
    ]


class _KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", ctypes.c_uint32),
        ("scanCode", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class Win32HotkeyListener:
    """Global Windows keyboard hook running on a dedicated Win32 message-loop thread."""

    def __init__(
        self,
        *,
        toggle: HotkeySpec | None,
        hold: HotkeySpec | None,
        on_action: Callable[[HotkeyAction], None],
    ) -> None:
        self._state = HotkeyStateMachine(toggle=toggle, hold=hold)
        self._state_lock = threading.Lock()
        self._on_action = on_action
        self._action_queue: queue.Queue[HotkeyAction | None] = queue.Queue()

        self._hook_thread: threading.Thread | None = None
        self._dispatch_thread: threading.Thread | None = None
        self._hook_thread_id: int | None = None
        self._started = threading.Event()
        self._startup_error: Exception | None = None
        self._running = False

    def force_idle(self) -> None:
        with self._state_lock:
            self._state.force_idle()

    def start(self) -> None:
        if sys.platform != "win32":
            raise HotkeyHookError("Win32HotkeyListener is only supported on Windows.")
        if self._running:
            return

        self._started.clear()
        self._startup_error = None
        self._running = True

        self._dispatch_thread = threading.Thread(
            target=self._dispatch_loop,
            name="scribe-hotkey-dispatch",
            daemon=True,
        )
        self._dispatch_thread.start()

        self._hook_thread = threading.Thread(
            target=self._hook_loop,
            name="scribe-win32-kbhook",
            daemon=True,
        )
        self._hook_thread.start()

        if not self._started.wait(timeout=3.0):
            self.stop()
            raise HotkeyHookError("Timed out initializing Win32 keyboard hook thread.")
        if self._startup_error is not None:
            err = self._startup_error
            self.stop()
            raise HotkeyHookError(f"Failed to install Win32 keyboard hook: {err}") from err

    def stop(self) -> None:
        if not self._running:
            return
        self._running = False

        windll: Any = getattr(ctypes, "windll", None)
        if windll is not None and self._hook_thread_id is not None:
            user32 = windll.user32
            user32.PostThreadMessageW.argtypes = [
                ctypes.c_uint32,
                ctypes.c_uint32,
                ctypes.c_size_t,
                ctypes.c_ssize_t,
            ]
            user32.PostThreadMessageW.restype = ctypes.c_int
            user32.PostThreadMessageW(self._hook_thread_id, WM_QUIT, 0, 0)

        if self._hook_thread is not None and self._hook_thread.is_alive():
            self._hook_thread.join(timeout=2.0)

        self._action_queue.put(None)
        if self._dispatch_thread is not None and self._dispatch_thread.is_alive():
            self._dispatch_thread.join(timeout=2.0)

        self._hook_thread = None
        self._dispatch_thread = None
        self._hook_thread_id = None

    def _dispatch_loop(self) -> None:
        while True:
            action = self._action_queue.get()
            if action is None:
                return
            self._on_action(action)

    def _hook_loop(self) -> None:
        windll: Any = getattr(ctypes, "windll", None)
        winfunctype: Any = getattr(ctypes, "WINFUNCTYPE", None)
        if windll is None or winfunctype is None:
            self._startup_error = HotkeyHookError("Windows ctypes APIs are unavailable.")
            self._started.set()
            return

        user32 = windll.user32
        kernel32 = windll.kernel32

        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = ctypes.c_uint32
        user32.SetWindowsHookExW.argtypes = [
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        user32.SetWindowsHookExW.restype = ctypes.c_void_p
        user32.CallNextHookEx.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_size_t,
            ctypes.c_ssize_t,
        ]
        user32.CallNextHookEx.restype = ctypes.c_ssize_t
        user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
        user32.UnhookWindowsHookEx.restype = ctypes.c_int
        user32.GetMessageW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
        ]
        user32.GetMessageW.restype = ctypes.c_int
        user32.TranslateMessage.argtypes = [ctypes.c_void_p]
        user32.TranslateMessage.restype = ctypes.c_int
        user32.DispatchMessageW.argtypes = [ctypes.c_void_p]
        user32.DispatchMessageW.restype = ctypes.c_ssize_t

        self._hook_thread_id = int(kernel32.GetCurrentThreadId())
        hook_handle: int = 0

        hook_proc_type = winfunctype(
            ctypes.c_ssize_t,
            ctypes.c_int,
            ctypes.c_size_t,
            ctypes.c_ssize_t,
        )

        def _low_level_proc(n_code: int, w_param: int, l_param: int) -> int:
            if n_code >= 0 and w_param in (WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP):
                kb = ctypes.cast(l_param, ctypes.POINTER(_KBDLLHOOKSTRUCT)).contents
                if (int(kb.flags) & LLKHF_INJECTED) == 0:
                    is_down = w_param in (WM_KEYDOWN, WM_SYSKEYDOWN)
                    with self._state_lock:
                        action = self._state.on_key_event(int(kb.vkCode), is_down=is_down)
                    if action is not None:
                        self._action_queue.put(action)
            return int(
                user32.CallNextHookEx(ctypes.c_void_p(hook_handle), n_code, w_param, l_param)
            )

        callback_ref = hook_proc_type(_low_level_proc)
        hook_ptr = user32.SetWindowsHookExW(WH_KEYBOARD_LL, callback_ref, None, 0)
        if not hook_ptr:
            self._startup_error = HotkeyHookError("SetWindowsHookExW returned NULL.")
            self._started.set()
            return

        hook_handle = int(hook_ptr)
        self._started.set()

        msg = _MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            user32.UnhookWindowsHookEx(ctypes.c_void_p(hook_handle))
