"""Verified offline model manifest and local model store management."""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from scribe.paths import ScribePaths, get_paths


class ModelError(Exception):
    """Base error for model manifest and storage operations."""


class UnknownModelProfileError(ModelError):
    """Raised when a profile ID is not present in the verified manifest."""


class ModelNotInstalledError(ModelError):
    """Raised when a required model artifact has not been imported locally."""


class ModelVerificationError(ModelError):
    """Raised when a local artifact fails size or SHA-256 verification."""


@dataclass(frozen=True)
class ModelProfile:
    """Manifest entry describing a verified offline model artifact."""

    id: str
    filename: str
    size_bytes: int
    sha256: str
    runtime: str
    quantization: str
    english_only: bool
    languages: tuple[str, ...]
    recommended_default: bool
    weights_license: str
    conversion_license: str
    source_url: str
    notes: str


@dataclass(frozen=True)
class ModelStatus:
    """Installation status for one manifest profile."""

    profile: ModelProfile
    installed: bool
    path: Path
    size_on_disk_bytes: int


def load_manifest() -> dict[str, ModelProfile]:
    """Load the packaged read-only model manifest."""
    raw_text = (
        resources.files("scribe.resources")
        .joinpath("model_manifest.yaml")
        .read_text(encoding="utf-8")
    )
    parsed = yaml.safe_load(raw_text)
    if not isinstance(parsed, dict) or "profiles" not in parsed:
        raise ModelError("Packaged model_manifest.yaml is malformed.")

    raw_profiles = parsed["profiles"]
    if not isinstance(raw_profiles, dict):
        raise ModelError("Manifest 'profiles' must be a mapping.")

    profiles: dict[str, ModelProfile] = {}
    for profile_id, entry in raw_profiles.items():
        profiles[str(profile_id)] = _parse_profile(str(profile_id), entry)
    return profiles


def _parse_profile(profile_id: str, entry: Any) -> ModelProfile:
    if not isinstance(entry, dict):
        raise ModelError(f"Profile '{profile_id}' entry must be a mapping.")
    langs = entry.get("languages", [])
    return ModelProfile(
        id=profile_id,
        filename=str(entry["filename"]),
        size_bytes=int(entry["size_bytes"]),
        sha256=str(entry["sha256"]).lower(),
        runtime=str(entry["runtime"]),
        quantization=str(entry["quantization"]),
        english_only=bool(entry["english_only"]),
        languages=tuple(str(lang) for lang in langs),
        recommended_default=bool(entry.get("recommended_default", False)),
        weights_license=str(entry["weights_license"]),
        conversion_license=str(entry["conversion_license"]),
        source_url=str(entry["source_url"]),
        notes=str(entry.get("notes", "")),
    )


def get_profile(profile_id: str, manifest: dict[str, ModelProfile] | None = None) -> ModelProfile:
    """Look up a single profile from the verified manifest."""
    profiles = manifest if manifest is not None else load_manifest()
    if profile_id not in profiles:
        known = ", ".join(sorted(profiles))
        raise UnknownModelProfileError(
            f"Unknown model profile '{profile_id}'. Known profiles: {known}."
        )
    return profiles[profile_id]


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    """Compute lowercase hexadecimal SHA-256 digest of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest().lower()


def list_models(
    paths: ScribePaths | None = None,
    manifest: dict[str, ModelProfile] | None = None,
) -> list[ModelStatus]:
    """List all known manifest profiles along with local installation status and disk usage."""
    resolved_paths = paths or get_paths()
    profiles = manifest if manifest is not None else load_manifest()
    statuses: list[ModelStatus] = []
    for profile in profiles.values():
        target = resolved_paths.models_dir / profile.filename
        if target.is_file():
            statuses.append(
                ModelStatus(
                    profile=profile,
                    installed=True,
                    path=target,
                    size_on_disk_bytes=target.stat().st_size,
                )
            )
        else:
            statuses.append(
                ModelStatus(
                    profile=profile,
                    installed=False,
                    path=target,
                    size_on_disk_bytes=0,
                )
            )
    return statuses


def resolve_installed_model(
    profile_id: str,
    paths: ScribePaths | None = None,
    manifest: dict[str, ModelProfile] | None = None,
    *,
    verify_checksum: bool = False,
) -> Path:
    """Return the local path for an installed model, raising if missing or corrupt."""
    resolved_paths = paths or get_paths()
    profile = get_profile(profile_id, manifest=manifest)
    target = resolved_paths.models_dir / profile.filename
    if not target.is_file():
        raise ModelNotInstalledError(
            f"Model '{profile.id}' is not installed at {target}.\n"
            f"Acquire '{profile.filename}' explicitly from:\n  {profile.source_url}\n"
            f"Then import it with:\n  scribe models import {profile.id} <path-to-file>"
        )
    actual_size = target.stat().st_size
    if actual_size != profile.size_bytes:
        raise ModelVerificationError(
            f"Installed model '{profile.id}' has unexpected size {actual_size} bytes "
            f"(expected {profile.size_bytes} bytes). Re-import with `scribe models import`."
        )
    if verify_checksum:
        actual_sha = sha256_file(target)
        if actual_sha != profile.sha256:
            raise ModelVerificationError(
                f"Installed model '{profile.id}' failed SHA-256 verification: "
                f"got {actual_sha}, expected {profile.sha256}."
            )
    return target


def import_model(
    profile_id: str,
    source_path: Path,
    paths: ScribePaths | None = None,
    manifest: dict[str, ModelProfile] | None = None,
) -> ModelStatus:
    """Verify a local model artifact against the manifest and store one canonical copy."""
    resolved_paths = paths or get_paths()
    profile = get_profile(profile_id, manifest=manifest)

    if not source_path.is_file():
        raise FileNotFoundError(f"Source model file does not exist: {source_path}")

    actual_size = source_path.stat().st_size
    if actual_size != profile.size_bytes:
        raise ModelVerificationError(
            f"Size mismatch for '{profile.id}': got {actual_size} bytes, "
            f"expected {profile.size_bytes} bytes."
        )

    actual_sha = sha256_file(source_path)
    if actual_sha != profile.sha256:
        raise ModelVerificationError(
            f"SHA-256 mismatch for '{profile.id}': got {actual_sha}, expected {profile.sha256}."
        )

    resolved_paths.models_dir.mkdir(parents=True, exist_ok=True)
    target = resolved_paths.models_dir / profile.filename

    fd, tmp_name = tempfile.mkstemp(
        dir=resolved_paths.models_dir,
        prefix=f".{profile.filename}.",
        suffix=".tmp",
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        shutil.copyfile(source_path, tmp_path)
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    return ModelStatus(
        profile=profile,
        installed=True,
        path=target,
        size_on_disk_bytes=target.stat().st_size,
    )


def remove_model(
    profile_id: str,
    paths: ScribePaths | None = None,
    manifest: dict[str, ModelProfile] | None = None,
) -> bool:
    """Remove an installed local model artifact. Returns True if a file was deleted."""
    resolved_paths = paths or get_paths()
    profile = get_profile(profile_id, manifest=manifest)
    target = resolved_paths.models_dir / profile.filename
    if target.is_file():
        target.unlink()
        return True
    return False
