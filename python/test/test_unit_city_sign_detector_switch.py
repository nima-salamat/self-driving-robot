import sys
import threading
import unittest

import numpy as np
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, "python")

from modes.city import city as city_module


class FakeSignWorker:
    def __init__(self, name):
        self.name = name
        self.closed = False

    def close(self):
        self.closed = True
        return True

    def submit(self, *_args, **_kwargs):
        return 1

    def latest(self, **_kwargs):
        return None


class FakeSignClient:
    def __init__(self):
        self.cancelled = []
        self.reopen_count = 0

    def cancel_pending(self, reason):
        self.cancelled.append(reason)

    def reopen(self):
        self.reopen_count += 1


class FakePipeline:
    def __init__(self, client):
        self.closed = False
        self.sign_client = client
        self.worker = None

    def attach_sign_worker(self, worker):
        self.worker = worker


class CitySignDetectorSwitchTests(unittest.TestCase):
    def make_robot(self, old_worker, *, pipeline=None):
        robot = city_module.Robot.__new__(city_module.Robot)
        robot._sign_worker_lock = threading.RLock()
        robot._sign_reconfigure_lock = threading.Lock()
        robot._sign_worker_method = "yolo"
        robot._sign_worker = old_worker
        robot.sign_detector = (
            pipeline.sign_client if pipeline is not None else old_worker
        )
        robot._perception_middleware = pipeline
        robot.last_sign_result_id = 24
        robot.read_sign_counter = 3
        robot._build_sign_detector_worker = Mock(
            return_value=FakeSignWorker("svm")
        )
        return robot

    def test_threaded_yolo_worker_uses_configured_cpu_budget(self):
        robot = city_module.Robot.__new__(city_module.Robot)
        detector = object()
        worker = FakeSignWorker("yolo-async")

        with patch.object(city_module.config_city, "MULTIPROCESS_SIGN_DETECTOR", False, create=True), patch.object(
            city_module.config_city, "YOLO_INTRA_OP_THREADS", 1, create=True
        ), patch.object(
            city_module, "YOLOTrafficSignDetector", return_value=detector
        ) as yolo_factory, patch.object(
            city_module, "AsyncSignDetector", return_value=worker
        ) as async_factory:
            result = robot._build_sign_detector_worker("yolo")

        yolo_factory.assert_called_once_with(intra_op_num_threads=1)
        async_factory.assert_called_once_with(detector)
        self.assertIs(result, worker)

    def test_expired_async_sign_result_clears_the_current_tag(self):
        robot = city_module.Robot.__new__(city_module.Robot)
        robot._sign_worker_lock = threading.RLock()
        robot._sign_worker = FakeSignWorker("yolo")
        robot.sign_detector = robot._sign_worker
        robot._perception_middleware = None
        robot.stop_hold = SimpleNamespace(active=False)
        robot.stop_hold_detector_kind = None
        robot.last_sign_observation_fresh = False
        robot.last_sign_observation_at = None
        robot.last_sign_result_id = 0
        robot.read_sign_counter = 0
        robot.last_tag = 3
        robot.metrics = None
        robot._observe_stop_result = Mock()

        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        with patch.object(city_module.config_city, "WITH_SIGN", True), patch.object(
            city_module.config_city, "WITH_APRILTAG", False
        ), patch.object(
            city_module.config_city, "MULTIPROCESS_SIGN_DETECTOR", False, create=True
        ), patch.object(
            city_module.config_city, "READ_SIGN_THRESHOLD", 40
        ), patch.object(
            city_module.config_city, "SIGN_RESULT_MAX_AGE", 0.75
        ):
            tag_id, stop_seen, _debug_frame, _coordinate = (
                robot.handle_read_sign_or_tag(frame, None)
            )

        self.assertIsNone(tag_id)
        self.assertFalse(stop_seen)
        self.assertIsNone(robot.last_tag)
        robot._observe_stop_result.assert_called_once_with(
            False,
            detector_kind=None,
        )

    def test_city_redraws_cached_roi_result_on_every_full_frame(self):
        robot = city_module.Robot.__new__(city_module.Robot)
        robot._sign_worker_lock = threading.RLock()
        robot._sign_worker = FakeSignWorker("yolo")
        robot.sign_detector = Mock()
        robot._perception_middleware = None
        robot.stop_hold = SimpleNamespace(active=False)
        robot.stop_hold_detector_kind = None
        robot.last_sign_observation_fresh = False
        robot.last_sign_observation_at = None
        robot.last_sign_result_id = 0
        robot.read_sign_counter = 0
        robot.last_tag = None
        robot.metrics = None
        robot._observe_stop_result = Mock()
        robot._trace_sign_decision_consumed = Mock()

        now = city_module.time.monotonic()
        result = {
            "coordinate": ((10, 20), (50, 60)),
            "sign_type": 3,
            "text": "TURN LEFT",
            "detections": [{
                "coordinate": ((10, 20), (50, 60)),
                "sign_type": 3,
                "text": "TURN LEFT",
            }],
            "candidate_diagnostics": [],
        }
        robot.sign_detector.latest.return_value = (
            1, result, now - 0.05, now, now - 0.05
        )
        robot.sign_detector.submit = Mock()
        frame = np.zeros((480, 640, 3), dtype=np.uint8)

        with patch.object(city_module.config_city, "WITH_SIGN", True), patch.object(
            city_module.config_city, "WITH_APRILTAG", False
        ), patch.object(
            city_module.config_city, "READ_SIGN_THRESHOLD", 100
        ), patch.object(
            city_module.config_city, "SIGN_RESULT_MAX_AGE", 0.75
        ), patch.object(
            city_module.config_city, "ST_LEFT_ROI", 0.10
        ), patch.object(
            city_module.config_city, "ST_TOP_ROI", 0.25
        ), patch.object(
            city_module.config_city, "ST_RIGHT_ROI", 1.0
        ), patch.object(
            city_module.config_city, "ST_BOTTOM_ROI", 1.0
        ), patch.object(
            city_module.config_city, "stream_ui_settings", {}, create=True
        ), patch.object(
            city_module, "draw_sign_result_overlay", wraps=city_module.draw_sign_result_overlay
        ) as draw_overlay:
            first = robot.handle_read_sign_or_tag(frame, frame.copy())
            second = robot.handle_read_sign_or_tag(frame, frame.copy())

        self.assertEqual(first[0], 3)
        self.assertEqual(first[3], [(74, 140), (114, 180)])
        self.assertIsNone(second[0])  # Same request is not consumed twice as a new decision.
        self.assertEqual(draw_overlay.call_count, 2)  # But it is rendered on both Stream frames.
        self.assertEqual(robot.last_tag, 3)
        robot.sign_detector.submit.assert_not_called()

    def test_hot_switch_replaces_worker_and_keeps_middleware_client_stable(self):
        old_worker = FakeSignWorker("yolo")
        client = FakeSignClient()
        pipeline = FakePipeline(client)
        robot = self.make_robot(old_worker, pipeline=pipeline)

        with patch.object(city_module.config_city, "WITH_SIGN", True), patch.object(
            city_module.config_city, "SIGN_DETECTOR_METHOD", "yolo"
        ), patch.object(city_module.config_city, "sign_detector", None, create=True):
            result = robot.set_sign_detector_method("svm")
            self.assertEqual(city_module.config_city.SIGN_DETECTOR_METHOD, "svm")

        self.assertEqual(result, {"method": "svm", "changed": True, "active": True})
        self.assertIs(robot.sign_detector, client)
        self.assertIs(pipeline.worker, robot._sign_worker)
        self.assertEqual(robot._sign_worker.name, "svm")
        self.assertTrue(old_worker.closed)
        self.assertEqual(len(client.cancelled), 1)
        self.assertEqual(client.reopen_count, 1)
        self.assertEqual(robot.last_sign_result_id, 0)
        self.assertEqual(robot.read_sign_counter, 0)

    def test_method_change_is_saved_without_loading_a_disabled_detector(self):
        old_worker = None
        robot = self.make_robot(old_worker)

        with patch.object(city_module.config_city, "WITH_SIGN", False), patch.object(
            city_module.config_city, "SIGN_DETECTOR_METHOD", "yolo"
        ), patch.object(city_module.config_city, "sign_detector", None, create=True):
            result = robot.set_sign_detector_method("svm")
            self.assertEqual(city_module.config_city.SIGN_DETECTOR_METHOD, "svm")

        self.assertEqual(result, {"method": "svm", "changed": True, "active": False})
        robot._build_sign_detector_worker.assert_not_called()

    def test_invalid_method_does_not_replace_active_worker(self):
        old_worker = FakeSignWorker("yolo")
        robot = self.make_robot(old_worker)

        with patch.object(city_module.config_city, "WITH_SIGN", True), patch.object(
            city_module.config_city, "SIGN_DETECTOR_METHOD", "yolo"
        ):
            with self.assertRaises(ValueError):
                robot.set_sign_detector_method("ssd")

        self.assertIs(robot._sign_worker, old_worker)
        self.assertFalse(old_worker.closed)
        robot._build_sign_detector_worker.assert_not_called()


if __name__ == "__main__":
    unittest.main()
