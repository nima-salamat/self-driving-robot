"""Shutdown guarantees for the thread-based sign detector."""
import threading
import time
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


class _DebugPreferenceDetector:
    def __init__(self):
        self.hide_rejected = False
        self.completed = []

    def set_debug_overlay_options(self, *, hide_rejected=False):
        self.hide_rejected = bool(hide_rejected)

    def process_frame(self, frame, debug_frame=None, **kwargs):
        self.completed.append((int(frame[0, 0, 0]), self.hide_rejected))
        return {"text": "STOP", "debug_frame": debug_frame}


class AsyncSignDetectorShutdownTests(unittest.TestCase):
    def test_worker_forwards_yolo_and_svm_thresholds_to_thread_detector(self):
        class OptionRecordingDetector:
            def __init__(self):
                self.options = []
                self.changed = threading.Condition()

            def process_frame(
                self, frame, debug_frame=None, confidence_threshold=None,
                svm_rejection_threshold=None, target_sign_types=None,
            ):
                with self.changed:
                    self.options.append((
                        confidence_threshold,
                        svm_rejection_threshold,
                        target_sign_types,
                    ))
                    self.changed.notify_all()
                return {"text": "STOP"}

        detector_impl = OptionRecordingDetector()
        worker = AsyncSignDetector(detector_impl)
        frame = np.zeros((4, 6, 3), dtype=np.uint8)
        try:
            yolo_id = worker.submit(frame, confidence_threshold=0.43)
            self.assertIsNotNone(yolo_id)
            with detector_impl.changed:
                self.assertTrue(
                    detector_impl.changed.wait_for(
                        lambda: len(detector_impl.options) >= 1, timeout=1.0
                    )
                )

            svm_id = worker.submit(frame, svm_rejection_threshold=0.8)
            self.assertIsNotNone(svm_id)
            with detector_impl.changed:
                self.assertTrue(
                    detector_impl.changed.wait_for(
                        lambda: len(detector_impl.options) >= 2, timeout=1.0
                    )
                )

            self.assertEqual(
                detector_impl.options,
                [(0.43, None, None), (None, 0.8, None)],
            )
        finally:
            self.assertTrue(worker.close(timeout_s=1.0))


    def test_debug_overlay_preference_is_applied_per_worker_request(self):
        detector_impl = _DebugPreferenceDetector()
        worker = AsyncSignDetector(detector_impl)
        try:
            frame = np.zeros((4, 6, 3), dtype=np.uint8)
            worker.set_debug_overlay_options(hide_rejected=True)
            first_id = worker.submit(frame)
            self.assertIsNotNone(first_id)

            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and len(detector_impl.completed) < 1:
                time.sleep(0.005)
            self.assertEqual(detector_impl.completed, [(0, True)])

            worker.set_debug_overlay_options(hide_rejected=False)
            frame.fill(1)
            second_id = worker.submit(frame)
            self.assertIsNotNone(second_id)

            deadline = time.monotonic() + 1.0
            latest = None
            while time.monotonic() < deadline:
                latest = worker.latest()
                if len(detector_impl.completed) == 2 and latest is not None and latest[0] == second_id:
                    break
                time.sleep(0.005)
            self.assertEqual(detector_impl.completed, [(0, True), (1, False)])
            self.assertIsNotNone(latest)
            self.assertEqual(latest[0], second_id)
        finally:
            self.assertTrue(worker.close(timeout_s=1.0))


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
