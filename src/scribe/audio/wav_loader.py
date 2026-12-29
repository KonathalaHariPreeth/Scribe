"""Offline PCM WAV decoder and 16 kHz mono float32 normalizer (no ffmpeg required)."""

from __future__ import annotations

import array
import struct
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class AudioLoadError(ValueError):
    """Raised when an audio file cannot be decoded into normalized PCM."""


@dataclass(frozen=True)
class LoadedAudio:
    """Normalized mono float32 audio buffer in [-1.0, 1.0]."""

    samples: Any
    sample_rate: int
    duration_s: float
    source_sample_rate: int
    source_channels: int


def load_wav_mono_16k(path: Path, *, target_sample_rate: int = 16_000) -> LoadedAudio:
    """Load an uncompressed PCM WAV file and normalize to mono float32 at target_sample_rate."""
    if not path.is_file():
        raise FileNotFoundError(f"Audio file not found: {path}")

    try:
        with wave.open(str(path), "rb") as wav:
            comp_type = wav.getcomptype()
            if comp_type != "NONE":
                raise AudioLoadError(
                    f"Compressed WAV format '{comp_type}' is not supported. "
                    "Provide an uncompressed PCM .wav file."
                )
            channels = wav.getnchannels()
            sample_width = wav.getsampwidth()
            source_rate = wav.getframerate()
            frame_count = wav.getnframes()
            raw_frames = wav.readframes(frame_count)
    except wave.Error as exc:
        raise AudioLoadError(
            f"Could not read '{path.name}' as a PCM WAV file: {exc}. "
            "Milestone 1 supports uncompressed PCM .wav files natively."
        ) from exc

    if channels < 1 or source_rate < 1:
        raise AudioLoadError(f"Invalid WAV header in '{path.name}'.")
    if sample_width not in (1, 2, 3, 4):
        raise AudioLoadError(
            f"Unsupported WAV sample width: {sample_width * 8}-bit "
            "(supported: 8, 16, 24, 32-bit PCM)."
        )

    duration_s = frame_count / float(source_rate) if frame_count > 0 else 0.0

    try:
        import numpy as np
    except ImportError:
        samples = _decode_and_resample_pure_python(
            raw_frames=raw_frames,
            channels=channels,
            sample_width=sample_width,
            source_rate=source_rate,
            target_rate=target_sample_rate,
        )
        return LoadedAudio(
            samples=samples,
            sample_rate=target_sample_rate,
            duration_s=duration_s,
            source_sample_rate=source_rate,
            source_channels=channels,
        )

    mono = _decode_pcm_numpy(raw_frames, channels, sample_width, np)
    if source_rate != target_sample_rate and len(mono) > 0:
        out_len = max(1, int(round(len(mono) * target_sample_rate / source_rate)))
        x_old = np.linspace(0.0, 1.0, num=len(mono), endpoint=False, dtype=np.float64)
        x_new = np.linspace(0.0, 1.0, num=out_len, endpoint=False, dtype=np.float64)
        mono = np.interp(x_new, x_old, mono).astype(np.float32)

    return LoadedAudio(
        samples=mono,
        sample_rate=target_sample_rate,
        duration_s=duration_s,
        source_sample_rate=source_rate,
        source_channels=channels,
    )


def _decode_pcm_numpy(raw_frames: bytes, channels: int, sample_width: int, np: Any) -> Any:
    if not raw_frames:
        return np.zeros(0, dtype=np.float32)

    if sample_width == 1:
        data = (np.frombuffer(raw_frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif sample_width == 2:
        data = np.frombuffer(raw_frames, dtype="<i2").astype(np.float32) / 32768.0
    elif sample_width == 3:
        raw_u8 = np.frombuffer(raw_frames, dtype=np.uint8).reshape(-1, 3)
        ints = (
            raw_u8[:, 0].astype(np.int32)
            | (raw_u8[:, 1].astype(np.int32) << 8)
            | (raw_u8[:, 2].astype(np.int32) << 16)
        )
        signed = np.where(ints >= 0x800000, ints - 0x1000000, ints)
        data = signed.astype(np.float32) / 8388608.0
    else:
        data = np.frombuffer(raw_frames, dtype="<i4").astype(np.float32) / 2147483648.0

    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1, dtype=np.float32)

    return np.clip(data, -1.0, 1.0).astype(np.float32)


def _decode_and_resample_pure_python(
    *,
    raw_frames: bytes,
    channels: int,
    sample_width: int,
    source_rate: int,
    target_rate: int,
) -> array.array[float]:
    if not raw_frames:
        return array.array("f")

    raw_samples: list[float]
    if sample_width == 1:
        raw_samples = [(b - 128) / 128.0 for b in raw_frames]
    elif sample_width == 2:
        count = len(raw_frames) // 2
        raw_samples = [v / 32768.0 for v in struct.unpack(f"<{count}h", raw_frames)]
    elif sample_width == 3:
        raw_samples = []
        for idx in range(0, len(raw_frames), 3):
            val = raw_frames[idx] | (raw_frames[idx + 1] << 8) | (raw_frames[idx + 2] << 16)
            if val >= 0x800000:
                val -= 0x1000000
            raw_samples.append(val / 8388608.0)
    else:
        count = len(raw_frames) // 4
        raw_samples = [v / 2147483648.0 for v in struct.unpack(f"<{count}i", raw_frames)]

    if channels > 1:
        mono = [
            sum(raw_samples[i : i + channels]) / channels
            for i in range(0, len(raw_samples), channels)
        ]
    else:
        mono = raw_samples

    if source_rate == target_rate or len(mono) <= 1:
        return array.array("f", (max(-1.0, min(1.0, s)) for s in mono))

    out_len = max(1, int(round(len(mono) * target_rate / source_rate)))
    ratio = (len(mono) - 1) / max(1, out_len - 1)
    resampled: list[float] = []
    for i in range(out_len):
        pos = i * ratio
        lo = int(pos)
        hi = min(lo + 1, len(mono) - 1)
        frac = pos - lo
        interp_val = mono[lo] * (1.0 - frac) + mono[hi] * frac
        resampled.append(max(-1.0, min(1.0, interp_val)))
    return array.array("f", resampled)
