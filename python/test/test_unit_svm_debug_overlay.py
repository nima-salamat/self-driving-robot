"""Presentation-only visibility controls for rejected SVM sign candidates."""

import unittest
from unittest.mock import patch

import cv2
import numpy as np

from traffic_sign_detector.svm_detector import TrafficSignDetector


class SvmDebugOverlayTests(unittest.TestCase):
    def make_detector(self):
        detector = TrafficSignDetector.__new__(TrafficSignDetector)
        detector.model = object()
        detector.model_type = "svm"
        detector.rejection_enabled = False
        detector.rejection_calibration = None
        detector.temporal_tracking_enabled = True
        detector._temporal_tracker = None
        detector.feature_version = "hs-hist-hog-clahe-v2"
        detector.clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        detector.hide_rejected_debug = False
        detector.count = 0

        crop = np.zeros((24, 24, 3), dtype=np.uint8)
        stop_points = np.asarray(
            [[12, 1], [18, 1], [23, 6], [23, 17],
             [18, 23], [6, 23], [1, 17], [1, 6]],
            dtype=np.int32,
        )
        cv2.fillPoly(crop, [stop_points], (0, 0, 220))
        detector._test_candidates = [
            {
                "bounds": (4, 4, 30, 30),
                "coordinate": [(4, 4), (30, 30)],
                "crop": crop.copy(),
                "area": 400.0,
                "aspect_ratio": 1.0,
                "solidity": 0.9,
                "fill_ratio": 0.8,
            },
            {
                "bounds": (40, 40, 70, 70),
                "coordinate": [(40, 40), (70, 70)],
                "crop": crop.copy(),
                "area": 400.0,
                "aspect_ratio": 1.0,
                "solidity": 0.9,
                "fill_ratio": 0.8,
            },
        ]
        return detector

    def process_with_visibility(self, hide_rejected):
        detector = self.make_detector()
        detector.set_debug_overlay_options(hide_rejected=hide_rejected)
        frame = np.zeros((80, 80, 3), dtype=np.uint8)
        debug_frame = frame.copy()
        with (
            patch.object(detector, "get_roi", return_value=(0, 80)),
            patch.object(
                detector,
                "extract_color_proposal_masks",
                return_value={
                    "red": np.zeros((80, 80), dtype=np.uint8),
                    "blue": np.zeros((80, 80), dtype=np.uint8),
                },
            ),
            patch.object(
                detector,
                "find_sign_candidates",
                side_effect=lambda *_args: detector._test_candidates,
            ),
            patch.object(
                detector,
                "_predict_features",
                side_effect=[
                    (1, np.zeros(8, dtype=np.float32)),
                    (0, np.zeros(8, dtype=np.float32)),
                    (1, np.zeros(8, dtype=np.float32)),
                    (0, np.zeros(8, dtype=np.float32)),
                ],
            ),
            patch("traffic_sign_detector.svm_detector.cv2.rectangle") as rectangle,
            patch("traffic_sign_detector.svm_detector.cv2.putText") as put_text,
        ):
            detector.process_frame(frame)
            result = detector.process_frame(frame, debug_frame=debug_frame)

        labels = [str(call.args[1]) for call in put_text.call_args_list]
        return result, rectangle.call_count, labels

    def test_hide_reject_error_hides_only_rejected_candidate_annotations(self):
        visible, visible_boxes, visible_labels = self.process_with_visibility(False)
        hidden, hidden_boxes, hidden_labels = self.process_with_visibility(True)

        self.assertEqual(visible_boxes, 2)
        self.assertIn("ACCEPT STOP", visible_labels)
        self.assertIn("REJECT ERROR", visible_labels)

        self.assertEqual(hidden_boxes, 1)
        self.assertEqual(hidden_labels, ["ACCEPT STOP"])

        # The option is strictly presentational: classification diagnostics and
        # rejection statistics remain available to monitoring and safety code.
        self.assertEqual(visible["rejected_count"], 1)
        self.assertEqual(hidden["rejected_count"], 1)
        self.assertEqual(visible["candidate_diagnostics"], hidden["candidate_diagnostics"])
        self.assertEqual(len(hidden["candidate_diagnostics"]), 2)
        self.assertFalse(hidden["candidate_diagnostics"][1]["accepted"])
        self.assertEqual(hidden["candidate_diagnostics"][1]["predicted_text"], "ERROR")
        self.assertEqual(len(hidden["detections"]), 1)


if __name__ == "__main__":
    unittest.main()
