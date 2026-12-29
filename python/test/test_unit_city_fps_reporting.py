import unittest
from unittest.mock import Mock, patch

from utils.fps import FPS
from modes.city import city as city_module


class CityFpsReportingTests(unittest.TestCase):
    def test_fps_start_resets_previous_run_counters(self):
        fps = FPS()
        fps._num_frames = 99
        fps.avg_fps = 98.0
        fps.instant_fps = 97.0
        fps.second_fps = 96.0
        fps._sec_frames = 95
        fps._last_performance_log = 12.0

        with patch("utils.fps.time.monotonic", return_value=42.0):
            fps.start()

        self.assertEqual(fps._num_frames, 0)
        self.assertEqual(fps.avg_fps, 0.0)
        self.assertEqual(fps.instant_fps, 0.0)
        self.assertEqual(fps.second_fps, 0.0)
        self.assertEqual(fps._sec_frames, 0)
        self.assertIsNone(fps._last_period_time)
        self.assertIsNone(fps._last_performance_log)
        self.assertEqual(fps._start_time, 42.0)
        self.assertEqual(fps._last_print, 42.0)

    def test_fps_counter_still_prints_when_run_level_is_stop(self):
        robot = city_module.Robot.__new__(city_module.Robot)
        robot.fps = Mock()
        robot.fps.instant_fps = 0.0
        robot.fps.second_fps = 0.0
        robot.fps.avg_fps = 12.5

        with (
            patch.object(city_module.config_city, "SHOW_FPS", True),
            patch.object(city_module.config_city, "RUN_LVL", "STOP"),
        ):
            robot._print_fps_if_enabled()

        robot.fps.print_every_second.assert_called_once_with(
            0.0, "|", 0.0, "|", 12.5
        )

    def test_firmware_latch_keeps_motion_inhibited_and_diagnostics_alive(self):
        robot = city_module.Robot.__new__(city_module.Robot)
        robot.control = Mock()
        robot.control.firmware_safety_faults.return_value = ["direct_motor_start"]
        robot._set_mode_runtime_fault = Mock()
        robot._maintain_perception_safety_stop = Mock(return_value=True)
        robot.handle_debug_stream = Mock()

        with (
            patch.object(city_module.config_city, "STREAM", True),
            patch.object(city_module.config_city, "DEBUG", False),
        ):
            handled = robot._hold_for_latched_firmware_fault(
                {"lane_type": "both"}, object(), 95, False, ""
            )

        self.assertTrue(handled)
        robot._set_mode_runtime_fault.assert_called_once()
        self.assertEqual(
            robot._set_mode_runtime_fault.call_args.args[0],
            "firmware_safety_latch",
        )
        self.assertTrue(robot._set_mode_runtime_fault.call_args.args[1])
        robot._maintain_perception_safety_stop.assert_called_once()
        robot.handle_debug_stream.assert_called_once()
        self.assertIn(
            "FIRMWARE SAFETY FAULT",
            robot.handle_debug_stream.call_args.args[4],
        )

    def test_no_firmware_latch_falls_back_to_actuator_failure_handling(self):
        robot = city_module.Robot.__new__(city_module.Robot)
        robot.control = Mock()
        robot.control.firmware_safety_faults.return_value = []
        robot._set_mode_runtime_fault = Mock()
        robot._maintain_perception_safety_stop = Mock()
        robot.handle_debug_stream = Mock()

        handled = robot._hold_for_latched_firmware_fault(
            {"lane_type": "both"}, object(), 95, False, ""
        )

        self.assertFalse(handled)
        robot._set_mode_runtime_fault.assert_not_called()
        robot._maintain_perception_safety_stop.assert_not_called()

    def test_fps_counter_is_quiet_when_disabled(self):
        robot = city_module.Robot.__new__(city_module.Robot)
        robot.fps = Mock()

        with patch.object(city_module.config_city, "SHOW_FPS", False):
            robot._print_fps_if_enabled()

        robot.fps.print_every_second.assert_not_called()


if __name__ == "__main__":
    unittest.main()
