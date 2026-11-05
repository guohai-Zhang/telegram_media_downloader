"""test speed watchdog"""
import asyncio
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.append("..")  # Adds higher directory to python modules path.

from module import speed_watchdog  # noqa: E402
from module.speed_watchdog import (  # noqa: E402
    next_window,
    reconnect_media_sessions,
    should_reconnect,
)


class FakeSession:
    def __init__(self):
        self.restarted = 0
        self.results = {1: SimpleNamespace(event=asyncio.Event())}

    async def restart(self):
        self.restarted += 1


def run(coro):
    # asyncio.run would unset the global loop other tests rely on
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


class SpeedWatchdogTestCase(unittest.TestCase):
    def test_should_reconnect(self):
        self.assertTrue(should_reconnect(100, 200, True))
        self.assertFalse(should_reconnect(300, 200, True))
        # idle runs are never slow
        self.assertFalse(should_reconnect(0, 200, False))

    def test_reconnect_restarts_sessions_and_fails_pending(self):
        sessions = {2: FakeSession(), 4: FakeSession()}
        client = SimpleNamespace(media_sessions=sessions)
        run(reconnect_media_sessions(client))
        for s in sessions.values():
            self.assertEqual(s.restarted, 1)
            self.assertTrue(s.results[1].event.is_set())

    def test_reconnect_covers_pooled_sessions_exactly_once(self):
        """The extra connections fast_download opens must be restarted too.

        The pool's first entry is pyrogram's own cached session, so a naive
        restart of both collections would restart it twice.
        """
        shared, extra, other = FakeSession(), FakeSession(), FakeSession()
        client = SimpleNamespace(
            media_sessions={2: shared, 4: other},
            media_session_pool={2: [shared, extra]},
        )
        run(reconnect_media_sessions(client))
        for s in (shared, extra, other):
            self.assertEqual(s.restarted, 1)

    def test_watchdog_reconnects_when_slow(self):
        app = SimpleNamespace(speed_watchdog_window=5, speed_watchdog_min_kb=200)
        calls = []

        async def fake_reconnect(client):
            calls.append(client)
            raise asyncio.CancelledError

        async def fast_sleep(_):
            pass

        with mock.patch.object(speed_watchdog, "get_downloaded_bytes", return_value=0), \
            mock.patch.object(speed_watchdog, "has_active_download", return_value=True), \
            mock.patch.object(speed_watchdog, "reconnect_media_sessions", fake_reconnect), \
            mock.patch.object(speed_watchdog.asyncio, "sleep", fast_sleep):
            with self.assertRaises(asyncio.CancelledError):
                run(speed_watchdog.speed_watchdog("client", app))
        self.assertEqual(calls, ["client"])

    def test_repeated_slow_windows_back_off_between_reconnects(self):
        app = SimpleNamespace(speed_watchdog_window=30, speed_watchdog_min_kb=200)
        sleeps = []
        reconnects = []

        async def fake_reconnect(client):
            reconnects.append(client)
            if len(reconnects) == 3:
                raise asyncio.CancelledError

        async def fast_sleep(seconds):
            sleeps.append(seconds)

        with mock.patch.object(speed_watchdog, "get_downloaded_bytes", return_value=0), \
            mock.patch.object(speed_watchdog, "has_active_download", return_value=True), \
            mock.patch.object(speed_watchdog, "reconnect_media_sessions", fake_reconnect), \
            mock.patch.object(speed_watchdog.asyncio, "sleep", fast_sleep):
            with self.assertRaises(asyncio.CancelledError):
                run(speed_watchdog.speed_watchdog("client", app))

        # base window, then doubling once each reconnect fails to improve speed
        self.assertEqual(sleeps, [30, 30, 60])

    def test_a_reconnect_that_lifts_the_speed_delays_the_backoff(self):
        """Speed well up but still under the threshold means the reconnect worked.

        The backoff has to reset, otherwise a link that is recovering gets
        sampled more and more slowly for no reason.
        """
        app = SimpleNamespace(speed_watchdog_window=30, speed_watchdog_min_kb=200)
        sleeps = []
        reconnects = []
        # 0 B/s, then 100 KB/s, then 110 KB/s: all below the 200 KB/s
        # threshold, but the jump to 100 KB/s is a real improvement
        totals = iter([0, 0, 0, 3_000_000, 3_000_000, 6_300_000, 6_300_000, 6_300_000])

        async def fake_reconnect(client):
            reconnects.append(client)
            if len(reconnects) == 4:
                raise asyncio.CancelledError

        async def fast_sleep(seconds):
            sleeps.append(seconds)

        with mock.patch.object(speed_watchdog, "get_downloaded_bytes", side_effect=lambda: next(totals)), \
            mock.patch.object(speed_watchdog, "has_active_download", return_value=True), \
            mock.patch.object(speed_watchdog, "reconnect_media_sessions", fake_reconnect), \
            mock.patch.object(speed_watchdog.asyncio, "sleep", fast_sleep):
            with self.assertRaises(asyncio.CancelledError):
                run(speed_watchdog.speed_watchdog("client", app))

        # the 100 KB/s window reset the backoff, so doubling only starts after
        # the next reconnect fails to improve anything
        self.assertEqual(sleeps, [30, 30, 30, 60])


class NextWindowTestCase(unittest.TestCase):
    def test_backs_off_exponentially_while_not_improving(self):
        base = 30
        windows = [
            next_window(base, consecutive, improved=False) for consecutive in range(5)
        ]
        self.assertEqual(windows, [30, 60, 120, 240, 240])

    def test_improvement_returns_to_the_base_window(self):
        self.assertEqual(next_window(30, 3, improved=True), 30)


if __name__ == "__main__":
    unittest.main()
