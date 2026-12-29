"""Opt-in integration test exercising real CPU whisper.cpp inference on user-supplied WAV audio."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from scribe.audio.wav_loader import load_wav_mono_16k
from scribe.engines.whispercpp import WhisperCppEngine, is_whispercpp_available
from scribe.models import get_profile, resolve_installed_model


@pytest.mark.real_model
def test_real_offline_cpu_transcription() -> None:
    wav_env = os.environ.get("SCRIBE_TEST_AUDIO_WAV")
    if not wav_env:
        pytest.skip("Set SCRIBE_TEST_AUDIO_WAV to a local PCM .wav file to run this test.")

    available, detail = is_whispercpp_available()
    if not available:
        pytest.skip(detail)

    profile_id = os.environ.get("SCRIBE_TEST_MODEL_PROFILE", "whisper-tiny-en-q5_1")
    profile = get_profile(profile_id)
    model_path = resolve_installed_model(profile_id, verify_checksum=True)
    audio = load_wav_mono_16k(Path(wav_env))

    engine = WhisperCppEngine(profile=profile, model_path=model_path, cpu_threads=4)
    try:
        result = engine.transcribe(audio)
    finally:
        engine.close()

    load_str = f"{result.load_ms:.1f}" if result.load_ms is not None else "n/a"
    print(
        f"\n[real_model] profile={profile.id} duration={result.audio_duration_s:.2f}s "
        f"load_ms={load_str} transcribe_ms={result.transcribe_ms:.1f} "
        f"text={result.text!r}"
    )
    assert isinstance(result.text, str)
