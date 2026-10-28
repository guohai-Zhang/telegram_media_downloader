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
    loudly instead of being silently ignored. An empty override value is
    rejected the same way, and for the same reason: falling back to the macOS
    default on Android would put the downloads somewhere no file manager on
    the phone looks - "下载到了但手机上找不到", with nothing in the log.
    """
    overrides = dict(overrides or {})
    known = {field.name for field in fields(Paths)}
    unknown = set(overrides) - known
    if unknown:
        raise KeyError(f"unknown path override(s): {sorted(unknown)}")
    empty = sorted(key for key, value in overrides.items() if not value)
    if empty:
        raise ValueError(f"empty path override(s): {empty}")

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

    A finished download is handed to `scan` once per *version* of a file.
    A resumed download that finally completes and a plain re-download of
    the same message both reach the completion callback with the same final
    path and the same bytes; the second one is dropped here so the gallery
    never ends up with two records, and the platform is spared a pointless
    round trip through the scanner service.

    The memory is keyed on file identity - path, size and modification time
    - rather than on the path alone. Keying on the path would suppress the
    scan when a file is genuinely replaced with different content, leaving
    a stale size, duration and thumbnail in the gallery; keying on identity
    means a changed file always re-registers and an unchanged one never
    does, with no dependence on how many other files happened to complete
    in between.

    The memory is also capped, to a few hundred entries, purely so that a
    foreground service running for days does not accumulate one entry per
    file it has ever written. Eviction is housekeeping, not part of the
    de-duplication contract: re-registering a path the scanner already
    knows updates the existing row rather than adding a second one, so an
    evicted entry costs one redundant scan and nothing else.

    A scan that raises is logged here and *not* remembered, so the next
    completion of that path tries again. The caller's hook wrapper contains
    failures as well; this layer catches them too so that a failed scan
    cannot be mistaken for a successful one and suppressed forever. A file
    whose identity cannot be read (it vanished, or the volume went away) is
    scanned and not remembered, for the same reason.

    Parameters
    ----------
    scan: Callable[[str], None]
        Registers one existing file with the platform media library.
    remember: int
        How many recently scanned file versions to suppress repeats for.
    """

    def __init__(self, scan: Callable[[str], None], remember: int = 512):
        self._scan = scan
        self._remember = remember
        self._seen: "OrderedDict[tuple, None]" = OrderedDict()

    def __call__(self, path: str) -> None:
        """Register `path`, unless this exact version of it is already known."""
        identity = self._identity(path)
        if identity is not None and identity in self._seen:
            return
        try:
            self._scan(path)
        except Exception as e:  # pylint: disable = broad-except
            logger.warning(f"media scan failed for {path}: {e}")
            return
        if identity is None:
            return
        self._seen[identity] = None
        while len(self._seen) > self._remember:
            self._seen.popitem(last=False)

    @staticmethod
    def _identity(path: str) -> Optional[tuple]:
        """What makes this file *this version* of itself, or None if unreadable."""
        try:
            stat = os.stat(path)
        except OSError:
            return None
        return (path, stat.st_size, stat.st_mtime_ns)
