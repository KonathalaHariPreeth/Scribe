"""Live microphone capture for Scribe (on-trigger, in-memory, 16 kHz mono)."""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from scribe.audio.wav_loader import LoadedAudio

TARGET_SAMPLE_RATE = 16000
TARGET_CHANNELS = 1


class AudioCaptureError(RuntimeError):
    """Raised when live microphone capture fails or is unavailable."""


@dataclass(frozen=True, slots=True)
class AudioDeviceInfo:
    index: int
    name: str
    hostapi: str
    max_input_channels: int
    default_samplerate: float
    is_default: bool


class AudioRecorder(Protocol):
    """Protocol implemented by live and mock microphone recorders."""

    @property
    def is_recording(self) -> bool: ...

    def start(self) -> None: ...

    def stop(self) -> LoadedAudio: ...

    def cancel(self) -> None: ...


def is_sounddevice_available() -> tuple[bool, str]:
    """Check whether sounddevice + numpy are importable without opening any device."""
    missing: list[str] = []
    try:
        import sounddevice  # noqa: F401
    except Exception:
        missing.append("sounddevice")
    try:
        import numpy  # noqa: F401
    except Exception:
        missing.append("numpy")

    if missing:
        pkg_list = ", ".join(missing)
        return (
            False,
            f"Missing optional live-audio package(s): {pkg_list}. "
            'Install with: python -m pip install ".[live]"',
        )
    return True, "sounddevice and numpy are available"


def list_input_devices() -> list[AudioDeviceInfo]:
    """Return available audio input devices reported by PortAudio."""
    available, detail = is_sounddevice_available()
    if not available:
        raise AudioCaptureError(detail)

    import sounddevice as sd

    hostapis = sd.query_hostapis()
    raw_devices = sd.query_devices()
    default_in = sd.default.device[0] if isinstance(sd.default.device, (list, tuple)) else None

    devices: list[AudioDeviceInfo] = []
    for idx, dev in enumerate(raw_devices):
        max_in = int(dev.get("max_input_channels", 0))
        if max_in <= 0:
            continue
        hostapi_idx = int(dev.get("hostapi", -1))
        hostapi_name = (
            str(hostapis[hostapi_idx]["name"]) if 0 <= hostapi_idx < len(hostapis) else "unknown"
        )
        devices.append(
            AudioDeviceInfo(
                index=idx,
                name=str(dev.get("name", f"Device {idx}")),
                hostapi=hostapi_name,
                max_input_channels=max_in,
                default_samplerate=float(dev.get("default_samplerate", TARGET_SAMPLE_RATE)),
                is_default=(idx == default_in),
            )
        )
    return devices


def resolve_input_device(
    device_spec: str,
    devices: Sequence[AudioDeviceInfo] | None = None,
) -> int | None:
    """Resolve a configured device spec ('default', index string, or substring) to an index."""
    cleaned = device_spec.strip()
    if not cleaned or cleaned.lower() == "default":
        return None

    available_devices = list(devices) if devices is not None else list_input_devices()

    if cleaned.isdigit():
        target_idx = int(cleaned)
        for dev in available_devices:
            if dev.index == target_idx:
                return dev.index
        raise AudioCaptureError(f"Audio input device index {target_idx} was not found.")

    needle = cleaned.lower()
    exact_matches = [dev for dev in available_devices if dev.name.lower() == needle]
    if exact_matches:
        return exact_matches[0].index

    partial_matches = [dev for dev in available_devices if needle in dev.name.lower()]
    if partial_matches:
        return partial_matches[0].index

    raise AudioCaptureError(
        f"No audio input device matching '{device_spec}'. "
        "Run 'scribe audio devices' to inspect available inputs."
    )


