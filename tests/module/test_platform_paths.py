"""test platform path resolution"""

import os
import shutil
import tempfile
import unittest
from unittest import mock

from module import platform_paths


class PlatformPathsTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.default_data = os.path.join(
            self.tmp, "Library", "Application Support", "TelegramMediaDownloader"
        )

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_desktop_defaults_match_existing_gui_main(self):
        paths = platform_paths.resolve(home=self.tmp)
        self.assertEqual(paths.data_dir, self.default_data)
        self.assertEqual(
            paths.save_path, os.path.join(self.tmp, "Downloads", "Telegram")
        )
        self.assertEqual(paths.temp_dir, os.path.join(self.default_data, "temp"))
        self.assertEqual(paths.log_dir, os.path.join(self.default_data, "log"))

    def test_overrides_win_over_defaults(self):
        paths = platform_paths.resolve(
            home=self.tmp, overrides={"save_path": "/sdcard/TG"}
        )
        self.assertEqual(paths.save_path, "/sdcard/TG")
        self.assertEqual(paths.data_dir, self.default_data)

    def test_data_dir_override_moves_derived_dirs(self):
        paths = platform_paths.resolve(
            home=self.tmp, overrides={"data_dir": "/data/app"}
        )
        self.assertEqual(paths.temp_dir, os.path.join("/data/app", "temp"))
        self.assertEqual(paths.log_dir, os.path.join("/data/app", "log"))

    def test_override_of_unknown_key_raises(self):
        with self.assertRaises(KeyError):
            platform_paths.resolve(home=self.tmp, overrides={"nope": "/x"})

    def test_home_from_environment(self):
        with mock.patch.dict(os.environ, {"TDL_GUI_HOME": self.tmp}):
            self.assertEqual(platform_paths.resolve().data_dir, self.default_data)

    def test_explicit_home_beats_environment(self):
        with mock.patch.dict(os.environ, {"TDL_GUI_HOME": "/elsewhere"}):
            self.assertEqual(
                platform_paths.resolve(home=self.tmp).data_dir, self.default_data
            )


class MediaScannerTestCase(unittest.TestCase):
    """The completion callback that registers finished files with the gallery."""

    def test_same_path_scanned_twice_registers_once(self):
        scanned = []
        scanner = platform_paths.MediaScanner(scanned.append)
        scanner("/sdcard/TG/a.mp4")
        scanner("/sdcard/TG/a.mp4")
        self.assertEqual(scanned, ["/sdcard/TG/a.mp4"])

    def test_different_paths_each_register(self):
        scanned = []
        scanner = platform_paths.MediaScanner(scanned.append)
        scanner("/sdcard/TG/a.mp4")
        scanner("/sdcard/TG/b.mp4")
        self.assertEqual(scanned, ["/sdcard/TG/a.mp4", "/sdcard/TG/b.mp4"])

    def test_remembered_paths_are_bounded(self):
        scanned = []
        scanner = platform_paths.MediaScanner(scanned.append, remember=2)
        for name in ("a", "b", "c"):
            scanner(f"/sdcard/TG/{name}.mp4")
        # "a" has fallen out of the bounded memory, so it scans again
        scanner("/sdcard/TG/a.mp4")
        self.assertEqual(scanned[-1], "/sdcard/TG/a.mp4")
        self.assertEqual(len(scanned), 4)
        # ...but "c", still remembered, does not
        scanner("/sdcard/TG/c.mp4")
        self.assertEqual(len(scanned), 4)

    def test_scan_failure_is_contained(self):
        def boom(path):
            raise OSError("no media scanner")

        scanner = platform_paths.MediaScanner(boom)
        scanner("/sdcard/TG/a.mp4")  # must not raise

    def test_failed_scan_is_retried(self):
        calls = []

        def flaky(path):
            calls.append(path)
            if len(calls) == 1:
                raise OSError("transient")

        scanner = platform_paths.MediaScanner(flaky)
        scanner("/sdcard/TG/a.mp4")
        scanner("/sdcard/TG/a.mp4")
        self.assertEqual(len(calls), 2)
