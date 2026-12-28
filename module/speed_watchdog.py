"""Reconnect media sessions when downloads slow down.

pyrogram keeps one long-lived connection per DC for file transfers, shared by
every concurrent download. Behind a proxy that connection can get throttled or
stuck on a degraded node while a fresh one would be fast again, so when the
run's speed stays below app.speed_watchdog_min_kb for a whole window, the media
sessions are restarted.

Reconnecting cannot help when the link itself is slow, and the watchdog cannot
tell the two apart, so repeated reconnects back off: each one that fails to
improve the speed doubles the window, up to MAX_BACKOFF_FACTOR times the
configured one. Without that, a merely slow link would be reconnected every
window forever, and each reconnect resets TCP slow start -- the watchdog would
become the reason downloads are slow.
"""
import asyncio

import pyrogram
from loguru import logger

from module.app import Application
from module.download_stat import get_downloaded_bytes, has_active_download
from module.fast_download import pooled_sessions

# a reconnect counts as having helped when it lifts the speed by this much.
# An absolute target (back above min_speed) would never be reached on a link
# that is simply slow, so every reconnect there would look like a failure.
IMPROVED_RATIO = 1.5
# the slowest the watchdog ever samples, as a multiple of the configured window
MAX_BACKOFF_FACTOR = 8


def next_window(window: int, consecutive: int, improved: bool) -> int:
    """How long to wait before the next sample.

    Args:
        window: the configured window in seconds.
        consecutive: reconnects so far that did not improve the speed.
        improved: whether the last reconnect improved the speed.
    """
    if improved:
        return window
    return min(window * 2**consecutive, window * MAX_BACKOFF_FACTOR)

_original_restart = pyrogram.session.Session.restart


async def _serialized_restart(self):
    """Session.restart, but never two at once on the same session.

    pyrogram's restart is stop() then start() with no guard, and its
    recv_worker reads whichever connection `self.connection` names when it
    runs. When the connection drops, pyrogram schedules a restart of its own;
    if the watchdog restarts the same session meanwhile, the two start()
    calls interleave, both recv_workers end up reading the last connection
    assigned, and every read fails with "read() called while another
    coroutine is already waiting for incoming data" -- the session never
    recovers. A restart already under way yields a fresh connection anyway,
    so a second request is dropped rather than queued.
    """
    lock = self.__dict__.setdefault("_tmd_restart_lock", asyncio.Lock())
    if lock.locked():
        logger.debug("session restart already in progress, skipped")
        return
    async with lock:
        await _original_restart(self)


# patched on the class so pyrogram's own restarts take the lock too
pyrogram.session.Session.restart = _serialized_restart


# a reconnect counts as having helped when it lifts the speed by this much.
# An absolute target (back above min_speed) would never be reached on a link
# that is simply slow, so every reconnect there would look like a failure.
IMPROVED_RATIO = 1.5
# the slowest the watchdog ever samples, as a multiple of the configured window
MAX_BACKOFF_FACTOR = 8


def next_window(window: int, consecutive: int, improved: bool) -> int:
    """How long to wait before the next sample.

    Args:
        window: the configured window in seconds.
        consecutive: reconnects so far that did not improve the speed.
        improved: whether the last reconnect improved the speed.
    """
    if improved:
        return window
    return min(window * 2**consecutive, window * MAX_BACKOFF_FACTOR)


def should_reconnect(speed: float, min_speed: float, active: bool) -> bool:
    """Whether the last window was slow enough to warrant a reconnect.

    Args:
        speed: average bytes per second over the last window.
        min_speed: the configured threshold in bytes per second.
        active: whether any file is still being received; an idle run (all
            files done, or only waiting for the next message) is not slow.
    """
    return active and speed < min_speed


async def reconnect_media_sessions(client: pyrogram.Client):
    """Restart every media session in place.

    Downloads in progress keep their Session object (pyrogram's get_file holds
    it for the whole file), so they continue on the new connection.
    """
    # the pool's first entry is pyrogram's own cached session, so dedupe by
    # identity rather than restarting it twice
    sessions = list(client.media_sessions.values()) + pooled_sessions(client)
    seen = set()
    for session in sessions:
        if id(session) in seen:
            continue
        seen.add(id(session))
        await session.restart()
        # requests sent on the old connection will never be answered; fail
        # them now so Session.invoke retries at once instead of after its
        # 15 s timeout
        for result in list(session.results.values()):
            result.event.set()


async def speed_watchdog(client: pyrogram.Client, app: Application):
    """Watch the run's download speed until cancelled."""
    window = max(app.speed_watchdog_window, 5)
    min_speed = app.speed_watchdog_min_kb * 1024
    last_bytes = get_downloaded_bytes()
    sleep_for = window
    # reconnects in a row that did not improve the speed
    consecutive = 0
    trigger_speed = 0.0
    while True:
        await asyncio.sleep(sleep_for)
        cur_bytes = get_downloaded_bytes()
        speed = (cur_bytes - last_bytes) / sleep_for
        last_bytes = cur_bytes

        # this window followed a reconnect: did it help? A stuck connection
        # trades 0 B/s for 0 B/s, which the ratio alone would call an
        # improvement, so the speed has to actually have risen.
        improved = (
            consecutive > 0
            and speed > trigger_speed
            and speed >= trigger_speed * IMPROVED_RATIO
        )
        if improved:
            consecutive = 0

        if not should_reconnect(speed, min_speed, has_active_download()):
            # the run is healthy again; sample at the configured rate
            sleep_for = window
            consecutive = 0
            continue

        logger.warning(
            f"download speed {speed / 1024:.0f} KB/s below "
            f"{app.speed_watchdog_min_kb} KB/s for {sleep_for}s, reconnecting"
        )
        try:
            await reconnect_media_sessions(client)
        except Exception as e:
            logger.exception("reconnect media sessions failed: {}", e)
        sleep_for = next_window(window, consecutive, improved)
        trigger_speed = speed
        consecutive += 1
        # count the next window from after the reconnect
        last_bytes = get_downloaded_bytes()
