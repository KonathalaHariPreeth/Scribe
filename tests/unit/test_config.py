from __future__ import annotations

from pathlib import Path

import pytest

from scribe.config import ConfigValidationError, load_config, validate_config_dict
from scribe.paths import ScribePaths


def test_default_config_is_valid() -> None:
    cfg = validate_config_dict({})
    assert cfg.schema_version == 1
    assert cfg.mode == "type"
    assert cfg.engine.profile == "whisper-tiny-en-q5_1"
    assert cfg.engine.residency == "warm_cpu"
    assert cfg.text.profile == "verbatim"
    assert cfg.ipc.bind_host == "127.0.0.1"
    assert cfg.privacy.persist_audio is False
    assert cfg.privacy.persist_transcripts is False


def test_unknown_top_level_key_rejected() -> None:
    with pytest.raises(ConfigValidationError, match="Unknown configuration key"):
        validate_config_dict({"unexpected_key": 123})


def test_unknown_nested_key_rejected() -> None:
    with pytest.raises(ConfigValidationError, match="engine.unknown_option"):
        validate_config_dict({"engine": {"unknown_option": True}})


def test_privacy_persistence_flags_rejected() -> None:
    with pytest.raises(ConfigValidationError, match="persist_audio"):
        validate_config_dict({"privacy": {"persist_audio": True}})
    with pytest.raises(ConfigValidationError, match="persist_transcripts"):
        validate_config_dict({"privacy": {"persist_transcripts": True}})


def test_non_loopback_bind_host_rejected() -> None:
    with pytest.raises(ConfigValidationError, match="ipc.bind_host"):
        validate_config_dict({"ipc": {"bind_host": "0.0.0.0"}})


def test_conflicting_hotkeys_rejected() -> None:
    with pytest.raises(ConfigValidationError, match="Conflicting hotkeys"):
        validate_config_dict(
            {"hotkeys": {"toggle": "Ctrl+Shift+Space", "hold": "ctrl+shift+space"}}
        )


def test_unsafe_hotkey_rejected() -> None:
    with pytest.raises(ConfigValidationError, match="Unsafe hotkey"):
        validate_config_dict({"hotkeys": {"toggle": "Ctrl+C"}})


def test_unknown_model_profile_rejected() -> None:
    with pytest.raises(ConfigValidationError, match="engine.profile"):
        validate_config_dict({"engine": {"profile": "fictional-model-v9"}})


def test_preroll_rejected_when_on_trigger() -> None:
    with pytest.raises(ConfigValidationError, match="preroll_ms"):
        validate_config_dict({"audio": {"capture_policy": "on_trigger", "preroll_ms": 200}})


def test_load_config_from_user_file(tmp_path: Path) -> None:
    paths = ScribePaths(
        config_dir=tmp_path / "cfg",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
    )
    paths.config_dir.mkdir(parents=True)
    paths.config_file.write_text("engine:\n  cpu_threads: 6\n", encoding="utf-8")

    cfg, loaded = load_config(paths=paths)
    assert loaded == paths.config_file
    assert cfg.engine.cpu_threads == 6
