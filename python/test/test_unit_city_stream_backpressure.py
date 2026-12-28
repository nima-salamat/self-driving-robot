import queue
import time
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from modes.city import city as city_module


class CityStreamBackpressureTests(unittest.TestCase):
    def _robot(self):
        robot = city_module.Robot.__new__(city_module.Robot)
        robot.output = SimpleNamespace(is_recording=lambda: False)
        robot.control = SimpleNamespace(last_angle=95)
        robot.fps = SimpleNamespace(second_fps=18.0)
        robot.camera = SimpleNamespace(measured_frame_rate=22.0)
        robot._stream_render_thread = SimpleNamespace(is_alive=lambda: True)
        robot._stream_render_queue = queue.Queue(maxsize=1)
        robot._stream_render_next_at = 0.0
        return robot

    def _config_patches(self, *, viewer_at=None):
        config = city_module.config_city
        stack = ExitStack()
        stack.enter_context(patch.object(config, "STREAM", True))
        stack.enter_context(patch.object(config, "DEBUG", False))
        stack.enter_context(patch.object(config, "RECORD_VIDEO", False))
        stack.enter_context(patch.object(config, "TAKE_PICTURE", False))
        stack.enter_context(patch.object(config, "STREAM_PREVIEW_FPS", 4.0))
        stack.enter_context(patch.object(config, "STREAM_VIEWER_IDLE_TIMEOUT_S", 2.5))
        stack.enter_context(
            patch.object(
                config,
                "stream_last_viewer_request_at",
                viewer_at,
                create=True,
            )
        )
        return stack

    def test_preview_is_not_rendered_when_no_browser_is_requesting_frames(self):
        robot = self._robot()
        frame = np.zeros((48, 64, 3), dtype=np.uint8)
        robot._render_debug_stream = Mock()

        with self._config_patches(viewer_at=None):
            robot.handle_debug_stream(
                {"debug": {"combined": frame}}, frame, 95, False, "running", ""
            )

        self.assertTrue(robot._stream_render_queue.empty())
        robot._render_debug_stream.assert_not_called()

    def test_active_viewer_receives_a_copied_frame_via_the_bounded_queue(self):
        robot = self._robot()
        frame = np.zeros((48, 64, 3), dtype=np.uint8)
        result = {"error": 2.0, "lane_type": "both", "debug": {"combined": frame}}

        with self._config_patches(viewer_at=time.monotonic()):
            robot.handle_debug_stream(result, frame, 95, False, "running", "")

        self.assertEqual(robot._stream_render_queue.qsize(), 1)
        payload = robot._stream_render_queue.get_nowait()
        self.assertIsNot(payload[0]["debug"]["combined"], frame)
        np.testing.assert_array_equal(payload[0]["debug"]["combined"], frame)
        self.assertEqual(payload[0]["lane_type"], "both")

    def test_auxiliary_detector_debug_frame_is_forwarded_to_stream_snapshot(self):
        robot = self._robot()
        lane_frame = np.zeros((48, 64, 3), dtype=np.uint8)
        sign_debug_frame = np.full((48, 64, 3), 127, dtype=np.uint8)
        draw_data = {"kind": "classical", "marker": "lane-geometry"}
        result = {
            "error": 2.0,
            "lane_type": "both",
            "debug": {"combined": lane_frame, "draw_data": draw_data},
        }

        self.assertTrue(
            robot._attach_auxiliary_debug_frame(result, sign_debug_frame)
        )
        self.assertIs(result["debug"]["draw_data"], draw_data)

        with self._config_patches(viewer_at=time.monotonic()):
            robot.handle_debug_stream(
                result, lane_frame, 95, False, "running", "STOP"
            )

        payload = robot._stream_render_queue.get_nowait()
        rendered_source = payload[0]["debug"]["combined"]
        self.assertIsNot(rendered_source, sign_debug_frame)
        np.testing.assert_array_equal(rendered_source, sign_debug_frame)
        self.assertIs(payload[0]["debug"]["draw_data"], draw_data)

    def test_expired_viewer_is_treated_as_disconnected(self):
        with self._config_patches(viewer_at=10.0):
            with patch.object(city_module.time, "monotonic", return_value=20.0):
                self.assertFalse(city_module.Robot._stream_viewer_is_active())

    def test_missing_async_renderer_never_falls_back_to_control_thread(self):
        robot = self._robot()
        robot._stream_render_thread = None
        robot._render_debug_stream = Mock()
        frame = np.zeros((48, 64, 3), dtype=np.uint8)

        with self._config_patches(viewer_at=time.monotonic()):
            robot.handle_debug_stream(
                {"debug": {"combined": frame}}, frame, 95, False, "running", ""
            )

        robot._render_debug_stream.assert_not_called()


if __name__ == "__main__":
    unittest.main()