def build_loaded_audio_from_chunks(
    chunks: Sequence[Any],
    *,
    sample_rate: int = TARGET_SAMPLE_RATE,
    max_utterance_s: int = 60,
) -> LoadedAudio:
    """Concatenate in-memory PCM chunks into a bounded 16 kHz mono float32 LoadedAudio."""
    import numpy as np

    max_samples = max(1, int(max_utterance_s * sample_rate))
    if not chunks:
        empty = np.zeros(0, dtype=np.float32)
        return LoadedAudio(
            samples=empty,
            sample_rate=sample_rate,
            duration_s=0.0,
            source_sample_rate=sample_rate,
            source_channels=TARGET_CHANNELS,
        )

    flat_chunks = [np.asarray(chunk, dtype=np.float32).reshape(-1) for chunk in chunks]
    merged = np.concatenate(flat_chunks) if len(flat_chunks) > 1 else flat_chunks[0].copy()
    if merged.size > max_samples:
        merged = merged[:max_samples]
    merged = np.clip(merged, -1.0, 1.0).astype(np.float32, copy=False)
    duration_s = float(merged.size) / float(sample_rate)
    return LoadedAudio(
        samples=merged,
        sample_rate=sample_rate,
        duration_s=duration_s,
        source_sample_rate=sample_rate,
        source_channels=TARGET_CHANNELS,
    )


class LiveMicRecorder:
    """On-trigger, memory-only microphone recorder backed by sounddevice."""

    def __init__(
        self,
        *,
        device: str = "default",
        sample_rate: int = TARGET_SAMPLE_RATE,
        max_utterance_s: int = 60,
        on_max_duration: Callable[[], None] | None = None,
    ) -> None:
        self._device_spec = device
        self._sample_rate = sample_rate
        self._max_utterance_s = max_utterance_s
        self._max_samples = max(1, int(max_utterance_s * sample_rate))
        self._on_max_duration = on_max_duration

        self._lock = threading.Lock()
        self._stream: Any = None
        self._chunks: list[Any] = []
        self._captured_samples = 0
        self._recording = False
        self._max_notified = False

    @property
    def is_recording(self) -> bool:
        with self._lock:
            return self._recording

    def start(self) -> None:
        available, detail = is_sounddevice_available()
        if not available:
            raise AudioCaptureError(detail)

        import sounddevice as sd

        with self._lock:
            if self._recording:
                raise AudioCaptureError("Microphone capture is already active.")
            self._chunks = []
            self._captured_samples = 0
            self._max_notified = False

        device_index = resolve_input_device(self._device_spec)

        def _callback(indata: Any, frames: int, _time_info: Any, _status: Any) -> None:
            del frames
            trigger_limit = False
            with self._lock:
                if not self._recording:
                    return
                remaining = self._max_samples - self._captured_samples
                if remaining <= 0:
                    return
                chunk = indata[:, 0].copy() if getattr(indata, "ndim", 1) > 1 else indata.copy()
                if chunk.size > remaining:
                    chunk = chunk[:remaining]
                self._chunks.append(chunk)
                self._captured_samples += int(chunk.size)
                if self._captured_samples >= self._max_samples and not self._max_notified:
                    self._max_notified = True
                    trigger_limit = True
            if trigger_limit and self._on_max_duration is not None:
                self._on_max_duration()

        try:
            stream = sd.InputStream(
                samplerate=self._sample_rate,
                channels=TARGET_CHANNELS,
                dtype="float32",
                device=device_index,
                callback=_callback,
            )
            stream.start()
        except Exception as exc:
            raise AudioCaptureError(f"Failed to open microphone stream: {exc}") from exc

        with self._lock:
            self._stream = stream
            self._recording = True

    def stop(self) -> LoadedAudio:
        stream: Any
        chunks: list[Any]
        with self._lock:
            self._recording = False
            stream = self._stream
            self._stream = None
            chunks = self._chunks
            self._chunks = []
            self._captured_samples = 0

        self._close_stream(stream)
        return build_loaded_audio_from_chunks(
            chunks,
            sample_rate=self._sample_rate,
            max_utterance_s=self._max_utterance_s,
        )

    def cancel(self) -> None:
        stream: Any
        with self._lock:
            self._recording = False
            stream = self._stream
            self._stream = None
            self._chunks = []
            self._captured_samples = 0
            self._max_notified = False
        self._close_stream(stream)

    @staticmethod
    def _close_stream(stream: Any) -> None:
        if stream is None:
            return
        try:
            stream.stop()
        finally:
            stream.close()
