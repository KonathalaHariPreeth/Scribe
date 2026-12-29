from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from scribe.models import (
    ModelNotInstalledError,
    ModelProfile,
    ModelVerificationError,
    import_model,
    list_models,
    load_manifest,
    remove_model,
    resolve_installed_model,
)
from scribe.paths import ScribePaths


def _make_test_paths(tmp_path: Path) -> ScribePaths:
    return ScribePaths(
        config_dir=tmp_path / "cfg",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
    )


def test_packaged_manifest_contains_verified_baselines() -> None:
    manifest = load_manifest()
    assert "whisper-tiny-en-q5_1" in manifest
    assert "whisper-base-en-q5_1" in manifest
    assert manifest["whisper-tiny-en-q5_1"].english_only is True
    assert manifest["whisper-tiny-q5_1"].english_only is False


def test_import_resolve_and_remove_model(tmp_path: Path) -> None:
    paths = _make_test_paths(tmp_path)
    payload = b"synthetic-ggml-bytes-for-unit-test"
    digest = hashlib.sha256(payload).hexdigest()

    fake_profile = ModelProfile(
        id="test-model",
        filename="ggml-test.bin",
        size_bytes=len(payload),
        sha256=digest,
        runtime="pywhispercpp",
        quantization="q5_1",
        english_only=True,
        languages=("en",),
        recommended_default=True,
        weights_license="MIT",
        conversion_license="MIT",
        source_url="https://example.invalid/ggml-test.bin",
        notes="Unit test profile",
    )
    manifest = {"test-model": fake_profile}

    with pytest.raises(ModelNotInstalledError):
        resolve_installed_model("test-model", paths=paths, manifest=manifest)

    src_file = tmp_path / "downloaded.bin"
    src_file.write_bytes(payload)

    status = import_model("test-model", src_file, paths=paths, manifest=manifest)
    assert status.installed is True
    assert status.size_on_disk_bytes == len(payload)

    resolved = resolve_installed_model(
        "test-model", paths=paths, manifest=manifest, verify_checksum=True
    )
    assert resolved.is_file()

    listed = list_models(paths=paths, manifest=manifest)
    assert len(listed) == 1
    assert listed[0].installed is True

    assert remove_model("test-model", paths=paths, manifest=manifest) is True
    assert remove_model("test-model", paths=paths, manifest=manifest) is False


def test_import_rejects_bad_checksum_without_storing_file(tmp_path: Path) -> None:
    paths = _make_test_paths(tmp_path)
    payload = b"corrupted-bytes"
    fake_profile = ModelProfile(
        id="test-model",
        filename="ggml-test.bin",
        size_bytes=len(payload),
        sha256="0" * 64,
        runtime="pywhispercpp",
        quantization="q5_1",
        english_only=True,
        languages=("en",),
        recommended_default=True,
        weights_license="MIT",
        conversion_license="MIT",
        source_url="https://example.invalid/ggml-test.bin",
        notes="Unit test profile",
    )
    manifest = {"test-model": fake_profile}

    src_file = tmp_path / "bad.bin"
    src_file.write_bytes(payload)

    with pytest.raises(ModelVerificationError, match="SHA-256 mismatch"):
        import_model("test-model", src_file, paths=paths, manifest=manifest)

    assert not (paths.models_dir / "ggml-test.bin").exists()
