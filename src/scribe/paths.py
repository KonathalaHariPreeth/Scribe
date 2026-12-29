"""Platform-appropriate per-user directories for Scribe."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from platformdirs import PlatformDirs

APP_NAME = "scribe"


@dataclass(frozen=True)
class ScribePaths:
    """Resolved writable per-user directories (kept separate from packaged defaults)."""

    config_dir: Path
    data_dir: Path
    cache_dir: Path

    @property
    def config_file(self) -> Path:
        return self.config_dir / "config.yaml"

    @property
    def models_dir(self) -> Path:
        return self.data_dir / "models"


def get_paths() -> ScribePaths:
    """Resolve OS-appropriate directories with optional env overrides."""
    dirs = PlatformDirs(appname=APP_NAME, appauthor=False)
    config_dir = Path(os.environ.get("SCRIBE_CONFIG_DIR", dirs.user_config_dir))
    data_dir = Path(os.environ.get("SCRIBE_DATA_DIR", dirs.user_data_dir))
    cache_dir = Path(os.environ.get("SCRIBE_CACHE_DIR", dirs.user_cache_dir))
    return ScribePaths(config_dir=config_dir, data_dir=data_dir, cache_dir=cache_dir)
