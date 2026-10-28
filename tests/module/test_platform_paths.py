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
