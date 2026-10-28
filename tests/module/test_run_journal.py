"""Unit test for module/run_journal.py"""

import json
import os
import shutil
import tempfile
import unittest

from module import run_journal


class RunJournalTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "run_journal.json")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_clean_exit_reports_no_interruption(self):
        j = run_journal.RunJournal(self.path)
        j.mark_running(1, 2, "a.mp4")
        j.mark_clean_exit()
        self.assertIsNone(run_journal.RunJournal(self.path).last_interrupted())

    def test_missing_clean_exit_reports_interruption(self):
        j = run_journal.RunJournal(self.path)
        j.mark_running(42, 7, "big.mp4")
        # no mark_clean_exit: simulates being killed
        found = run_journal.RunJournal(self.path).last_interrupted()
        self.assertEqual(
            (found.chat_id, found.message_id, found.file_name), (42, 7, "big.mp4")
        )

    def test_no_journal_file_reports_no_interruption(self):
        self.assertIsNone(run_journal.RunJournal(self.path).last_interrupted())

    def test_corrupt_journal_reports_no_interruption(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("{not json")
        self.assertIsNone(run_journal.RunJournal(self.path).last_interrupted())

    def test_empty_journal_reports_no_interruption(self):
        open(self.path, "w", encoding="utf-8").close()
        self.assertIsNone(run_journal.RunJournal(self.path).last_interrupted())

    def test_wrongly_shaped_journal_reports_no_interruption(self):
        payloads = [
            [1, 2],
            "text",
            {"state": "running"},
            {"state": "running", "chat_id": "x", "message_id": 1, "file_name": "a"},
        ]
        for payload in payloads:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(payload, f)
            self.assertIsNone(run_journal.RunJournal(self.path).last_interrupted())

    def test_clean_exit_without_prior_run_is_harmless(self):
        j = run_journal.RunJournal(self.path)
        j.mark_clean_exit()
        self.assertIsNone(run_journal.RunJournal(self.path).last_interrupted())

    def test_later_run_overwrites_earlier_one(self):
        j = run_journal.RunJournal(self.path)
        j.mark_running(1, 1, "first.mp4")
        j.mark_running(2, 9, "second.mp4")
        found = run_journal.RunJournal(self.path).last_interrupted()
        self.assertEqual((found.chat_id, found.message_id), (2, 9))

    def test_write_leaves_no_temp_file_and_creates_parent_dir(self):
        path = os.path.join(self.tmp, "sub", "run_journal.json")
        run_journal.RunJournal(path).mark_running(1, 2, "a.mp4")
        self.assertEqual(os.listdir(os.path.dirname(path)), ["run_journal.json"])

    def test_failed_write_keeps_previous_journal(self):
        j = run_journal.RunJournal(self.path)
        j.mark_running(1, 2, "a.mp4")
        # an unserialisable value makes the write fail midway
        with self.assertRaises(TypeError):
            j.mark_running(3, 4, object())
        found = run_journal.RunJournal(self.path).last_interrupted()
        self.assertEqual((found.chat_id, found.message_id), (1, 2))
        self.assertEqual(os.listdir(self.tmp), ["run_journal.json"])
