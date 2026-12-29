import json
import sys
import tempfile
import types
import unittest
from pathlib import Path

PYTHON_ROOT = Path(__file__).resolve().parents[1]
if str(PYTHON_ROOT) not in sys.path:
    sys.path.insert(0, str(PYTHON_ROOT))

from modes.city import config_city
from modes.race import config_race
from utils.json_config import _load_into, _validate, validate_pulse_sequence


class ConfigTuningTests(unittest.TestCase):
    def test_city_json_accepts_ml_and_mr_lane_change_rois(self):
        values = {
            "ML_TOP_ROI": 0.62, "ML_BOTTOM_ROI": 0.98,
            "ML_LEFT_ROI": 0.02, "ML_RIGHT_ROI": 0.42,
            "MR_TOP_ROI": 0.62, "MR_BOTTOM_ROI": 0.98,
            "MR_LEFT_ROI": 0.58, "MR_RIGHT_ROI": 0.98,
        }
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json") as handle:
            json.dump(values, handle)
            handle.flush()
            config = types.SimpleNamespace()
            _load_into(config, handle.name)
        for key, value in values.items():
            with self.subTest(key=key):
                self.assertEqual(getattr(config, key), value)

    def test_crosswalk_line_count_settings_allow_zero(self):
        for key in ("CROSSWALK_VERTICAL_MIN_LINES", "CROSSWALK_HORIZONTAL_MIN_LINES"):
            with self.subTest(key=key):
                self.assertEqual(_validate(key, 0), 0)
                self.assertEqual(_validate(key, 1000), 1000)
                with self.assertRaises(ValueError):
                    _validate(key, -1)
    def test_lane_loss_pulse_recovery_defaults_are_mode_specific_and_json_backed(self):
        for config, filename in (
            (config_city, "city.json"),
            (config_race, "race.json"),
        ):
            saved = json.loads((PYTHON_ROOT / filename).read_text(encoding="utf-8"))
            with self.subTest(mode=config.MODE):
                self.assertIs(config.LANE_LOSS_PULSE_RECOVERY_ENABLED, False)
                self.assertIs(saved["LANE_LOSS_PULSE_RECOVERY_ENABLED"], False)
                self.assertEqual(
                    saved["LANE_LOSS_RECOVERY_PULSES"],
                    config.LANE_LOSS_RECOVERY_PULSES,
                )
                self.assertEqual(
                    saved["LANE_LOSS_RECOVERY_SPEED"],
                    config.LANE_LOSS_RECOVERY_SPEED,
                )
                self.assertEqual(
                    saved["LANE_LOSS_RECOVERY_NO_PROGRESS_TIMEOUT_S"],
                    config.LANE_LOSS_RECOVERY_NO_PROGRESS_TIMEOUT_S,
                )
                self.assertEqual(
                    saved["LANE_LOSS_RECOVERY_MAX_DURATION_S"],
                    config.LANE_LOSS_RECOVERY_MAX_DURATION_S,
                )

    def test_sign_detector_threshold_defaults_are_json_backed_per_mode(self):
        for config, filename in (
            (config_city, "city.json"),
            (config_race, "race.json"),
        ):
            saved = json.loads((PYTHON_ROOT / filename).read_text(encoding="utf-8"))
            with self.subTest(mode=config.MODE):
                self.assertEqual(config.YOLO_CONFIDENCE_THRESHOLD, 0.2)
                self.assertEqual(config.SVM_REJECTION_THRESHOLD, 1.0)
                self.assertEqual(saved["YOLO_CONFIDENCE_THRESHOLD"], 0.2)
                self.assertEqual(saved["SVM_REJECTION_THRESHOLD"], 1.0)

    def test_default_sequences_are_valid_for_each_mode(self):
        city_sequences = (
            config_city.OBSTACLE_LANE_LEFT_SEQUENCE,
            config_city.OBSTACLE_LANE_RIGHT_SEQUENCE,
            config_city.CITY_CROSSWALK_TURN_RIGHT_SEQUENCE,
            config_city.CITY_CROSSWALK_TURN_LEFT_SEQUENCE,
            config_city.CITY_CROSSWALK_STRAIGHT_SEQUENCE,
        )
        race_sequences = (
            config_race.OBSTACLE_LANE_LEFT_SEQUENCE,
            config_race.OBSTACLE_LANE_RIGHT_SEQUENCE,
        )
        for sequence in city_sequences + race_sequences:
            self.assertEqual(validate_pulse_sequence("sequence", sequence), sequence)

    def test_sequence_length_matches_arduino_eeprom_capacity(self):
        maximum = " ".join(["f 255 10000 180"] * 4)
        self.assertEqual(len(maximum), 63)
        self.assertEqual(validate_pulse_sequence("seq", maximum), maximum)

        too_long = " ".join(["f 255 10000 180"] * 5)
        self.assertEqual(len(too_long), 79)
        with self.assertRaisesRegex(ValueError, "1-63 ASCII characters"):
            validate_pulse_sequence("seq", too_long)

        with self.assertRaisesRegex(ValueError, "ASCII characters"):
            validate_pulse_sequence("seq", "f ٢٥٥ 1 90")

    def test_sequence_whitespace_is_normalized_and_bad_commands_are_rejected(self):
        self.assertEqual(validate_pulse_sequence("seq", "  f 220 80 95  "), "f 220 80 95")
        for sequence in (
            "f 220 80", "left 220 80 95", "f 300 80 95",
            "b 200 0 90", "f 200 20 181", "f 200 many 95",
        ):
            with self.subTest(sequence=sequence):
                with self.assertRaises(ValueError):
                    validate_pulse_sequence("seq", sequence)

    def test_city_hardcodes_and_line_thresholds_are_json_backed(self):
        data = json.loads((PYTHON_ROOT / "city.json").read_text(encoding="utf-8"))
        expected = {
            "OBSTACLE_LANE_LEFT_SEQUENCE": config_city.OBSTACLE_LANE_LEFT_SEQUENCE,
            "OBSTACLE_LANE_RIGHT_SEQUENCE": config_city.OBSTACLE_LANE_RIGHT_SEQUENCE,
            "CITY_CONTINUE_ON_LANE_LOSS": config_city.CITY_CONTINUE_ON_LANE_LOSS,
            "CITY_CROSSWALK_TURN_RIGHT_SEQUENCE": config_city.CITY_CROSSWALK_TURN_RIGHT_SEQUENCE,
            "CITY_CROSSWALK_TURN_LEFT_SEQUENCE": config_city.CITY_CROSSWALK_TURN_LEFT_SEQUENCE,
            "CITY_CROSSWALK_STRAIGHT_SEQUENCE": config_city.CITY_CROSSWALK_STRAIGHT_SEQUENCE,
            "CROSSWALK_VERTICAL_MIN_LINES": config_city.CROSSWALK_VERTICAL_MIN_LINES,
            "CROSSWALK_HORIZONTAL_MIN_LINES": config_city.CROSSWALK_HORIZONTAL_MIN_LINES,
            "USE_PID": config_city.USE_PID, "KP": config_city.KP, "KI": config_city.KI,
            "KD": config_city.KD, "KT": config_city.KT,
            "OUTPUT_LIMITS": list(config_city.OUTPUT_LIMITS),
            "AUTO_UPDATE_KP": config_city.AUTO_UPDATE_KP,
            "PID_MIN_DT": config_city.PID_MIN_DT, "PID_MAX_DT": config_city.PID_MAX_DT,
            "PID_DERIVATIVE_FILTER": config_city.PID_DERIVATIVE_FILTER,
        }
        for key, value in expected.items():
            with self.subTest(key=key):
                self.assertEqual(data[key], value)
        self.assertEqual(data["CROSSWALK_VERTICAL_MIN_LINES"], 6)
        self.assertEqual(data["CROSSWALK_HORIZONTAL_MIN_LINES"], 3)

    def test_race_keeps_distinct_obstacle_and_pid_defaults_without_city_routes(self):
        data = json.loads((PYTHON_ROOT / "race.json").read_text(encoding="utf-8"))
        self.assertEqual(data["OBSTACLE_LANE_LEFT_SEQUENCE"], config_race.OBSTACLE_LANE_LEFT_SEQUENCE)
        self.assertEqual(data["OBSTACLE_LANE_RIGHT_SEQUENCE"], config_race.OBSTACLE_LANE_RIGHT_SEQUENCE)
        self.assertEqual(data["KP"], config_race.KP)
        self.assertEqual(data["OUTPUT_LIMITS"], list(config_race.OUTPUT_LIMITS))
        self.assertNotIn("CITY_CROSSWALK_TURN_RIGHT_SEQUENCE", data)
        self.assertNotIn("CROSSWALK_VERTICAL_MIN_LINES", data)

    def test_city_pedestrian_routing_and_crosswalk_line_counts_use_config(self):
        city_source = (PYTHON_ROOT / "modes" / "city" / "city.py").read_text(encoding="utf-8")
        crosswalk_source = (
            PYTHON_ROOT / "modes" / "city" / "behaviors" / "crosswalk.py"
        ).read_text(encoding="utf-8")
        vision_source = (PYTHON_ROOT / "vision" / "city_vision_processing.py").read_text(encoding="utf-8")
        race_source = (PYTHON_ROOT / "modes" / "race" / "race.py").read_text(encoding="utf-8")
        template_root = PYTHON_ROOT / "stream" / "templates" / "stream"
        partials = template_root / "partials"
        template = "\n".join(
            (partials / filename).read_text(encoding="utf-8")
            for filename in (
                "_menubar.html", "_workspace.html", "_workspace_header.html",
                "_workspace_canvas.html", "_workspace_dock.html", "_workspace_overlays.html",
            )
        )
        self.assertIn("config_city.CITY_CROSSWALK_TURN_RIGHT_SEQUENCE", crosswalk_source)
        self.assertIn("config_city.CITY_CROSSWALK_TURN_LEFT_SEQUENCE", crosswalk_source)
        self.assertIn("config_city.CITY_CROSSWALK_STRAIGHT_SEQUENCE", crosswalk_source)
        self.assertIn("conf.CROSSWALK_VERTICAL_MIN_LINES", vision_source)
        self.assertIn("conf.CROSSWALK_HORIZONTAL_MIN_LINES", vision_source)
        self.assertIn("config_race.OBSTACLE_LANE_LEFT_SEQUENCE", race_source)
        self.assertIn("{% if mode == 'city' %}", template)

        # City route cards are arranged like road directions: left, straight, right.
        heading = template.index("<h3>City · Pedestrian / Crosswalk Routes</h3>")
        tabs_start = template.index('<div class="crosswalk-route-tabs"', heading)
        grid_end = template.index('<h3 style="margin-top:18px">Crosswalk Line-count Thresholds</h3>', tabs_start)
        city_routes = template[tabs_start:grid_end]
        self.assertLess(city_routes.index('data-chain-route="left"'), city_routes.index('data-chain-route="straight"'))
        self.assertLess(city_routes.index('data-chain-route="straight"'), city_routes.index('data-chain-route="right"'))
        self.assertLess(city_routes.index('id="maneuver_city_left"'), city_routes.index('id="maneuver_city_straight"'))
        self.assertLess(city_routes.index('id="maneuver_city_straight"'), city_routes.index('id="maneuver_city_right"'))

        self.assertNotIn('<span class="console-count" id="console_count">', template)
        self.assertIn('id="console_count_events"', template)
        self.assertIn('id="console_count_api"', template)
        self.assertIn('id="console_count_python"', template)
        stream_core = "\n".join(
            (PYTHON_ROOT / "stream" / "static" / filename).read_text(encoding="utf-8")
            for filename in (
                "stream-state.js", "stream-core.js", "stream-camera.js",
                "stream-overlays.js", "stream-controls.js", "stream-runtime.js",
                "stream-workbench.js",
            )
        )
        self.assertIn("function updateConsoleTabCounts()", stream_core)
        self.assertIn("count>99?'+99':String(count)", stream_core)


    def test_lane_policy_tuning_is_exposed_and_json_backed_per_mode(self):
        city = json.loads((PYTHON_ROOT / "city.json").read_text(encoding="utf-8"))
        race = json.loads((PYTHON_ROOT / "race.json").read_text(encoding="utf-8"))

        shared = (
            "LANE_FRAME_MAX_AGE", "LANE_LOSS_MAX_SECONDS",
            "LANE_SINGLE_SPEED_FACTOR", "LANE_LOSS_SPEED_FACTOR",
            "LANE_RECOVERY_SPEED_STEP",
        )
        for key in shared:
            with self.subTest(key=key):
                self.assertEqual(city[key], getattr(config_city, key))
                self.assertEqual(race[key], getattr(config_race, key))

        self.assertEqual(config_city.LANE_RESUME_FULL_FRAMES, city["LANE_RESUME_FULL_FRAMES"])
        self.assertEqual(config_city.LANE_RESUME_SINGLE_FRAMES, city["LANE_RESUME_SINGLE_FRAMES"])
        self.assertEqual(config_city.LANE_STARTUP_MIN_SPEED, city["LANE_STARTUP_MIN_SPEED"])
        self.assertEqual(config_race.LANE_RESUME_FULL_FRAMES, race["LANE_RESUME_FULL_FRAMES"])
        self.assertEqual(config_race.LANE_RESUME_SINGLE_FRAMES, race["LANE_RESUME_SINGLE_FRAMES"])
        self.assertEqual(config_race.LANE_STARTUP_MIN_SPEED, race["LANE_STARTUP_MIN_SPEED"])

        for key, value in (
            ("LANE_RESUME_FULL_FRAMES", 0),
            ("LANE_RESUME_SINGLE_FRAMES", 31),
            ("LANE_STARTUP_MIN_SPEED", 161),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                _validate(key, value)

    def test_confidence_and_adaptive_settings_are_mode_json_backed_and_measured(self):
        city = json.loads((PYTHON_ROOT / "city.json").read_text(encoding="utf-8"))
        race = json.loads((PYTHON_ROOT / "race.json").read_text(encoding="utf-8"))

        self.assertEqual(config_city.CONFIDENCE_SLOW_THRESHOLD, city["CONFIDENCE_SLOW_THRESHOLD"])
        self.assertEqual(config_city.CONFIDENCE_STOP_THRESHOLD, city["CONFIDENCE_STOP_THRESHOLD"])
        self.assertEqual(config_race.CONFIDENCE_SLOW_THRESHOLD, race["CONFIDENCE_SLOW_THRESHOLD"])
        self.assertEqual(config_race.CONFIDENCE_STOP_THRESHOLD, race["CONFIDENCE_STOP_THRESHOLD"])
        self.assertEqual(config_race.OBSTACLE_TRIGGER_DISTANCE_CM, race["OBSTACLE_TRIGGER_DISTANCE_CM"])
        self.assertEqual(config_race.OBSTACLE_STOP_DISTANCE_CM, race["OBSTACLE_STOP_DISTANCE_CM"])
        for key in ("OBSTACLE_LANE_WIDTH_CM", "OBSTACLE_ROBOT_WIDTH_CM", "OBSTACLE_CLEARANCE_CM"):
            with self.subTest(key=key):
                self.assertIsNone(getattr(config_race, key))
                self.assertIsNone(race[key])
                self.assertIsNone(_validate(key, None))
                with self.assertRaises(ValueError):
                    _validate(key, 0)

        self.assertIsNone(config_race.ENCODER_ROAD_ANGLE_MIN_DEG)
        self.assertIsNone(config_race.ENCODER_ROAD_ANGLE_MAX_DEG)
        self.assertIsNone(config_race.ENCODER_PULSE_DISTANCE_CM)
        self.assertIsNone(config_race.ENCODER_WHEELBASE_CM)
        self.assertIsNone(race["ENCODER_PULSE_DISTANCE_CM"])
        self.assertIsNone(race["ENCODER_WHEELBASE_CM"])
        self.assertIsNone(race["ENCODER_ROAD_ANGLE_MIN_DEG"])
        self.assertIsNone(race["ENCODER_ROAD_ANGLE_MAX_DEG"])

        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json") as handle:
            json.dump({
                "CONFIDENCE_SLOW_THRESHOLD": 0.2,
                "CONFIDENCE_STOP_THRESHOLD": 0.4,
            }, handle)
            handle.flush()
            invalid = types.SimpleNamespace(
                CONFIDENCE_SLOW_THRESHOLD=0.65,
                CONFIDENCE_STOP_THRESHOLD=0.30,
            )
            with self.assertRaisesRegex(ValueError, "confidence thresholds"):
                _load_into(invalid, handle.name)

    def test_safety_policy_defaults_are_mode_specific_and_json_backed(self):
        city = json.loads((PYTHON_ROOT / "city.json").read_text(encoding="utf-8"))
        race = json.loads((PYTHON_ROOT / "race.json").read_text(encoding="utf-8"))

        self.assertFalse(config_city.CITY_LANE_SAFETY_STOP_ENABLED)
        self.assertFalse(city["CITY_LANE_SAFETY_STOP_ENABLED"])
        self.assertFalse(config_city.CONFIDENCE_AWARE_ENABLED)
        self.assertFalse(city["CONFIDENCE_AWARE_ENABLED"])

        self.assertTrue(config_race.RACE_LANE_SAFETY_STOP_ENABLED)
        self.assertTrue(race["RACE_LANE_SAFETY_STOP_ENABLED"])
        self.assertTrue(config_race.RACE_FRONT_SENSOR_GUARD_ENABLED)
        self.assertTrue(race["RACE_FRONT_SENSOR_GUARD_ENABLED"])
        self.assertFalse(config_race.CONFIDENCE_AWARE_ENABLED)
        self.assertFalse(race["CONFIDENCE_AWARE_ENABLED"])
        self.assertFalse(config_race.ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED)
        self.assertFalse(race["ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED"])


if __name__ == "__main__":
    unittest.main()
