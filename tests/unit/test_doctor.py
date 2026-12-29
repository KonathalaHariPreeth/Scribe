from __future__ import annotations

from pathlib import Path

import pytest

from scribe import doctor
from scribe.doctor import CheckStatus, run_doctor
from scribe.paths import ScribePaths


def _paths(tmp_path: Path) -> ScribePaths:
    return ScribePaths(
        config_dir=tmp_path / "cfg",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
    )


def test_doctor_reports_missing_optional_dependency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        doctor,
        "is_whispercpp_available",
        lambda: (False, "Missing optional package(s): pywhispercpp"),
    )
    report = run_doctor(paths=_paths(tmp_path))
    assert report.ready_for_transcription is False
    assert report.overall_state == "missing_optional_dependency"
    statuses = {c.name: c.status for c in report.checks}
    assert statuses["inference_runtime"] is CheckStatus.MISSING_DEPENDENCY
    assert statuses["local_model"] is CheckStatus.MISSING_MODEL


def test_doctor_reports_missing_model_when_runtime_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(doctor, "is_whispercpp_available", lambda: (True, "ok"))
    report = run_doctor(paths=_paths(tmp_path))
    assert report.ready_for_transcription is False
    assert report.overall_state == "missing_model"
    statuses = {c.name: c.status for c in report.checks}
    assert statuses["inference_runtime"] is CheckStatus.OK
    assert statuses["local_model"] is CheckStatus.MISSING_MODEL


def test_doctor_reports_ready_when_runtime_and_model_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _paths(tmp_path)
    fake_model = paths.models_dir / "ggml-tiny.en-q5_1.bin"
    fake_model.parent.mkdir(parents=True)
    fake_model.write_bytes(b"ok")

    monkeypatch.setattr(doctor, "is_whispercpp_available", lambda: (True, "ok"))
    monkeypatch.setattr(doctor, "resolve_installed_model", lambda *_a, **_kw: fake_model)

    report = run_doctor(paths=paths)
    assert report.ready_for_transcription is True
    assert report.overall_state == "ready"
