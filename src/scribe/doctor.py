"""Diagnostics for verifying Python runtime, config, engine dependencies, and local models."""

from __future__ import annotations

import platform
import sys
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from scribe import __version__
from scribe.config import ConfigValidationError, load_config
from scribe.engines.whispercpp import is_whispercpp_available
from scribe.models import (
    ModelNotInstalledError,
    ModelVerificationError,
    resolve_installed_model,
)
from scribe.paths import ScribePaths, get_paths


class CheckStatus(StrEnum):
    """Diagnostic status distinguishing ready, missing optional deps/models, and errors."""

    OK = "ok"
    MISSING_DEPENDENCY = "missing_dependency"
    MISSING_MODEL = "missing_model"
    UNSUPPORTED_RUNTIME = "unsupported_runtime"
    ERROR = "error"


@dataclass(frozen=True)
class DoctorCheck:
    name: str
    status: CheckStatus
    summary: str
    remediation: str = ""


@dataclass(frozen=True)
class DoctorReport:
    version: str
    ready_for_transcription: bool
    overall_state: str
    checks: tuple[DoctorCheck, ...]
    environment: dict[str, str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "ready_for_transcription": self.ready_for_transcription,
            "overall_state": self.overall_state,
            "checks": [{**asdict(c), "status": c.status.value} for c in self.checks],
            "environment": self.environment,
        }


def run_doctor(
    *,
    config_path: Path | None = None,
    paths: ScribePaths | None = None,
    verify_model_checksum: bool = True,
) -> DoctorReport:
    """Run all offline M1 diagnostics without downloading packages or models."""
    resolved_paths = paths or get_paths()
    checks: list[DoctorCheck] = []

    py_ver = sys.version_info
    if (py_ver.major, py_ver.minor) < (3, 12):
        checks.append(
            DoctorCheck(
                name="python_runtime",
                status=CheckStatus.UNSUPPORTED_RUNTIME,
                summary=f"Python {platform.python_version()} is unsupported.",
                remediation="Install Python 3.12 or newer.",
            )
        )
    else:
        checks.append(
            DoctorCheck(
                name="python_runtime",
                status=CheckStatus.OK,
                summary=f"Python {platform.python_version()} ({platform.machine()})",
            )
        )

    selected_profile: str | None = None
    try:
        cfg, loaded_file = load_config(config_path=config_path, paths=resolved_paths)
        selected_profile = cfg.engine.profile
        source_desc = str(loaded_file) if loaded_file else "packaged defaults (no user config file)"
        checks.append(
            DoctorCheck(
                name="configuration",
                status=CheckStatus.OK,
                summary=(
                    f"Valid schema v{cfg.schema_version} ({source_desc}); "
                    f"profile='{selected_profile}'."
                ),
            )
        )
    except (FileNotFoundError, ConfigValidationError) as exc:
        checks.append(
            DoctorCheck(
                name="configuration",
                status=CheckStatus.ERROR,
                summary=str(exc),
                remediation="Fix the YAML file and re-run `scribe config validate`.",
            )
        )

    runtime_ok, runtime_detail = is_whispercpp_available()
    if runtime_ok:
        checks.append(
            DoctorCheck(
                name="inference_runtime",
                status=CheckStatus.OK,
                summary=runtime_detail,
            )
        )
    else:
        checks.append(
            DoctorCheck(
                name="inference_runtime",
                status=CheckStatus.MISSING_DEPENDENCY,
                summary=runtime_detail,
                remediation='Install the CPU backend extra: python -m pip install ".[whispercpp]"',
            )
        )

    if selected_profile is not None:
        try:
            model_path = resolve_installed_model(
                selected_profile,
                paths=resolved_paths,
                verify_checksum=verify_model_checksum,
            )
            size_mb = model_path.stat().st_size / (1024 * 1024)
            checks.append(
                DoctorCheck(
                    name="local_model",
                    status=CheckStatus.OK,
                    summary=(
                        f"Model '{selected_profile}' verified at {model_path} ({size_mb:.1f} MiB)."
                    ),
                )
            )
        except ModelNotInstalledError as exc:
            checks.append(
                DoctorCheck(
                    name="local_model",
                    status=CheckStatus.MISSING_MODEL,
                    summary=f"Configured model '{selected_profile}' is not installed.",
                    remediation=str(exc),
                )
            )
        except ModelVerificationError as exc:
            checks.append(
                DoctorCheck(
                    name="local_model",
                    status=CheckStatus.ERROR,
                    summary=str(exc),
                    remediation=(
                        f"Re-import a verified file with "
                        f"`scribe models import {selected_profile} <file>`."
                    ),
                )
            )

    statuses = {c.status for c in checks}
    ready = statuses == {CheckStatus.OK}
    if ready:
        overall = "ready"
    elif CheckStatus.UNSUPPORTED_RUNTIME in statuses:
        overall = "unsupported_runtime"
    elif CheckStatus.ERROR in statuses:
        overall = "error"
    elif CheckStatus.MISSING_DEPENDENCY in statuses:
        overall = "missing_optional_dependency"
    elif CheckStatus.MISSING_MODEL in statuses:
        overall = "missing_model"
    else:
        overall = "not_ready"

    env_info = {
        "os": f"{platform.system()} {platform.release()}",
        "machine": platform.machine(),
        "config_file": str(resolved_paths.config_file),
        "models_dir": str(resolved_paths.models_dir),
    }

    return DoctorReport(
        version=__version__,
        ready_for_transcription=ready,
        overall_state=overall,
        checks=tuple(checks),
        environment=env_info,
    )
