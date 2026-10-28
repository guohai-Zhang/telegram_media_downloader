"""Unit test for module/resume.py"""

import os
import shutil
import tempfile
import unittest

from module import resume

CHUNK = 1024 * 1024


class PlanResumeTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write(self, payload: bytes) -> str:
        path = os.path.join(self.tmp, "temp_file")
        with open(path, "wb") as handle:
            handle.write(payload)
        return path

    def test_no_temp_file_starts_from_zero(self):
        plan = resume.plan_resume(os.path.join(self.tmp, "missing"), 10 * CHUNK, CHUNK)
        self.assertEqual((plan.start_offset, plan.discard_temp), (0, False))

    def test_partial_temp_resumes_on_chunk_boundary(self):
        path = self._write(b"x" * (3 * CHUNK + 17))
        plan = resume.plan_resume(path, 10 * CHUNK, CHUNK)
        self.assertEqual((plan.start_offset, plan.discard_temp), (3 * CHUNK, False))

    def test_temp_larger_than_media_is_discarded(self):
        path = self._write(b"x" * (11 * CHUNK))
        plan = resume.plan_resume(path, 10 * CHUNK, CHUNK)
        self.assertEqual((plan.start_offset, plan.discard_temp), (0, True))

    def test_temp_exactly_media_size_is_discarded(self):
        path = self._write(b"x" * (10 * CHUNK))
        plan = resume.plan_resume(path, 10 * CHUNK, CHUNK)
        self.assertEqual((plan.start_offset, plan.discard_temp), (0, True))

    def test_empty_temp_starts_from_zero(self):
        path = self._write(b"")
        plan = resume.plan_resume(path, 10 * CHUNK, CHUNK)
        self.assertEqual((plan.start_offset, plan.discard_temp), (0, False))
