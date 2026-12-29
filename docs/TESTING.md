# Testing Guide

- Unit tests (no ML dependencies): `pytest tests/unit -v`
- Opt-in real-model integration test:
  `$env:SCRIBE_TEST_AUDIO_WAV = "C:\path\to\speech.wav"; pytest tests/integration -m real_model -s`
