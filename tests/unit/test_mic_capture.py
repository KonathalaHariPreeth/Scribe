"""Unit tests for audio device resolution and in-memory PCM framing."""

from __future__ import annotations

import pytest

from scribe.audio.mic_capture import (
    AudioCaptureError,
    AudioDeviceInfo,
    build_loaded_audio_from_chunks,
    resolve_input_device,
)


def _sample_devices() -> list[AudioDeviceInfo]:
    return [
        AudioDeviceInfo(0, "Microsoft Sound Mapper - Input", "MME", 2, 44100.0, False),
        AudioDeviceInfo(1, "Microphone Array (Intel Smart Sound)", "MME", 4, 48000.0, True),
        AudioDeviceInfo(9, "USB Condenser Mic", "Windows WASAPI", 1, 48000.0, False),
    ]


def test_resolve_input_device_default_and_index_and_substring() -> None:
    devices = _sample_devices()
    assert resolve_input_device("default", devices) is None
    assert resolve_input_device("9", devices) == 9
    assert resolve_input_device("usb condenser", devices) == 9
    assert resolve_input_device("Microphone Array (Intel Smart Sound)", devices) == 1


def test_resolve_input_device_unknown_raises() -> None:
    with pytest.raises(AudioCaptureError):
        resolve_input_device("nonexistent-mic", _sample_devices())
    with pytest.raises(AudioCaptureError):
        resolve_input_device("99", _sample_devices())


def test_build_loaded_audio_from_chunks_concatenates_clamps_and_truncates() -> None:
    np = pytest.importorskip("numpy")
    chunk_a = np.full(8000, 0.5, dtype=np.float32)
    chunk_b = np.full(16000, 1.8, dtype=np.float32)

    loaded = build_loaded_audio_from_chunks(
        [chunk_a, chunk_b], sample_rate=16000, max_utterance_s=1
    )
    assert loaded.sample_rate == 16000
    assert loaded.samples.size == 16000
    assert loaded.duration_s == pytest.approx(1.0)
    assert float(loaded.samples.max()) <= 1.0


def test_build_loaded_audio_from_empty_chunks() -> None:
    pytest.importorskip("numpy")
    loaded = build_loaded_audio_from_chunks([], sample_rate=16000, max_utterance_s=10)
    assert loaded.duration_s == 0.0
    assert loaded.samples.size == 0
