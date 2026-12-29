"""Unit tests for Stream vision settings validation."""
from types import SimpleNamespace
import unittest

from stream.vision_api import StreamVisionMixin


class StreamVisionSettingsTests(unittest.TestCase):
    def api(self, mode="city"):
        value = object.__new__(StreamVisionMixin)
        value.config = SimpleNamespace(MODE=mode)
        value._mode_slug = lambda: mode
        return value

    def test_hough_validation_and_odd_blur(self):
        clean = self.api()._normalize_vision_settings({
            "HOUGH_THRESHOLD": 31,
            "HOUGH_BLUR_KERNEL": 5,
            "HOUGH_MORPH_CLOSE": False,
        })
        self.assertEqual(clean, {
            "HOUGH_THRESHOLD": 31,
            "HOUGH_BLUR_KERNEL": 5,
            "HOUGH_MORPH_CLOSE": False,
        })
        with self.assertRaisesRegex(ValueError, "odd integer"):
            self.api()._normalize_vision_settings({"HOUGH_BLUR_KERNEL": 4})

    def test_blsf_settings_are_city_only_and_kernel_is_odd(self):
        self.assertEqual(self.api()._normalize_vision_settings({"BLSF_MEDIAN_KERNEL": 11})["BLSF_MEDIAN_KERNEL"], 11)
        with self.assertRaisesRegex(ValueError, "odd integer"):
            self.api()._normalize_vision_settings({"BLSF_MEDIAN_KERNEL": 8})
        with self.assertRaisesRegex(ValueError, "unknown vision setting"):
            self.api("race")._normalize_vision_settings({"BLSF_MIN_SEGMENT_LENGTH": 20})


    def test_live_vision_debug_marks_old_and_recent_snapshots(self):
        import time
        from flask import Flask

        app = Flask(__name__)
        for age_seconds, expected in ((2.0, "stale"), (0.02, "fresh")):
            api = self.api()
            api.config.stream_vision_debug_snapshot = {
                "mode": "city",
                "timestamp": time.time() - age_seconds,
                "monotonic_at": time.monotonic() - age_seconds,
                "result": {"lane_type": "none"},
                "debug": {},
            }
            api.config.stream_vision_debug_lock = None
            with app.test_request_context("/api/vision/live"):
                response = api.live_vision_debug_api()
                payload = response.get_json()
            self.assertFalse(payload["available"])
            self.assertEqual(payload["summary"]["freshness"], expected)
            self.assertGreaterEqual(payload["summary"]["age_ms"], 0)
            self.assertEqual(payload["summary"]["stale_after_ms"], 1500.0)

    def test_vision_preview_exposes_candidates_without_actuating_robot(self):
        import base64
        import cv2
        import numpy as np
        from flask import Flask

        frame = np.zeros((240, 320, 3), dtype=np.uint8)
        cv2.line(frame, (145, 82), (60, 238), (255, 255, 255), 5)
        cv2.line(frame, (175, 82), (260, 238), (255, 255, 255), 5)
        ok, encoded = cv2.imencode(".jpg", frame)
        self.assertTrue(ok)
        module = SimpleNamespace(
            USE_BEV=False, OLD_METHOD=False, LANE_ROI_MODE="rectangle",
            LL_TOP_ROI=0.25, LL_BOTTOM_ROI=1.0, LL_LEFT_ROI=0.0, LL_RIGHT_ROI=0.5,
            RL_TOP_ROI=0.25, RL_BOTTOM_ROI=1.0, RL_LEFT_ROI=0.5, RL_RIGHT_ROI=1.0,
        )
        settings = {
            "LANE_THRESHOLD": 25,
            "HOUGH_THRESHOLD": 4,
            "HOUGH_MIN_LINE_LENGTH": 8,
            "HOUGH_MAX_LINE_GAP": 12,
            "HOUGH_BLUR_KERNEL": 3,
            "HOUGH_MORPH_CLOSE": False,
            "CITY_LANE_DETECTOR": "default",
        }
        api = self.api()
        api._vision_mode_module = lambda: module
        api._vision_tuning_snapshot = lambda: dict(settings)
        data_url = "data:image/jpeg;base64," + base64.b64encode(encoded.tobytes()).decode("ascii")
        app = Flask(__name__)
        with app.test_request_context("/api/vision/preview", method="POST", json={"image": data_url}):
            response = api.vision_preview_api()
            payload = response.get_json()
        self.assertTrue(payload["success"], payload)
        self.assertFalse(payload["summary"]["motion_commands_sent"])
        self.assertIn("candidates", payload["stages"])
        self.assertIn("left_edges", payload["stages"])
        self.assertIn("right_edges", payload["stages"])
        self.assertGreater(payload["summary"]["candidate_count_left"], 0)
        self.assertGreater(payload["summary"]["candidate_count_right"], 0)
        self.assertIn("Green = Hough candidates", payload["summary"]["preview_note"])

    def test_hall_reacquire_frames_are_exposed_and_range_validated(self):
        api = self.api()
        module = SimpleNamespace(
            HALL_LINE_TRACKING_ENABLED=True,
            HALL_LINE_TRACKING_MAX_MISSED=4,
            HALL_LINE_TRACKING_REACQUIRE_FRAMES=3,
        )
        api._vision_mode_module = lambda: module
        settings = api._vision_tuning_snapshot()
        self.assertEqual(settings["HALL_LINE_TRACKING_REACQUIRE_FRAMES"], 3)
        self.assertEqual(
            api._normalize_vision_settings({"HALL_LINE_TRACKING_REACQUIRE_FRAMES": 3}),
            {"HALL_LINE_TRACKING_REACQUIRE_FRAMES": 3},
        )
        with self.assertRaisesRegex(ValueError, "between 1 and 10"):
            api._normalize_vision_settings({"HALL_LINE_TRACKING_REACQUIRE_FRAMES": 11})
        with self.assertRaisesRegex(ValueError, "between 1 and 10"):
            api._normalize_vision_settings({"HALL_LINE_TRACKING_REACQUIRE_FRAMES": 0})

    def test_hall_reacquire_control_is_wired_in_stream_vision_lab(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[1] / "stream"
        panel = (root / "templates" / "stream" / "partials" / "panels" / "_settings_tracking.html").read_text(encoding="utf-8")
        script = (root / "static" / "stream-workbench.js").read_text(encoding="utf-8")
        self.assertIn('id="wb_hall_tracking_reacquire_frames"', panel)
        self.assertIn("s.HALL_LINE_TRACKING_REACQUIRE_FRAMES", script)
        self.assertIn("HALL_LINE_TRACKING_REACQUIRE_FRAMES=Number", script)

    def test_sign_detector_dropdown_is_saved_with_the_vision_settings_group(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[1] / "stream"
        panel = (root / "templates" / "stream" / "partials" / "panels" / "_settings_signs.html").read_text(encoding="utf-8")
        settings_script = (root / "templates" / "stream" / "js" / "_settings_center.js").read_text(encoding="utf-8")
        workbench = (root / "static" / "stream-workbench.js").read_text(encoding="utf-8")

        self.assertIn('id="wb_sign_detector_method"', panel)
        self.assertIn("wb_sign_detector_method:'sign-vision'", settings_script)
        self.assertIn("s.SIGN_DETECTOR_METHOD=$('wb_sign_detector_method').value", workbench)
        self.assertIn("['perception','tracking','sign-vision'].indexOf(group)>=0", workbench)

    def test_persisted_city_sign_detector_method_is_loaded_and_validated(self):
        import json
        import tempfile
        from pathlib import Path
        from utils import json_config

        with tempfile.TemporaryDirectory() as directory:
            filename = Path(directory) / "city.json"
            filename.write_text(
                json.dumps({"SIGN_DETECTOR_METHOD": "SVM"}),
                encoding="utf-8",
            )
            config = SimpleNamespace(SIGN_DETECTOR_METHOD="yolo")
            json_config._load_into(config, str(filename))
            self.assertEqual(config.SIGN_DETECTOR_METHOD, "svm")

            filename.write_text(
                json.dumps({"SIGN_DETECTOR_METHOD": "ssd"}),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "SIGN_DETECTOR_METHOD"):
                json_config._load_into(config, str(filename))
            self.assertEqual(config.SIGN_DETECTOR_METHOD, "svm")

    def test_detector_selection_and_sign_filter_contracts(self):
        self.assertEqual(self.api()._normalize_vision_settings({"CITY_LANE_DETECTOR": "blsf-beta"})["CITY_LANE_DETECTOR"], "blsf-beta")
        with self.assertRaisesRegex(ValueError, "City lane detector"):
            self.api()._normalize_vision_settings({"CITY_LANE_DETECTOR": "bad"})
        valid = self.api("race")._normalize_vision_settings({
            "SIGN_AREA_FILTER_ENABLED": True,
            "SIGN_AREA_FILTER_TARGETS": ["STOP"],
            "SIGN_AREA_MIN_PX2": 900,
        })
        self.assertIs(valid["SIGN_AREA_FILTER_ENABLED"], True)
        with self.assertRaisesRegex(ValueError, "must be boolean"):
            self.api("race")._normalize_vision_settings({"SIGN_AREA_FILTER_ENABLED": "true"})
        with self.assertRaises(ValueError):
            self.api("race")._normalize_vision_settings({"SIGN_AREA_FILTER_TARGETS": ["UNKNOWN"]})


if __name__ == "__main__":
    unittest.main()
