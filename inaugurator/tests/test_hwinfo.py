import os
import shutil
import tempfile
import threading
import time
import unittest
from inaugurator import hwinfo


class TestSummarizeLatencies(unittest.TestCase):
    def test_percentiles_and_iops(self):
        latencies = [0.001] * 99 + [0.010]
        summary = hwinfo.summarize_latencies(latencies)
        self.assertEqual(summary['count'], 100)
        self.assertEqual(summary['block_size'], hwinfo.FDATASYNC_BLOCK_SIZE)
        self.assertEqual(summary['p50_ms'], 1.0)
        self.assertEqual(summary['p99_ms'], 10.0)
        self.assertEqual(summary['max_ms'], 10.0)
        self.assertEqual(summary['iops'], round(100 / 0.109, 1))

    def test_order_of_input_does_not_matter(self):
        self.assertEqual(hwinfo.summarize_latencies([0.003, 0.001, 0.002]),
                         hwinfo.summarize_latencies([0.001, 0.002, 0.003]))


class TestGetFdatasync(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.directory)

    def test_measures_and_removes_its_file(self):
        path = os.path.join(self.directory, 'fdatasync_test')
        summary = hwinfo.get_fdatasync(path)
        self.assertNotIn('error', summary)
        self.assertGreater(summary['count'], 0)
        self.assertGreater(summary['iops'], 0)
        self.assertFalse(os.path.exists(path))

    def test_reports_error_when_path_is_unusable(self):
        summary = hwinfo.get_fdatasync(os.path.join(self.directory, 'missing', 'fdatasync_test'))
        self.assertIn('error', summary)

    def test_reports_error_when_setup_uses_the_whole_time_limit(self):
        original = hwinfo.FDATASYNC_MAX_SECONDS
        hwinfo.FDATASYNC_MAX_SECONDS = 0
        self.addCleanup(setattr, hwinfo, 'FDATASYNC_MAX_SECONDS', original)
        path = os.path.join(self.directory, 'fdatasync_test')
        self.assertEqual(hwinfo.get_fdatasync(path), {'error': 'preallocation used the whole 0 seconds'})
        self.assertFalse(os.path.exists(path))

    def test_reports_error_when_the_disk_hangs(self):
        release = threading.Event()
        self.addCleanup(release.set)
        original = hwinfo._fdatasync_latencies
        hwinfo._fdatasync_latencies = lambda path: release.wait()
        self.addCleanup(setattr, hwinfo, '_fdatasync_latencies', original)
        start = time.time()
        summary = hwinfo.get_fdatasync(os.path.join(self.directory, 'fdatasync_test'), timeout=0.2)
        self.assertEqual(summary, {'error': 'did not finish in 0.2 seconds'})
        self.assertLess(time.time() - start, 5)


if __name__ == '__main__':
    unittest.main()
