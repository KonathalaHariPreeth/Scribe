from __future__ import annotations

import struct
import wave
from pathlib import Path

import pytest

from scribe.audio.wav_loader import AudioLoadError, load_wav_mono_16k


def _write_pcm16_wav(path: Path, *, sample_rate: int, channels: int, frames: list[int]) -> None:
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(struct.pack(f"<{len(frames)}h", *frames))


def test_load_mono_16k_wav(tmp_path: Path) -> None:
    wav_path = tmp_path / "mono16k.wav"
    _write_pcm16_wav(wav_path, sample_rate=16_000, channels=1, frames=[0, 16384, -16384] * 100)

    audio = load_wav_mono_16k(wav_path)
    assert audio.sample_rate == 16_000
    assert audio.source_channels == 1
    assert len(audio.samples) == 300
    assert abs(audio.duration_s - (300 / 16_000)) < 1e-6


def test_load_stereo_48k_resamples_to_16k_mono(tmp_path: Path) -> None:
    wav_path = tmp_path / "stereo48k.wav"
    stereo_frames = [8192, 8192] * 480
    _write_pcm16_wav(wav_path, sample_rate=48_000, channels=2, frames=stereo_frames)

    audio = load_wav_mono_16k(wav_path)
    assert audio.sample_rate == 16_000
    assert audio.source_sample_rate == 48_000
    assert audio.source_channels == 2
    assert len(audio.samples) == 160


def test_non_wav_raises_audio_load_error(tmp_path: Path) -> None:
    bad_file = tmp_path / "not_audio.mp3"
    bad_file.write_bytes(b"not a real wav header")

    with pytest.raises(AudioLoadError, match="PCM WAV"):
        load_wav_mono_16k(bad_file)
