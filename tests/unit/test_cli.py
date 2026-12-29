from __future__ import annotations

import json
import struct
import wave
from pathlib import Path

import pytest

from scribe.cli import main


def test_cli_config_validate_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SCRIBE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("SCRIBE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("SCRIBE_CACHE_DIR", str(tmp_path / "cache"))

    code = main(["config", "validate"])
    out = capsys.readouterr().out
    assert code == 0
    assert "Config valid" in out


def test_cli_models_list_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SCRIBE_DATA_DIR", str(tmp_path / "data"))

    code = main(["models", "list", "--json"])
    out = capsys.readouterr().out
    assert code == 0
    parsed = json.loads(out)
    assert parsed["total_installed_bytes"] == 0
    ids = {m["id"] for m in parsed["models"]}
    assert "whisper-tiny-en-q5_1" in ids


def test_cli_transcribe_missing_model_gives_actionable_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SCRIBE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("SCRIBE_DATA_DIR", str(tmp_path / "data"))

    wav_path = tmp_path / "sample.wav"
    with wave.open(str(wav_path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16_000)
        wav.writeframes(struct.pack("<160h", *([0] * 160)))

    code = main(["transcribe", str(wav_path)])
    err = capsys.readouterr().err
    assert code == 1
    assert "not installed" in err
    assert "scribe models import" in err
