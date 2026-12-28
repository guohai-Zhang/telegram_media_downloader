"""Reconnect media sessions when downloads slow down.

pyrogram keeps a few long-lived connections per DC for file transfers. Behind
a proxy such a connection can get throttled or stuck on a degraded node while
a fresh one would be fast again, so when the run's speed stays below
app.speed_watchdog_min_kb for a whole window, the media sessions are restarted.
"""
import asyncio

import pyrogram
from loguru import logger

from module.app import Application
from module.download_stat import get_downloaded_bytes, has_active_download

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
    for session in list(client.media_sessions.values()):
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
    while True:
        await asyncio.sleep(window)
        cur_bytes = get_downloaded_bytes()
        speed = (cur_bytes - last_bytes) / window
        last_bytes = cur_bytes
        if not should_reconnect(speed, min_speed, has_active_download()):
            continue
        logger.warning(
            f"download speed {speed / 1024:.0f} KB/s below "
            f"{app.speed_watchdog_min_kb} KB/s for {window}s, reconnecting"
        )
        try:
            await reconnect_media_sessions(client)
        except Exception as e:
            logger.exception("reconnect media sessions failed: {}", e)
        # count the next window from after the reconnect
        last_bytes = get_downloaded_bytes()
