"""Win32 foreground window and executable inspection."""

from __future__ import annotations

import ctypes
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


@dataclass(frozen=True, slots=True)
class FocusTarget:
    hwnd: int
    pid: int
    process_name: str


def get_foreground_target() -> FocusTarget | None:
    """Inspect the active foreground window handle, PID, and executable name on Windows."""
    if sys.platform != "win32":
        return None

    windll: Any = getattr(ctypes, "windll", None)
    if windll is None:
        return None

    user32 = windll.user32
    kernel32 = windll.kernel32

    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    user32.GetWindowThreadProcessId.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_uint32),
    ]
    user32.GetWindowThreadProcessId.restype = ctypes.c_uint32

    hwnd_raw = user32.GetForegroundWindow()
    if not hwnd_raw:
        return None
    hwnd = int(hwnd_raw)

    pid_val = ctypes.c_uint32(0)
    user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid_val))
    pid = int(pid_val.value)
    if pid <= 0:
        return FocusTarget(hwnd=hwnd, pid=0, process_name="")

    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.QueryFullProcessImageNameW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_wchar_p,
        ctypes.POINTER(ctypes.c_uint32),
    ]
    kernel32.QueryFullProcessImageNameW.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int

    proc_name = ""
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid)
    if handle:
        try:
            buf_size = ctypes.c_uint32(1024)
            buf = ctypes.create_unicode_buffer(1024)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_size)):
                proc_name = Path(buf.value).name
        finally:
            kernel32.CloseHandle(handle)

    return FocusTarget(hwnd=hwnd, pid=pid, process_name=proc_name)
