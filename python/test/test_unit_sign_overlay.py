import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

PYTHON_ROOT = Path(__file__).resolve().parents[1]
if str(PYTHON_ROOT) not in sys.path:
    sys.path.insert(0, str(PYTHON_ROOT))

from traffic_sign_detector.overlay import (
    draw_sign_result_overlay,
    translate_sign_coordinate,
)


class SignOverlayTests(unittest.TestCase):
    def setUp(self):
        self.config = SimpleNamespace(
            ST_LEFT_ROI=0.10,
            ST_TOP_ROI=0.25,
        )
        self.source = np.zeros((480, 640, 3), dtype=np.uint8)
        self.debug = self.source.copy()

    def test_detector_roi_boxes_translate_to_full_camera_coordinates(self):
        coordinate = translate_sign_coordinate(
            ((10, 20), (50, 60)),
            self.source.shape,
            self.config,
        )

        self.assertEqual(coordinate, [(74, 140), (114, 180)])

    def test_svm_candidate_diagnostics_are_redrawn_on_current_frame(self):
        result = {
            "model_type": "svm",
            "temporal_tracking_enabled": False,
            "candidate_diagnostics": [
                {
                    "coordinate": ((10, 20), (50, 60)),
                    "predicted_text": "TURN LEFT",
                    "accepted": True,
                    "open_set_accepted": True,
                    "temporal_confirmed": False,
                    "distance_ratio": 0.7,
                },
                {
                    "coordinate": ((70, 80), (100, 110)),
                    "predicted_text": "PARK",
                    "accepted": False,
                    "open_set_accepted": False,
                    "rejection_reason": "outside_class_envelope",
                },
                {
                    "coordinate": ((120, 130), (150, 160)),
                    "predicted_text": "STRAIGHT",
                    "accepted": False,
                    "open_set_accepted": True,
                    "suppressed_by_error_container": True,
                    "rejection_reason": "contained_by_error_candidate",
                },
            ],
        }

        drawn = draw_sign_result_overlay(
            self.debug,
            self.source,
            result,
            self.config,
        )

        self.assertEqual(drawn, 3)
        self.assertEqual(tuple(self.debug[140, 74]), (0, 210, 0))
        self.assertEqual(tuple(self.debug[200, 134]), (0, 165, 255))
        self.assertEqual(tuple(self.debug[250, 184]), (180, 180, 180))

    def test_hide_rejected_hides_rejected_and_error_suppressed_boxes(self):
        result = {
            "candidate_diagnostics": [
                {
                    "coordinate": ((10, 20), (50, 60)),
                    "predicted_text": "TURN LEFT",
                    "accepted": True,
                },
                {
                    "coordinate": ((70, 80), (100, 110)),
                    "predicted_text": "PARK",
                    "accepted": False,
                },
                {
                    "coordinate": ((120, 130), (150, 160)),
                    "predicted_text": "STRAIGHT",
                    "accepted": False,
                    "suppressed_by_error_container": True,
                },
            ],
        }

        drawn = draw_sign_result_overlay(
            self.debug,
            self.source,
            result,
            self.config,
            hide_rejected=True,
        )

        self.assertEqual(drawn, 1)
        self.assertEqual(tuple(self.debug[140, 74]), (0, 210, 0))
        self.assertTrue(np.all(self.debug[200, 134] == 0))
        self.assertTrue(np.all(self.debug[250, 184] == 0))

    def test_yolo_primary_detection_is_drawn_at_roi_offset(self):
        result = {
            "detections": [
                {
                    "coordinate": ((5, 6), (45, 56)),
                    "text": "TURN RIGHT",
                }
            ],
        }

        drawn = draw_sign_result_overlay(
            self.debug,
            self.source,
            result,
            self.config,
        )

        self.assertEqual(drawn, 1)
        self.assertEqual(tuple(self.debug[126, 69]), (0, 210, 0))

    def test_invalid_or_empty_inputs_are_ignored(self):
        self.assertEqual(
            draw_sign_result_overlay(
                None,
                self.source,
                {"text": "STOP"},
                self.config,
            ),
            0,
        )
        self.assertEqual(
            draw_sign_result_overlay(
                self.debug,
                self.source,
                {},
                self.config,
            ),
            0,
        )


if __name__ == "__main__":
    unittest.main()
