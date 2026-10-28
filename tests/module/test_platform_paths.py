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

    def test_empty_override_raises_instead_of_falling_back(self):
        # a silent fallback to the macOS default would mean, on Android,
        # "下载到了但手机上找不到" with nothing in the log
        for key in ("data_dir", "save_path", "temp_dir", "log_dir"):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    platform_paths.resolve(home=self.tmp, overrides={key: ""})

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

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.scanned = []
        self.scanner = platform_paths.MediaScanner(self.scanned.append)

    def _file(self, name, content=b"one"):
        """Create (or replace) a file and return its path."""
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as handle:
            handle.write(content)
        return path

    @staticmethod
    def _retouch(path, content):
        """Rewrite a file with a modification time that is certainly different."""
        with open(path, "wb") as handle:
            handle.write(content)
        stat = os.stat(path)
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))

    def test_same_path_scanned_twice_registers_once(self):
        path = self._file("a.mp4")
        self.scanner(path)
        self.scanner(path)
        self.assertEqual(self.scanned, [path])

    def test_different_paths_each_register(self):
        first, second = self._file("a.mp4"), self._file("b.mp4")
        self.scanner(first)
        self.scanner(second)
        self.assertEqual(self.scanned, [first, second])

    def test_replaced_file_registers_again(self):
        """A re-download with different bytes must refresh the gallery entry."""
        path = self._file("a.mp4", b"one")
        self.scanner(path)
        self._retouch(path, b"different bytes")
        self.scanner(path)
        self.assertEqual(self.scanned, [path, path])

    def test_untouched_file_never_registers_again(self):
        """Repeats are suppressed by identity, not by how recent they were."""
        path = self._file("a.mp4")
        self.scanner(path)
        for name in range(5):
            self.scanner(self._file(f"filler{name}.mp4"))
        self.scanner(path)
        self.assertEqual(self.scanned.count(path), 1)

    def test_memory_is_bounded(self):
        """Old entries are evicted; the only cost is one redundant re-scan."""
        scanner = platform_paths.MediaScanner(self.scanned.append, remember=2)
        paths = [self._file(f"{name}.mp4") for name in ("a", "b", "c")]
        for path in paths:
            scanner(path)
        self.assertEqual(len(self.scanned), 3)
        scanner(paths[2])  # still remembered
        self.assertEqual(len(self.scanned), 3)
        scanner(paths[0])  # evicted, so scanned a second time
        self.assertEqual(self.scanned[-1], paths[0])
        self.assertEqual(len(self.scanned), 4)

    def test_scan_failure_is_contained(self):
        def boom(_path):
            raise OSError("no media scanner")

        platform_paths.MediaScanner(boom)(self._file("a.mp4"))  # must not raise

    def test_failed_scan_is_retried(self):
        calls = []

        def flaky(path):
            calls.append(path)
            if len(calls) == 1:
                raise OSError("transient")

        scanner = platform_paths.MediaScanner(flaky)
        path = self._file("a.mp4")
        scanner(path)
        scanner(path)
        self.assertEqual(len(calls), 2)

    def test_vanished_file_is_scanned_but_not_remembered(self):
        """An unreadable file must not be recorded as successfully scanned."""
        missing = os.path.join(self.tmp, "gone.mp4")
        self.scanner(missing)
        self.scanner(missing)
        self.assertEqual(self.scanned, [missing, missing])
