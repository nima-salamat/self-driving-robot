import unittest
from unittest.mock import Mock, patch

from modes.city import city as city_module


class CityFpsReportingTests(unittest.TestCase):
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

    def test_fps_counter_is_quiet_when_disabled(self):
        robot = city_module.Robot.__new__(city_module.Robot)
        robot.fps = Mock()

        with patch.object(city_module.config_city, "SHOW_FPS", False):
            robot._print_fps_if_enabled()

        robot.fps.print_every_second.assert_not_called()


if __name__ == "__main__":
    unittest.main()
