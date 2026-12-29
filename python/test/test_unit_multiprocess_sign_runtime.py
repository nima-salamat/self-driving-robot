import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from modes.city import city as city_module
from modes.race import race as race_module
from utils.parser import parse_args
from utils.runtime_execution import RuntimeExecutionConfig


class MultiprocessSignCadenceTests(unittest.TestCase):
    def _robot(self, module):
        robot = module.Robot.__new__(module.Robot)
        robot.metrics = None
        robot.sign_detector = Mock()
        robot.sign_detector.latest.return_value = None
        robot.read_sign_counter = 0
        robot.last_sign_result_id = 0
        robot.last_sign_observation_fresh = False
        robot.last_sign_observation_at = None
        robot.last_tag = None
        robot.stop_hold = SimpleNamespace(active=False)
        robot.stop_hold_detector_kind = None
        robot._observe_stop_result = Mock()
        return robot

    def _assert_process_backend_obeys_frame_cadence(self, module, config, race=False):
        robot = self._robot(module)
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        patches = [
            patch.object(config, "MULTIPROCESS_SIGN_DETECTOR", True, create=True),
            patch.object(config, "WITH_SIGN", True),
            patch.object(config, "WITH_APRILTAG", False),
            patch.object(config, "READ_SIGN_THRESHOLD", 100),
            patch.object(config, "ST_TOP_ROI", 0.0),
            patch.object(config, "ST_BOTTOM_ROI", 1.0),
            patch.object(config, "ST_LEFT_ROI", 0.0),
            patch.object(config, "ST_RIGHT_ROI", 1.0),
        ]
        if race:
            patches.append(patch.object(config, "SIGN_RESULT_MAX_AGE", 0.75, create=True))
        entered = []
        try:
            for p in patches:
                entered.append(p)
                p.start()
            for _ in range(99):
                module.Robot.handle_read_sign_or_tag(robot, frame, None)
            robot.sign_detector.submit.assert_not_called()

            module.Robot.handle_read_sign_or_tag(robot, frame, None)
        finally:
            for p in reversed(entered):
                p.stop()

        robot.sign_detector.submit.assert_called_once()
        submitted_frame = robot.sign_detector.submit.call_args.args[0]
        self.assertEqual(submitted_frame.shape, frame.shape)
        self.assertEqual(robot.read_sign_counter, 0)

    def test_city_multiprocess_signs_obey_read_sign_threshold_in_frames(self):
        self._assert_process_backend_obeys_frame_cadence(
            city_module, city_module.config_city
        )

    def test_process_pool_cli_selects_city_process_sign_backend(self):
        options = RuntimeExecutionConfig().with_cli_args(
            parse_args(["--mode", "city", "--process-pool"])
        )
        self.assertEqual(options.sign_backend, "process")
        self.assertEqual(options.camera_backend, "process")

    def test_city_process_backend_uses_frame_cadence_not_seconds(self):
        robot = self._robot(city_module)
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        patches = [
            patch.object(city_module.config_city, "MULTIPROCESS_SIGN_DETECTOR", True, create=True),
            patch.object(city_module.config_city, "WITH_SIGN", True),
            patch.object(city_module.config_city, "WITH_APRILTAG", False),
            patch.object(city_module.config_city, "READ_SIGN_THRESHOLD", 3),
            # A stale/legacy seconds setting must not affect frame cadence.
            patch.object(city_module.config_city, "MULTIPROCESS_SIGN_MIN_INTERVAL_S", 0.25, create=True),
            patch.object(city_module.config_city, "ST_TOP_ROI", 0.0),
            patch.object(city_module.config_city, "ST_BOTTOM_ROI", 1.0),
            patch.object(city_module.config_city, "ST_LEFT_ROI", 0.0),
            patch.object(city_module.config_city, "ST_RIGHT_ROI", 1.0),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

        with patch.object(city_module.time, "monotonic", return_value=100.0):
            robot.handle_read_sign_or_tag(frame, None)
            robot.handle_read_sign_or_tag(frame, None)
        robot.sign_detector.submit.assert_not_called()

        with patch.object(city_module.time, "monotonic", return_value=100.01):
            robot.handle_read_sign_or_tag(frame, None)
        robot.sign_detector.submit.assert_called_once()

        # Exactly three additional control-loop frames cause one more request,
        # regardless of how little wall-clock time has elapsed.
        with patch.object(city_module.time, "monotonic", return_value=100.02):
            robot.handle_read_sign_or_tag(frame, None)
            robot.handle_read_sign_or_tag(frame, None)
        robot.sign_detector.submit.assert_called_once()
        with patch.object(city_module.time, "monotonic", return_value=100.03):
            robot.handle_read_sign_or_tag(frame, None)
        self.assertEqual(robot.sign_detector.submit.call_count, 2)

    def test_city_force_check_bypasses_frame_cadence(self):
        robot = self._robot(city_module)
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        patches = [
            patch.object(city_module.config_city, "MULTIPROCESS_SIGN_DETECTOR", True, create=True),
            patch.object(city_module.config_city, "WITH_SIGN", True),
            patch.object(city_module.config_city, "WITH_APRILTAG", False),
            patch.object(city_module.config_city, "READ_SIGN_THRESHOLD", 100),
            patch.object(city_module.config_city, "ST_TOP_ROI", 0.0),
            patch.object(city_module.config_city, "ST_BOTTOM_ROI", 1.0),
            patch.object(city_module.config_city, "ST_LEFT_ROI", 0.0),
            patch.object(city_module.config_city, "ST_RIGHT_ROI", 1.0),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

        with patch.object(city_module.time, "monotonic", return_value=101.0):
            robot.handle_read_sign_or_tag(frame, None)
        robot.sign_detector.submit.assert_not_called()
        with patch.object(city_module.time, "monotonic", return_value=101.1):
            robot.handle_read_sign_or_tag(frame, None, force_check=True)
        robot.sign_detector.submit.assert_called_once()

    def test_race_multiprocess_signs_obey_read_sign_threshold_in_frames(self):
        self._assert_process_backend_obeys_frame_cadence(
            race_module, race_module.config_race, race=True
        )


if __name__ == "__main__":
    unittest.main()
