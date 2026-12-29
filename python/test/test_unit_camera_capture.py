import threading
import unittest
from unittest.mock import Mock, patch
from collections import deque
from types import SimpleNamespace
from pathlib import Path
import sys

import numpy as np
import cv2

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


class OpenCvCameraOpenOptionsTests(unittest.TestCase):
    def make_camera(self):
        camera = Camera.__new__(Camera)
        camera.config = SimpleNamespace(CAMERA_FPS=60.0)
        camera.usbcam_addr = 2
        camera.width = 640
        camera.height = 480
        camera.camera_backend_preference = "dshow"
        camera.camera_fourcc = "MJPG"
        camera.opencv_backend_name = None
        camera._opencv_open_params_used = False
        return camera

    def test_capture_mode_is_requested_during_video_capture_open(self):
        camera = self.make_camera()
        capture = Mock()
        capture.isOpened.return_value = True
        with patch("vision.camera.cv2.VideoCapture", return_value=capture) as opener:
            result = camera._open_opencv_capture()
        self.assertIs(result, capture)
        self.assertTrue(camera._opencv_open_params_used)
        args = opener.call_args.args
        self.assertEqual(args[:2], (2, cv2.CAP_DSHOW))
        params = args[2]
        requested = {params[i]: params[i + 1] for i in range(0, len(params), 2)}
        self.assertEqual(requested[cv2.CAP_PROP_FOURCC], cv2.VideoWriter_fourcc(*"MJPG"))
        self.assertEqual(requested[cv2.CAP_PROP_FRAME_WIDTH], 640)
        self.assertEqual(requested[cv2.CAP_PROP_FRAME_HEIGHT], 480)
        self.assertEqual(requested[cv2.CAP_PROP_FPS], 60)

    def test_unsupported_open_parameter_overload_falls_back_to_legacy_open(self):
        camera = self.make_camera()
        capture = Mock()
        capture.isOpened.return_value = True
        calls = []
        def open_capture(*args):
            calls.append(args)
            if len(args) == 3:
                raise TypeError("open parameters are unsupported by this binding")
            return capture
        with patch("vision.camera.cv2.VideoCapture", side_effect=open_capture):
            result = camera._open_opencv_capture()
        self.assertIs(result, capture)
        self.assertEqual([len(args) for args in calls], [3, 2])
        self.assertFalse(camera._opencv_open_params_used)

    def test_successful_open_parameters_are_not_overwritten_after_open(self):
        camera = self.make_camera()
        class FakeCapture:
            def __init__(self):
                self.set_calls = []
                self.properties = {
                    cv2.CAP_PROP_FRAME_WIDTH: 640.0,
                    cv2.CAP_PROP_FRAME_HEIGHT: 480.0,
                    cv2.CAP_PROP_FPS: 60.0,
                    cv2.CAP_PROP_FOURCC: float(cv2.VideoWriter_fourcc(*"MJPG")),
                    cv2.CAP_PROP_BUFFERSIZE: 1.0,
                }
            def isOpened(self): return True
            def set(self, property_id, value):
                self.set_calls.append((property_id, value)); return True
            def read(self): return True, np.zeros((480, 640, 3), dtype=np.uint8)
            def get(self, property_id): return self.properties.get(property_id, 0.0)
            def getBackendName(self): return "DSHOW"
            def release(self): return None
        capture = FakeCapture()
        camera.config = SimpleNamespace(CAMERA_FPS=60.0, PERFORMANCE=False)
        camera.mode = "webcam"
        camera.allow_picam_fallback = False
        camera.cap = capture
        camera.camera_initialized = False
        camera.pi_mode = False
        camera._opencv_open_params_used = True
        camera.setup_camera()
        self.assertEqual(capture.set_calls, [(cv2.CAP_PROP_BUFFERSIZE, 1)])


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
