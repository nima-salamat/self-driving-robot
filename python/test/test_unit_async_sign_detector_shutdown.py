"""Shutdown guarantees for the thread-based sign detector."""
import threading
import unittest

import numpy as np

from traffic_sign_detector.async_detector import AsyncSignDetector


class _BlockingDetector:
    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()

    def process_frame(self, frame, debug_frame=None, **kwargs):
        self.started.set()
        self.release.wait()
        return {"text": "STOP"}


class AsyncSignDetectorShutdownTests(unittest.TestCase):
    def test_close_reports_an_inference_thread_that_exceeds_timeout(self):
        detector_impl = _BlockingDetector()
        worker = AsyncSignDetector(detector_impl)
        frame = np.zeros((4, 6, 3), dtype=np.uint8)
        try:
            self.assertIsNotNone(worker.submit(frame))
            self.assertTrue(detector_impl.started.wait(1.0))

            with self.assertLogs(
                "traffic_sign_detector.async_detector", level="ERROR"
            ) as captured:
                stopped = worker.close(timeout_s=0.01)

            self.assertFalse(stopped)
            self.assertTrue(worker.status()["worker_alive"])
            self.assertIn("did not stop", captured.output[0])
        finally:
            detector_impl.release.set()

        self.assertTrue(worker.close(timeout_s=1.0))
        self.assertFalse(worker.status()["worker_alive"])

    def test_close_timeout_must_be_finite_and_non_negative(self):
        worker = AsyncSignDetector(_BlockingDetector())
        try:
            for timeout in (-0.1, float("inf"), float("nan"), True):
                with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                    worker.close(timeout_s=timeout)
        finally:
            self.assertTrue(worker.close(timeout_s=1.0))


    def test_close_atomically_blocks_resume_and_new_submissions(self):
        detector_impl = _BlockingDetector()
        worker = AsyncSignDetector(detector_impl)
        frame = np.zeros((4, 6, 3), dtype=np.uint8)
        try:
            self.assertIsNotNone(worker.submit(frame))
            self.assertTrue(detector_impl.started.wait(1.0))
            with self.assertLogs(
                "traffic_sign_detector.async_detector", level="ERROR"
            ):
                self.assertFalse(worker.close(timeout_s=0.01))

            worker.resume()
            worker.resume_requests()
            worker.pause()
            worker.pause_requests()
            self.assertIsNone(worker.submit(frame))
            status = worker.status()
            self.assertTrue(status["closed"])
            self.assertTrue(status["paused"])
            self.assertFalse(status["requests_enabled"])
            self.assertTrue(status["worker_alive"])
        finally:
            detector_impl.release.set()

        self.assertTrue(worker.close(timeout_s=1.0))
        self.assertFalse(worker.status()["worker_alive"])

if __name__ == "__main__":
    unittest.main()
