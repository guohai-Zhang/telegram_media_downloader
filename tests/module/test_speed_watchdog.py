"""test speed watchdog"""
import asyncio
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.append("..")  # Adds higher directory to python modules path.

from module import speed_watchdog  # noqa: E402
from module.speed_watchdog import (  # noqa: E402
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


if __name__ == "__main__":
    unittest.main()
