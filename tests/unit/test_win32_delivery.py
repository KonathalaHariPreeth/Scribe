"""Unit tests for clipboard-safe cursor delivery policies."""

from __future__ import annotations

from scribe.config import DeliveryConfig
from scribe.delivery.base import DeliveryStatus
from scribe.platform.hotkey_parser import HotkeySpec
from scribe.platform.win32_delivery import (
    CF_UNICODETEXT,
    ClipboardSnapshot,
    WindowsCursorDeliverySink,
)
from scribe.platform.win32_focus import FocusTarget


class FakeClipboardBackend:
    def __init__(
        self,
        *,
        target: FocusTarget | None,
        formats: set[int] | None = None,
        initial_text: str | None = "prior clipboard",
        mutate_during_paste: bool = False,
    ) -> None:
        self.target = target
        self.formats: set[int] = set(formats) if formats is not None else {CF_UNICODETEXT}
        self.text: str | None = initial_text
        self.seq = 10
        self.mutate_during_paste = mutate_during_paste
        self.sent_shortcuts: list[HotkeySpec] = []
        self.pasted_texts: list[str] = []
        self.restored = False

    def get_foreground_target(self) -> FocusTarget | None:
        return self.target

    def list_clipboard_formats(self) -> set[int]:
        return set(self.formats)

    def read_clipboard_text(self) -> ClipboardSnapshot:
        return ClipboardSnapshot(
            had_text=self.text is not None,
            text=self.text,
            sequence_number=self.seq,
        )

    def write_clipboard_text(self, text: str) -> int:
        self.text = text
        self.seq += 1
        self.pasted_texts.append(text)
        return self.seq

    def restore_clipboard(self, snapshot: ClipboardSnapshot, expected_sequence: int) -> bool:
        if self.seq != expected_sequence:
            return False
        self.text = snapshot.text if snapshot.had_text else None
        self.seq += 1
        self.restored = True
        return True

    def wait_for_modifiers_released(self, timeout_s: float = 0.25) -> None:
        del timeout_s

    def send_shortcut(self, hotkey: HotkeySpec) -> None:
        self.sent_shortcuts.append(hotkey)
        if self.mutate_during_paste:
            self.seq += 1
            self.text = "external change"


def _default_delivery_config() -> DeliveryConfig:
    return DeliveryConfig(
        focus_change_policy="abort",
        clipboard_policy="text_only_strict",
        terminal_multiline_policy="reject",
        host_profiles={
            "notepad.exe": "Ctrl+V",
            "WindowsTerminal.exe": "Ctrl+Shift+V",
            "Code.exe": "Ctrl+V",
        },
    )


def test_paste_restores_clipboard_and_uses_host_profile() -> None:
    target = FocusTarget(hwnd=101, pid=42, process_name="WindowsTerminal.exe")
    backend = FakeClipboardBackend(target=target, initial_text="keep me")
    sink = WindowsCursorDeliverySink(
        config=_default_delivery_config(), backend=backend, paste_settle_s=0.0
    )
    sink.set_expected_target(target)

    outcome = sink.deliver("s-1", "git status")
    assert outcome.status is DeliveryStatus.PASTE_SENT
    assert backend.pasted_texts == ["git status"]
    assert backend.sent_shortcuts[0].raw == "Ctrl+Shift+V"
    assert backend.restored is True
    assert backend.text == "keep me"


def test_focus_change_aborts_without_touching_clipboard() -> None:
    start_target = FocusTarget(hwnd=101, pid=42, process_name="notepad.exe")
    new_target = FocusTarget(hwnd=202, pid=99, process_name="Code.exe")
    backend = FakeClipboardBackend(target=new_target, initial_text="untouched")
    sink = WindowsCursorDeliverySink(
        config=_default_delivery_config(), backend=backend, paste_settle_s=0.0
    )
    sink.set_expected_target(start_target)

    outcome = sink.deliver("s-2", "hello")
    assert outcome.status is DeliveryStatus.TARGET_CHANGED
    assert backend.pasted_texts == []
    assert backend.sent_shortcuts == []
    assert backend.text == "untouched"


def test_text_only_strict_blocks_non_text_clipboard() -> None:
    target = FocusTarget(hwnd=101, pid=42, process_name="notepad.exe")
    backend = FakeClipboardBackend(target=target, formats={CF_UNICODETEXT, 15})  # 15 = CF_HDROP
    sink = WindowsCursorDeliverySink(
        config=_default_delivery_config(), backend=backend, paste_settle_s=0.0
    )
    sink.set_expected_target(target)

    outcome = sink.deliver("s-3", "hello")
    assert outcome.status is DeliveryStatus.UNSUPPORTED_CLIPBOARD
    assert backend.pasted_texts == []


def test_terminal_multiline_policy_rejects_newlines_in_terminal() -> None:
    target = FocusTarget(hwnd=101, pid=42, process_name="WindowsTerminal.exe")
    backend = FakeClipboardBackend(target=target)
    sink = WindowsCursorDeliverySink(
        config=_default_delivery_config(), backend=backend, paste_settle_s=0.0
    )
    sink.set_expected_target(target)

    outcome = sink.deliver("s-4", "echo hi\nrm -rf /")
    assert outcome.status is DeliveryStatus.FAILED
    assert backend.pasted_texts == []


def test_external_clipboard_mutation_skips_restore() -> None:
    target = FocusTarget(hwnd=101, pid=42, process_name="notepad.exe")
    backend = FakeClipboardBackend(target=target, initial_text="old", mutate_during_paste=True)
    sink = WindowsCursorDeliverySink(
        config=_default_delivery_config(), backend=backend, paste_settle_s=0.0
    )
    sink.set_expected_target(target)

    outcome = sink.deliver("s-5", "hello")
    assert outcome.status is DeliveryStatus.PASTE_SENT
    assert backend.restored is False
    assert backend.text == "external change"
