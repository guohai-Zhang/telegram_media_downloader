"""Platform path resolution shared by the desktop and Android entry points.

Desktop uses macOS defaults; the Android native layer passes its own
directories through `overrides`, keyed by the `Paths` field names.
"""

import os
from dataclasses import dataclass, fields
from typing import Dict, Optional

APP_DIR_NAME = "TelegramMediaDownloader"


@dataclass
class Paths:
    """Directories the app reads and writes."""

    data_dir: str
    save_path: str
    temp_dir: str
    log_dir: str


def _home(home: Optional[str] = None) -> str:
    """Home directory; TDL_GUI_HOME lets dev runs and smoke tests use a scratch dir."""
    return home or os.environ.get("TDL_GUI_HOME") or os.path.expanduser("~")


def resolve(
    home: Optional[str] = None, overrides: Optional[Dict[str, str]] = None
) -> Paths:
    """Resolve app directories.

    Desktop defaults apply unless `overrides` supplies a field. temp_dir and
    log_dir default to subfolders of the (possibly overridden) data_dir.
    Unknown override keys raise KeyError so a typo in the native layer fails
    loudly instead of being silently ignored.
    """
    overrides = dict(overrides or {})
    known = {field.name for field in fields(Paths)}
    unknown = set(overrides) - known
    if unknown:
        raise KeyError(f"unknown path override(s): {sorted(unknown)}")

    base = _home(home)
    data_dir = overrides.get("data_dir") or os.path.join(
        base, "Library", "Application Support", APP_DIR_NAME
    )
    return Paths(
        data_dir=data_dir,
        save_path=overrides.get("save_path")
        or os.path.join(base, "Downloads", "Telegram"),
        temp_dir=overrides.get("temp_dir") or os.path.join(data_dir, "temp"),
        log_dir=overrides.get("log_dir") or os.path.join(data_dir, "log"),
    )
