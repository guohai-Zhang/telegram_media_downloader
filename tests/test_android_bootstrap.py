"""test android_main bootstrap (no Telegram connection, no serving thread)"""

import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from loguru import logger

import android_main


class AndroidBootstrapTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cwd = os.getcwd()
        self.overrides = {
            "data_dir": os.path.join(self.tmp, "data"),
            "save_path": os.path.join(self.tmp, "download"),
            "temp_dir": os.path.join(self.tmp, "temp"),
            "log_dir": os.path.join(self.tmp, "log"),
        }
        self.threads = []
        self.servers = []
        self.sink_ids = []

    def tearDown(self):
        for server in self.servers:
            # serve_forever never ran (threads are stubbed), so the socket is
            # only closed; shutdown() would wait for a loop that never started
            server.server_close()
        for sink_id in self.sink_ids:
            logger.remove(sink_id)
        os.chdir(self.cwd)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _boot(self):
        """Run start() with nothing that would connect, serve or loop."""
        real_add = android_main._add_log_file

        def add_log_file(log_dir, level):
            self.sink_ids.append(real_add(log_dir, level))
            return self.sink_ids[-1]

        def start_thread(target, name):
            self.threads.append(name)

        with mock.patch.object(
            android_main, "_add_log_file", side_effect=add_log_file
        ), mock.patch.object(
            android_main, "_start_thread", side_effect=start_thread
        ), mock.patch(
            "module.controller.Controller"
        ) as controller:
            port = android_main.start(self.overrides)
        self.servers.append(android_main._server)
        return port, controller

    def test_start_returns_listening_port_and_sets_cwd(self):
        port, _ = self._boot()
        self.assertGreater(port, 0)
        self.assertEqual(
            os.path.realpath(os.getcwd()),
            os.path.realpath(self.overrides["data_dir"]),
        )
        self.assertEqual(self.threads, ["asyncio", "web"])

    def test_start_never_starts_the_download_bot(self):
        with mock.patch("media_downloader.start_download_bot") as start_bot:
            self._boot()
        start_bot.assert_not_called()

    def test_register_gui_gets_the_token_and_no_native_actions(self):
        with mock.patch("module.web.register_gui") as register_gui:
            self._boot()
        register_gui.assert_called_once()
        _, args, kwargs = register_gui.mock_calls[0]
        self.assertEqual(args[1], android_main.token())
        self.assertIsNone(kwargs["native"])

    def test_token_is_stable_within_process(self):
        self.assertNotEqual(android_main.token(), "")
        self.assertEqual(len(set([android_main.token(), android_main.token()])), 1)

    def test_interrupted_notice_present_after_dirty_journal(self):
        self._write_journal(
            {
                "state": "running",
                "chat_id": 7,
                "message_id": 9,
                "file_name": "holiday.mp4",
            }
        )
        self._boot()
        notice = android_main.interrupted_notice()
        self.assertIsNotNone(notice)
        self.assertIn("holiday.mp4", notice)

    def test_interrupted_notice_does_not_promise_an_automatic_resume(self):
        # start() only connects; downloading needs the user to press
        # the start button. The dialog must not claim otherwise.
        self._write_journal(
            {
                "state": "running",
                "chat_id": 7,
                "message_id": 9,
                "file_name": "holiday.mp4",
            }
        )
        self._boot()
        notice = android_main.interrupted_notice()
        self.assertNotIn("将继续", notice)
        self.assertIn("已保留", notice)
        self.assertIn("重新开始下载", notice)

    def test_interrupted_notice_is_not_also_shown_in_the_page(self):
        # the native layer already raises a dialog from interrupted_notice();
        # repeating it as an in-page banner shows the same text twice
        self._write_journal(
            {
                "state": "running",
                "chat_id": 7,
                "message_id": 9,
                "file_name": "holiday.mp4",
            }
        )
        _, controller = self._boot()
        shown = [call.args[0] for call in controller.return_value.set_notice.mock_calls]
        self.assertNotIn("holiday.mp4", "".join(shown))
        self.assertIn("holiday.mp4", android_main.interrupted_notice())

    def test_no_notice_after_clean_journal(self):
        self._write_journal({"state": "clean"})
        self._boot()
        self.assertIsNone(android_main.interrupted_notice())

    def test_journal_write_failure_does_not_break_startup(self):
        self._write_journal(
            {
                "state": "running",
                "chat_id": 7,
                "message_id": 9,
                "file_name": "holiday.mp4",
            }
        )
        with mock.patch(
            "module.run_journal.RunJournal.mark_clean_exit",
            side_effect=OSError("No space left on device"),
        ):
            port, _ = self._boot()
        self.assertGreater(port, 0)
        self.assertIn("holiday.mp4", android_main.interrupted_notice())

    def test_start_injects_journal_as_download_hook(self):
        import media_downloader  # pylint: disable = import-outside-toplevel

        self._boot()
        hook = media_downloader.app.on_download_start
        self.addCleanup(setattr, media_downloader.app, "on_download_start", None)
        self.addCleanup(setattr, media_downloader.app, "on_download_end", None)
        self.assertIsNotNone(hook)
        hook(5, 6, "trip.mp4")
        interrupted = android_main.journal().last_interrupted()
        self.assertEqual(
            (interrupted.chat_id, interrupted.message_id, interrupted.file_name),
            (5, 6, "trip.mp4"),
        )
        media_downloader.app.on_download_end()
        self.assertIsNone(android_main.journal().last_interrupted())

    def test_journal_marks_are_contained(self):
        self._boot()
        journal = android_main.journal()
        with mock.patch(
            "module.run_journal.RunJournal.mark_running",
            side_effect=OSError("No space left on device"),
        ), mock.patch(
            "module.run_journal.RunJournal.mark_clean_exit",
            side_effect=OSError("No space left on device"),
        ):
            journal.mark_running(1, 2, "a.mp4")
            journal.mark_clean_exit()

    def _write_journal(self, data):
        os.makedirs(self.overrides["data_dir"], exist_ok=True)
        path = os.path.join(self.overrides["data_dir"], android_main.JOURNAL_NAME)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
