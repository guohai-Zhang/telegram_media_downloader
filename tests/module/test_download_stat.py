"""test download_stat"""

import unittest

from module import download_stat
from module.download_stat import DownloadState


class DownloadStatTestCase(unittest.TestCase):
    def test_reset_download_stat(self):
        download_stat.get_download_result()[1] = {2: {"down_byte": 1}}
        download_stat.set_download_state(DownloadState.StopDownload)
        result_ref = download_stat.get_download_result()

        download_stat.reset_download_stat()

        self.assertEqual(download_stat.get_download_result(), {})
        # web.py keeps using the same dict object, so it must be cleared in place
        self.assertIs(download_stat.get_download_result(), result_ref)
        self.assertEqual(download_stat.get_total_download_speed(), 0)
        self.assertIs(download_stat.get_download_state(), DownloadState.Downloading)

    def test_speed_is_windowed_and_decays_when_stalled(self):
        download_stat.reset_download_stat()
        samples = download_stat.deque([(0.0, 0)])
        mb = 1024 * 1024
        for t in (2.0, 4.0, 6.0):
            download_stat._push_sample(samples, t, int(t / 2) * mb)
        entry = {"down_byte": 3 * mb, "total_size": 10 * mb, "samples": samples}

        # 3MB over 6s, right after the last chunk
        self.assertEqual(download_stat.file_download_speed(entry, now=6.0), mb // 2)
        # no new chunk for a while: speed falls instead of freezing
        self.assertLess(download_stat.file_download_speed(entry, now=30.0), mb // 8)

    def test_window_drops_old_samples(self):
        samples = download_stat.deque()
        for t in range(0, 100):
            download_stat._push_sample(samples, float(t), t * 1000)
        # one anchor at/before the window start plus the samples inside it
        self.assertLessEqual(len(samples), download_stat.SPEED_WINDOW + 2)
        self.assertEqual(download_stat._window_speed(samples, 99.0), 1000)

    def test_finished_file_reports_zero(self):
        entry = {"down_byte": 5, "total_size": 5, "samples": download_stat.deque()}
        self.assertEqual(download_stat.file_download_speed(entry), 0)
