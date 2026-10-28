"""Platform path resolution shared by the desktop and Android entry points.

Desktop uses macOS defaults; the Android native layer passes its own
directories through `overrides`, keyed by the `Paths` field names.
"""

import os
from collections import OrderedDict
from dataclasses import dataclass, fields
from typing import Callable, Dict, Optional

from loguru import logger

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


class MediaScanner:
    """De-duplicating adapter around a platform media-library registration.

    A finished download is handed to `scan` exactly once per path, so the
    gallery never ends up with two records for one file. Both a resumed
    download that finally completes and a plain re-download of the same
    message reach the completion callback with the same final path, which
    is why the de-duplication lives here rather than at the call site.

    The memory of what has been scanned is a bounded FIFO, not an unbounded
    set: the process backing this is a foreground service that can live for
    days, and an unbounded set would grow with every file it ever writes.
    The bound costs nothing in correctness - re-registering a path the
    scanner already knows updates the existing MediaStore row instead of
    adding a second one - and it buys the opposite behaviour where it is
    wanted: a file re-downloaded long after the first copy, with different
    bytes, gets re-scanned so the gallery shows the new content.

    A scan that raises is logged here and the path is *not* remembered, so
    the next completion of that path tries again. The caller's hook wrapper
    contains failures as well; this layer catches them too so that a failed
    scan cannot be mistaken for a successful one and suppressed forever.

    Parameters
    ----------
    scan: Callable[[str], None]
        Registers one existing file with the platform media library.
    remember: int
        How many recently scanned paths to suppress repeats for.
    """

    def __init__(self, scan: Callable[[str], None], remember: int = 512):
        self._scan = scan
        self._remember = remember
        self._seen: "OrderedDict[str, None]" = OrderedDict()

    def __call__(self, path: str) -> None:
        """Register `path`, unless it was registered a moment ago."""
        if path in self._seen:
            return
        try:
            self._scan(path)
        except Exception as e:  # pylint: disable = broad-except
            logger.warning(f"media scan failed for {path}: {e}")
            return
        self._seen[path] = None
        while len(self._seen) > self._remember:
            self._seen.popitem(last=False)
