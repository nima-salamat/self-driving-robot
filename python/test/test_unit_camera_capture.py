import threading
import unittest
from unittest.mock import Mock, patch
from collections import deque
from types import SimpleNamespace
from pathlib import Path
import sys

import numpy as np

PYTHON_ROOT = Path(__file__).resolve().parents[1]
if str(PYTHON_ROOT) not in sys.path:
    sys.path.insert(0, str(PYTHON_ROOT))

from vision.camera import Camera


class BlockingPicamera:
    def __init__(self, frame):
        self.frame = frame
        self.started = threading.Event()
        self.release = threading.Event()

    def capture_array(self):
        self.started.set()
        if not self.release.wait(2.0):
            raise TimeoutError("test capture was not released")
        return self.frame


class CameraCaptureStatusTests(unittest.TestCase):
    def make_camera(self, picam):
        camera = Camera.__new__(Camera)
        camera.config = SimpleNamespace(PERFORMANCE=False, runtime_metrics=None)
        camera._shared_capture = None
        camera.camera_initialized = True
        camera.pi_mode = True
        camera.picam = picam
        camera.camera_calibration = SimpleNamespace(undistort=lambda frame: frame)
        camera.last_capture_valid = True
        camera.last_capture_at = 1.0
        camera.last_capture_duration_ms = 10.0
        camera.frame_sequence = 7
        camera.consecutive_failures = 0
        camera._capture_timestamps = deque(maxlen=120)
        camera.measured_frame_rate = None
        return camera

    def test_last_completed_capture_status_remains_valid_during_next_capture(self):
        frame = np.full((4, 6, 3), 127, dtype=np.uint8)
        picam = BlockingPicamera(frame)
        camera = self.make_camera(picam)
        result = {}

        worker = threading.Thread(
            target=lambda: result.setdefault(
                "frames", camera.capture_frame(with_resize=False)
            )
        )
        worker.start()
        try:
            self.assertTrue(picam.started.wait(1.0))
            # The prior capture is still the latest completed capture. A health
            # poll must not interpret this in-flight frame as a failed capture.
            self.assertTrue(camera.last_capture_valid)
            self.assertEqual(camera.last_capture_at, 1.0)
        finally:
            picam.release.set()
            worker.join(timeout=1.0)

        self.assertFalse(worker.is_alive())
        self.assertTrue(camera.last_capture_valid)
        self.assertEqual(camera.frame_sequence, 8)
        np.testing.assert_array_equal(result["frames"][0], frame)

    def test_capture_read_stage_is_recorded_when_performance_is_enabled(self):
        class ImmediatePicamera:
            def capture_array(self):
                return np.full((4, 6, 3), 127, dtype=np.uint8)

        metrics = Mock()
        camera = self.make_camera(ImmediatePicamera())
        camera.config.PERFORMANCE = True
        camera.config.runtime_metrics = metrics

        frames = camera.capture_frame(with_resize=False)

        self.assertIsNotNone(frames[0])
        stage_names = [
            call.args[0] for call in metrics.record_stage.call_args_list
        ]
        self.assertIn("camera_read", stage_names)
        self.assertIn("camera_undistort", stage_names)

    def test_camera_fps_uses_read_timestamp_before_postprocessing(self):
        frame = np.full((4, 6, 3), 127, dtype=np.uint8)

        class ImmediatePicamera:
            def capture_array(self):
                return frame

        camera = self.make_camera(ImmediatePicamera())
        clock_values = iter((0.00, 0.01, 0.03, 0.05, 0.06, 0.11))
        with patch("vision.camera.time.monotonic", side_effect=lambda: next(clock_values)):
            camera.capture_frame(with_resize=False)
            camera.capture_frame(with_resize=False)

        # The read-completion timestamps are 50 ms apart although post-processing
        # completes 80 ms after the first capture call started.
        self.assertAlmostEqual(camera.measured_frame_rate, 20.0)
        self.assertAlmostEqual(camera.last_capture_at, 0.06)

    def test_failed_completed_capture_updates_last_capture_status(self):
        class EmptyPicamera:
            def capture_array(self):
                return None

        camera = self.make_camera(EmptyPicamera())
        with self.assertLogs("vision.camera", level="WARNING"):
            frames = camera.capture_frame(with_resize=False)

        self.assertEqual(frames, (None, None))
        self.assertFalse(camera.last_capture_valid)
        self.assertEqual(camera.frame_sequence, 8)


if __name__ == "__main__":
    unittest.main()
