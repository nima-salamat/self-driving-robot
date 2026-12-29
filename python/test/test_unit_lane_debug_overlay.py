import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

PYTHON_ROOT = Path(__file__).resolve().parents[1]
if str(PYTHON_ROOT) not in sys.path:
    sys.path.insert(0, str(PYTHON_ROOT))

from visualization.lane_debug_overlay import (
    MAX_DEBUG_SEGMENTS_PER_REGION,
    _draw_segment_list,
    render_lane_debug_overlay,
    resolve_visual_steering_angle,
    normalize_display_frame,
    roi_color_bgr,
    steering_marker_x,
)


class LaneDebugOverlayTests(unittest.TestCase):
    def setUp(self):
        self.config = SimpleNamespace(
            OLD_METHOD=False,
            USE_PID=True,
            SERVO_CENTER=95,
            MIN_SERVO_ANGLE=55,
            MAX_SERVO_ANGLE=125,
            SERVO_DIRECTION="ltr",
        )

    def test_non_legacy_system_uses_last_applied_controller_angle(self):
        self.assertEqual(resolve_visual_steering_angle(self.config, 108, 91), 108)

    def test_non_legacy_without_known_controller_angle_does_not_fabricate_one(self):
        self.assertIsNone(resolve_visual_steering_angle(self.config, None, 91))

    def test_legacy_system_still_shows_only_the_applied_controller_angle(self):
        self.config.OLD_METHOD = True
        self.assertEqual(resolve_visual_steering_angle(self.config, 108, 91), 108)
        self.assertIsNone(resolve_visual_steering_angle(self.config, None, 91))

    def test_marker_follows_physical_servo_direction(self):
        width = 640
        center_x = width // 2
        self.config.SERVO_DIRECTION = "ltr"
        self.assertGreater(steering_marker_x(width, self.config, 105), center_x)
        self.assertLess(steering_marker_x(width, self.config, 85), center_x)

        self.config.SERVO_DIRECTION = "rtl"
        self.assertLess(steering_marker_x(width, self.config, 105), center_x)
        self.assertGreater(steering_marker_x(width, self.config, 85), center_x)

    def test_marker_stays_on_the_inset_rail_for_a_neutralish_90_degree_angle(self):
        marker = steering_marker_x(640, self.config, 90)
        self.assertGreater(marker, 640 * 0.28)
        self.assertLess(marker, 640 * 0.72)

    def test_roi_colors_follow_stream_palette_and_convert_rgb_to_bgr(self):
        self.config.stream_ui_settings = {
            "colors": {"RL": "#123456", "LL": "#abcdef", "CW": "#ffd27b"}
        }
        self.assertEqual(roi_color_bgr(self.config, "RL"), (0x56, 0x34, 0x12))
        self.assertEqual(roi_color_bgr(self.config, "LL"), (0xef, 0xcd, 0xab))
        self.assertEqual(roi_color_bgr(self.config, "CW"), (0x7b, 0xd2, 0xff))

    def test_display_frame_is_normalized_to_camera_preview_dimensions(self):
        config = SimpleNamespace(camera=SimpleNamespace(resize_width=160, resize_height=120))
        raw = np.zeros((480, 640, 3), dtype=np.uint8)
        normalized = normalize_display_frame(raw, config)
        self.assertEqual(normalized.shape, (120, 160, 3))

    def test_display_frame_is_not_resized_twice_when_already_normalized(self):
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        config = SimpleNamespace(camera=SimpleNamespace(resize_width=160, resize_height=120))
        self.assertIs(normalize_display_frame(frame, config), frame)

    def test_segment_renderer_samples_large_hough_sets_to_a_fixed_budget(self):
        from unittest.mock import patch

        canvas = np.zeros((120, 160, 3), dtype=np.uint8)
        segments = [
            np.array([index % 140, 5, (index % 140) + 10, 100], dtype=np.int32)
            for index in range(5000)
        ]
        with patch("visualization.lane_debug_overlay.cv2.line") as draw_line:
            _draw_segment_list(
                canvas, segments, (0, 0), 1.0, 1.0, (255, 255, 255), 1
            )
        self.assertEqual(draw_line.call_count, MAX_DEBUG_SEGMENTS_PER_REGION)

    def test_renderer_returns_annotated_copy_and_preserves_source(self):
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        original = frame.copy()

        rendered = render_lane_debug_overlay(
            frame,
            {"kind": "classical"},
            self.config,
            steering_angle=105,
        )

        self.assertIsNot(rendered, frame)
        self.assertEqual(rendered.shape, frame.shape)
        np.testing.assert_array_equal(frame, original)
        self.assertGreater(np.count_nonzero(rendered), 0)

    def test_classical_overlay_handles_missing_left_and_right_candidates(self):
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        draw_data = {
            "kind": "classical",
            "frame_width": 160,
            "frame_height": 120,
            "roi_bounds": {
                "RL": (90, 30, 150, 110),
                "LL": (10, 30, 70, 110),
                "CW": (20, 70, 140, 118),
            },
            "line_offsets": {"RL": (90, 30), "LL": (10, 30), "CW": (20, 70)},
            "lines": {
                "RL": None,
                "LL": np.empty((0, 1, 4), dtype=np.int32),
                "CW": None,
            },
            "midpoints": {"RL": None, "LL": None},
            "frame_center_x": 80.0,
            "lane_center_offset_px": 80.0,
        }

        rendered = render_lane_debug_overlay(
            frame, draw_data, self.config, steering_angle=None
        )

        self.assertEqual(rendered.shape, frame.shape)
        self.assertGreater(np.count_nonzero(rendered), 0)

    def test_classical_overlay_rectangles_detected_crosswalk_and_labels_color(self):
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        draw_data = {
            "kind": "classical",
            "frame_width": 160,
            "frame_height": 120,
            "roi_bounds": {"CW": (20, 35, 140, 115)},
            "crosswalk_geometry": {
                "bbox": [55, 48, 105, 102], "color": "WHITE",
            },
            "line_offsets": {"CW": (20, 35)},
            "lines": {"CW": None},
        }
        from unittest.mock import patch
        with patch("visualization.lane_debug_overlay.cv2.rectangle") as rectangle, patch(
            "visualization.lane_debug_overlay.cv2.circle"
        ) as circle, patch("visualization.lane_debug_overlay.cv2.putText") as put_text:
            render_lane_debug_overlay(frame, draw_data, self.config, steering_angle=None)

        self.assertTrue(any(call.args[1] == (55, 48) and call.args[2] == (105, 102) for call in rectangle.call_args_list))
        self.assertFalse(circle.call_args_list)
        self.assertTrue(any("CROSSWALK · WHITE" in call.args[1] for call in put_text.call_args_list))

    def test_classical_overlay_skips_malformed_candidate_instead_of_crashing(self):
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        draw_data = {
            "kind": "classical",
            "frame_width": 160,
            "frame_height": 120,
            "roi_bounds": {
                "RL": (90, 30, 150, 110),
                "LL": (10, 30, 70, 110),
            },
            "line_offsets": {"RL": (90, 30), "LL": (10, 30)},
            "lines": {
                "RL": [np.array([10, 20, 30], dtype=np.int32)],
                "LL": [np.array([10, 20, 30, 40], dtype=np.int32)],
            },
            "midpoints": {"RL": None, "LL": None},
            "frame_center_x": 80.0,
            "lane_center_offset_px": 0.0,
        }

        rendered = render_lane_debug_overlay(
            frame, draw_data, self.config, steering_angle=None
        )

        self.assertEqual(rendered.shape, frame.shape)

    def test_servo_guide_can_be_disabled_by_stream_settings(self):
        from unittest.mock import patch

        self.config.stream_ui_settings = {"frame_overlay": {"servo_guide": False}}
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        with patch("visualization.lane_debug_overlay.cv2.putText") as put_text:
            render_lane_debug_overlay(frame, {}, self.config, steering_angle=103)
        put_text.assert_not_called()

    def test_servo_guide_uses_the_configured_center_not_the_default(self):
        from unittest.mock import patch

        self.config.SERVO_CENTER = 103
        self.config.stream_ui_settings = {"frame_overlay": {"servo_guide": True}}
        frame = np.zeros((120, 320, 3), dtype=np.uint8)
        with patch("visualization.lane_debug_overlay.cv2.putText") as put_text:
            render_lane_debug_overlay(frame, {}, self.config, steering_angle=103)
        self.assertTrue(put_text.called)
        self.assertIn("CENTER", put_text.call_args.args[1])
        self.assertIn("Applied 103", put_text.call_args.args[1])
        self.assertIn("Center 103", put_text.call_args.args[1])

    def test_candidate_labels_can_be_disabled(self):
        from unittest.mock import patch

        self.config.stream_ui_settings = {
            "frame_overlay": {"candidate_labels": False, "servo_guide": False}
        }
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        draw_data = {
            "kind": "classical",
            "frame_width": 160,
            "frame_height": 120,
            "roi_bounds": {"RL": (90, 30, 150, 110), "LL": (10, 30, 70, 110)},
        }
        with patch("visualization.lane_debug_overlay.cv2.putText") as put_text:
            render_lane_debug_overlay(frame, draw_data, self.config, steering_angle=None)
        labels = [call.args[1] for call in put_text.call_args_list]
        self.assertNotIn("Candidate:", labels)

    def test_detector_summary_text_is_no_longer_hardcoded_in_graphic_overlay(self):
        from unittest.mock import patch

        self.config.stream_ui_settings = {"frame_overlay": {"servo_guide": False}}
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        for kind in ("blsf", "classical"):
            with self.subTest(kind=kind):
                draw_data = {
                    "kind": kind,
                    "frame_width": 160,
                    "frame_height": 120,
                    "lane_type": "both",
                    "lane_error": 3.5,
                    "crosswalk": True,
                }
                with patch("visualization.lane_debug_overlay.cv2.putText") as put_text:
                    render_lane_debug_overlay(frame, draw_data, self.config, steering_angle=None)
                labels = [call.args[1] for call in put_text.call_args_list]
                self.assertFalse(any("BLSF-BETA" in str(label) for label in labels))
                self.assertFalse(any("crosswalk:" in str(label) for label in labels))

    def test_lane_tracking_overlay_marks_observed_and_inferred_boundaries(self):
        from unittest.mock import patch

        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        draw_data = {
            "kind": "classical",
            "frame_width": 160,
            "frame_height": 120,
            "roi_bounds": {
                "RL": (90, 30, 150, 110),
                "LL": (10, 30, 70, 110),
            },
            "line_offsets": {"RL": (90, 30), "LL": (10, 30)},
            "lines": {"RL": None, "LL": None},
            "midpoints": {"RL": None, "LL": None},
            "lane_center_offset_px": 4.0,
            "lane_tracking": {
                "enabled": True,
                "state": "SINGLE_SIDE_RIGHT",
                "y_ref_px": 70.0,
                "lane_center_px": 80.0,
                "lane_width_px": 60.0,
                "left": {
                    "status": "LOST · INFERRED",
                    "observed": False,
                    "inferred": True,
                    "track_id": 1,
                    "missed_frames": 7,
                    "predicted_line": [35.0, 30.0, 38.0, 110.0],
                },
                "right": {
                    "status": "DETECTED",
                    "observed": True,
                    "inferred": False,
                    "track_id": 2,
                    "missed_frames": 0,
                    "line": [100.0, 30.0, 104.0, 110.0],
                },
            },
        }

        with patch("visualization.lane_debug_overlay.cv2.putText") as put_text:
            render_lane_debug_overlay(frame, draw_data, self.config, steering_angle=None)

        labels = [str(call.args[1]) for call in put_text.call_args_list]
        self.assertTrue(any("LEFT INFERRED 7f" in label for label in labels))
        self.assertTrue(any("RIGHT DETECTED #2" in label for label in labels))
        self.assertTrue(any("LANE TRACK: SINGLE_SIDE_RIGHT" in label for label in labels))

    def test_lane_tracking_overlay_keeps_recent_dropout_as_track_hold(self):
        from unittest.mock import patch

        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        draw_data = {
            "kind": "classical",
            "frame_width": 160,
            "frame_height": 120,
            "roi_bounds": {"LL": (10, 30, 70, 110), "RL": (90, 30, 150, 110)},
            "configured_roi_bounds": {"LL": (10, 30, 70, 110), "RL": (90, 30, 150, 110)},
            "lane_tracking": {
                "enabled": True,
                "state": "SINGLE_SIDE_RIGHT",
                "y_ref_px": 70.0,
                "left": {
                    "status": "COASTING",
                    "observed": False,
                    "coasting": True,
                    "inferred": False,
                    "missed_frames": 1,
                    "predicted_line": [32.0, 30.0, 36.0, 110.0],
                    "raw_hough_count": 4,
                    "candidate_count": 1,
                    "ranked_count": 1,
                },
                "right": {
                    "status": "DETECTED",
                    "observed": True,
                    "inferred": False,
                    "missed_frames": 0,
                    "line": [100.0, 30.0, 104.0, 110.0],
                    "raw_hough_count": 3,
                    "candidate_count": 1,
                    "ranked_count": 1,
                },
            },
        }
        with patch("visualization.lane_debug_overlay.cv2.putText") as put_text:
            render_lane_debug_overlay(frame, draw_data, self.config, steering_angle=None)
        labels = [str(call.args[1]) for call in put_text.call_args_list]
        self.assertTrue(any("LEFT TRACK HOLD 1f" in label for label in labels))
        self.assertTrue(any("H4/C1/T1" in label for label in labels))
        self.assertTrue(any("RIGHT DETECTED" in label for label in labels))

    def test_renderer_handles_missing_frame(self):
        self.assertIsNone(render_lane_debug_overlay(None, {}, self.config, 95))


if __name__ == "__main__":
    unittest.main()
