import io
import json
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

PYTHON_ROOT = Path(__file__).resolve().parents[1]
if str(PYTHON_ROOT) not in sys.path:
    sys.path.insert(0, str(PYTHON_ROOT))

from stream import WebStreamer, publish_camera_frame_fallback, publish_debug_frame
from calibration.asset_store import CALIBRATION_ASSET_RELATIVE_DIR
from utils.runtime_metrics import RuntimeMetrics


class StreamApiTests(unittest.TestCase):
    def setUp(self):
        import stream

        self._stream_test_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self._stream_test_directory.cleanup)
        base_dir_patch = patch.object(stream, "BASE_DIR", self._stream_test_directory.name)
        base_dir_patch.start()
        self.addCleanup(base_dir_patch.stop)
        env_patch = patch.dict(os.environ, {"STREAM_USERNAME": "", "STREAM_PASSWORD": ""})
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def make_config(self):
        return types.SimpleNamespace(
            MODE="city",
            STREAM=True,
            STREAM_ALLOW_CONTROL=False,
            RECORD_VIDEO=False,
            USE_BEV=False,
            USE_ML_LANE_DETECTOR=False,
            CITY_LANE_DETECTOR="blsf-beta",
            debug_frames_list=[np.zeros((32, 48, 3), dtype=np.uint8)],
            stream_frame_seq=1,
            OUTPUT_DIR="output",
        )

    def read_stream_extension_modules(self):
        root = PYTHON_ROOT / "stream" / "templates" / "stream" / "js"
        names = (
            "_editor_tools.js", "_workspace_data.js", "_runtime_panels.js",
            "_dialog_helpers.js", "_maneuver_dialogs.js", "_pid_dialog.js",
            "_settings_search.js", "_workspace_shortcuts.js",
            "_command_palette.js", "_command_terminal.js", "_docks.js", "_workspace_extension.js",
        )
        return "\n".join((root / name).read_text(encoding="utf-8") for name in names)

    def read_stream_runtime_js_source(self):
        root = PYTHON_ROOT / "stream" / "static"
        names = (
            "stream-state.js", "stream-core.js", "stream-camera.js",
            "stream-overlays.js", "stream-controls.js", "stream-runtime.js",
            "stream-workbench.js",
        )
        return "\n".join((root / name).read_text(encoding="utf-8") for name in names)

    def read_stream_css_source(self):
        static = PYTHON_ROOT / "stream" / "static"
        names = (
            "stream.css", "css/stream-base.css", "css/stream-workspace.css",
            "css/stream-command-terminal.css", "css/stream-responsive.css", "css/stream-panels.css", "css/stream-vision.css",
        )
        return "\n".join((static / name).read_text(encoding="utf-8") for name in names)

    def read_stream_template_source(self):
        root = PYTHON_ROOT / "stream" / "templates"
        partials = root / "stream" / "partials"
        files = [
            root / "stream.html",
            partials / "_menubar.html",
            partials / "_workspace.html",
            partials / "_workspace_header.html",
            partials / "_workspace_canvas.html",
            partials / "_workspace_dock.html",
            partials / "_dialogs.html",
            partials / "_command_terminal.html",
            partials / "_workspace_overlays.html",
            partials / "_settings_center.html",
        ]
        files.extend(sorted((partials / "panels").glob("*.html")))
        return "\n".join(path.read_text(encoding="utf-8") for path in files)

    def test_maneuver_roi_selectors_are_available_in_stream_workspace(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[1] / "stream"
        workspace = (root / "templates" / "stream" / "partials" / "_workspace_header.html").read_text(encoding="utf-8")
        runtime = (root / "static" / "stream-runtime.js").read_text(encoding="utf-8")
        overlays = (root / "static" / "stream-overlays.js").read_text(encoding="utf-8")
        self.assertIn('option value="ML">Maneuver Left ROI (ML)</option>', workspace)
        self.assertIn('option value="MR">Maneuver Right ROI (MR)</option>', workspace)
        self.assertIn("ML:'Maneuver Left ROI',MR:'Maneuver Right ROI'", runtime)
        self.assertIn("const prefix=group+'_';", overlays)
        self.assertIn("'ML','MR'", overlays)
        self.assertIn("['RL','LL','CW','ST','OBJ','ML','MR'].includes(t)", runtime)
        self.assertIn("['RL','LL','CW','ST','OBJ','ML','MR'].includes(g)", runtime)

    def test_avis_maneuver_roi_updates_are_saved_to_mode_specific_profile(self):
        from modes.simulation.settings import load_simulator_settings

        config = self.make_config()
        config.MODE = "avis"
        config.SIMULATOR_BACKEND = "avis"
        config.CITY_LANE_DETECTOR = "default"
        config.BASE_DIR = self._stream_test_directory.name
        config.STREAM_ALLOW_CONTROL = True
        load_simulator_settings(config, "avis", "avis")
        client = WebStreamer(config).app.test_client()

        response = client.post(
            "/update_conf",
            json={
                "ML_LEFT_ROI": 0.08, "ML_RIGHT_ROI": 0.46,
                "MR_TOP_ROI": 0.59, "MR_BOTTOM_ROI": 0.97,
                "MR_LEFT_ROI": 0.55, "MR_RIGHT_ROI": 0.96,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["success"])
        persisted_path = Path(self._stream_test_directory.name) / "avis.sim.json"
        persisted = json.loads(persisted_path.read_text(encoding="utf-8"))
        self.assertEqual(persisted["ML_LEFT_ROI"], 0.08)
        self.assertEqual(persisted["ML_RIGHT_ROI"], 0.46)
        self.assertEqual(persisted["MR_TOP_ROI"], 0.59)
        self.assertEqual(persisted["MR_BOTTOM_ROI"], 0.97)
        self.assertEqual(persisted["MR_LEFT_ROI"], 0.55)
        self.assertEqual(persisted["MR_RIGHT_ROI"], 0.96)
        self.assertEqual(config.ML_LEFT_ROI, 0.08)
        self.assertEqual(config.ML_RIGHT_ROI, 0.46)
        self.assertEqual(config.MR_LEFT_ROI, 0.55)
        self.assertEqual(config.MR_RIGHT_ROI, 0.96)

        capabilities = client.get("/api/simulation/settings").get_json()["capabilities"]
        self.assertTrue(capabilities["supports_crosswalk_roi"])
        settings_template = (
            Path(__file__).resolve().parents[1]
            / "stream" / "templates" / "simulator" / "partials" / "_settings_stack.html"
        ).read_text(encoding="utf-8")
        self.assertIn(
            "{% if caps.supports_crosswalk_roi or caps.supports_crosswalk %}",
            settings_template,
        )
        self.assertIn('id="crosswalk-min-vertical" type="number" min="0" max="1000" step="1"', settings_template)
        self.assertIn('id="crosswalk-min-horizontal" type="number" min="0" max="1000" step="1"', settings_template)
        self.assertIn('name="CROSSWALK_THRESHOLD"', settings_template)
        workspace_overlay_template = (
            Path(__file__).resolve().parents[1]
            / "stream" / "templates" / "stream" / "partials" / "_workspace_overlays.html"
        ).read_text(encoding="utf-8")
        self.assertIn('id="maneuver_crosswalk_vertical_min" type="number" min="0" max="1000" step="1"', workspace_overlay_template)
        self.assertIn('id="maneuver_crosswalk_horizontal_min" type="number" min="0" max="1000" step="1"', workspace_overlay_template)
        maneuver_validator = (
            Path(__file__).resolve().parents[1]
            / "stream" / "templates" / "stream" / "js" / "_maneuver_dialogs.js"
        ).read_text(encoding="utf-8")
        self.assertIn("value<0||value>1000", maneuver_validator)
        self.assertIn("const raw=$(pair[0]).value.trim()", maneuver_validator)
        overlay_response = client.post(
            "/api/simulation/settings",
            json={"settings": {
                "CW_TOP_ROI": 0.62, "CW_BOTTOM_ROI": 0.96,
                "CW_LEFT_ROI": 0.12, "CW_RIGHT_ROI": 0.88,
                "SIMULATOR_STOP_LINE_TOP_ROI": 0.70,
                "SIMULATOR_STOP_LINE_BOTTOM_ROI": 0.97,
                "SIMULATOR_STOP_LINE_LEFT_ROI": 0.11,
                "SIMULATOR_STOP_LINE_RIGHT_ROI": 0.89,
                "TL_TOP_ROI": 0.04, "TL_BOTTOM_ROI": 0.48,
                "TL_LEFT_ROI": 0.31, "TL_RIGHT_ROI": 0.69,
                "CROSSWALK_THRESHOLD": 165,
                "CROSSWALK_VERTICAL_MIN_LINES": 0,
                "CROSSWALK_HORIZONTAL_MIN_LINES": 0,
                "CROSSWALK_CANNY_LOW_THRESHOLD": 90,
                "CROSSWALK_CANNY_HIGH_THRESHOLD": 175,
                "CROSSWALK_HOUGH_THRESHOLD": 24,
                "CROSSWALK_HOUGH_MIN_LINE_LENGTH": 7,
                "CROSSWALK_HOUGH_MAX_LINE_GAP": 6,
                "CROSSWALK_LINE_ANGLE_TOLERANCE_DEG": 25,
                "CROSSWALK_MIN_LINE_LENGTH_RATIO": 0.12,
                "CROSSWALK_MIN_LINE_LENGTH_PX": 12,
                "CROSSWALK_MIN_BOTTOM_DISTANCE_RATIO": 0.72,
                "CW_TOP_WIDTH_FACTOR": 0.82,
                "CW_TRAPEZOID_MODE": True,
                "CW_OLD_METHOD": False,
                "SIMULATOR_OBSTACLE_THROTTLE_LIMIT": 0.5,
            }},
        )
        self.assertEqual(overlay_response.status_code, 200, overlay_response.get_json())
        self.assertTrue(overlay_response.get_json()["success"])
        verified = client.get("/api/simulation/settings").get_json()["settings"]
        self.assertEqual(verified["CW_TOP_ROI"], 0.62)
        self.assertEqual(verified["CW_RIGHT_ROI"], 0.88)
        self.assertEqual(verified["SIMULATOR_STOP_LINE_TOP_ROI"], 0.70)
        self.assertEqual(verified["SIMULATOR_STOP_LINE_BOTTOM_ROI"], 0.97)
        self.assertEqual(verified["SIMULATOR_STOP_LINE_LEFT_ROI"], 0.11)
        self.assertEqual(verified["SIMULATOR_STOP_LINE_RIGHT_ROI"], 0.89)
        self.assertEqual(verified["TL_TOP_ROI"], 0.04)
        self.assertEqual(verified["TL_RIGHT_ROI"], 0.69)
        self.assertEqual(verified["CROSSWALK_THRESHOLD"], 165)
        self.assertEqual(verified["CROSSWALK_VERTICAL_MIN_LINES"], 0)
        self.assertEqual(verified["CROSSWALK_HORIZONTAL_MIN_LINES"], 0)
        self.assertEqual(verified["CROSSWALK_CANNY_LOW_THRESHOLD"], 90)
        self.assertEqual(verified["CROSSWALK_CANNY_HIGH_THRESHOLD"], 175)
        self.assertEqual(verified["CROSSWALK_HOUGH_THRESHOLD"], 24)
        self.assertEqual(verified["CROSSWALK_HOUGH_MIN_LINE_LENGTH"], 7)
        self.assertEqual(verified["CROSSWALK_HOUGH_MAX_LINE_GAP"], 6)
        self.assertEqual(verified["CROSSWALK_LINE_ANGLE_TOLERANCE_DEG"], 25)
        self.assertEqual(verified["CROSSWALK_MIN_LINE_LENGTH_RATIO"], 0.12)
        self.assertEqual(verified["CROSSWALK_MIN_LINE_LENGTH_PX"], 12)
        self.assertEqual(verified["CROSSWALK_MIN_BOTTOM_DISTANCE_RATIO"], 0.72)
        self.assertEqual(verified["CW_TOP_WIDTH_FACTOR"], 0.82)
        self.assertTrue(verified["CW_TRAPEZOID_MODE"])
        self.assertFalse(verified["CW_OLD_METHOD"])
        self.assertEqual(verified["SIMULATOR_OBSTACLE_THROTTLE_LIMIT"], 0.5)
        self.assertEqual(config.CW_TOP_ROI, 0.62)
        self.assertEqual(config.SIMULATOR_STOP_LINE_TOP_ROI, 0.70)
        self.assertEqual(config.TL_TOP_ROI, 0.04)
        self.assertEqual(config.CROSSWALK_THRESHOLD, 165)
        self.assertEqual(config.CROSSWALK_VERTICAL_MIN_LINES, 0)
        self.assertEqual(config.CROSSWALK_HOUGH_THRESHOLD, 24)

        reloaded = self.make_config()
        reloaded.MODE = "avis"
        reloaded.SIMULATOR_BACKEND = "avis"
        reloaded.CITY_LANE_DETECTOR = "default"
        reloaded.BASE_DIR = self._stream_test_directory.name
        load_simulator_settings(reloaded, "avis", "avis")
        self.assertEqual(reloaded.SIMULATOR_STOP_LINE_TOP_ROI, 0.70)
        self.assertEqual(reloaded.SIMULATOR_STOP_LINE_RIGHT_ROI, 0.89)
        self.assertEqual(reloaded.CROSSWALK_THRESHOLD, 165)
        self.assertEqual(reloaded.CROSSWALK_VERTICAL_MIN_LINES, 0)
        self.assertEqual(reloaded.CROSSWALK_HORIZONTAL_MIN_LINES, 0)
        self.assertEqual(reloaded.CROSSWALK_CANNY_LOW_THRESHOLD, 90)
        self.assertEqual(reloaded.CROSSWALK_CANNY_HIGH_THRESHOLD, 175)
        self.assertEqual(reloaded.CROSSWALK_HOUGH_THRESHOLD, 24)
        self.assertFalse(reloaded.CW_OLD_METHOD)

        roi_editor_js = (
            Path(__file__).resolve().parents[1]
            / "stream" / "templates" / "simulator" / "js" / "_avis_roi.js"
        ).read_text(encoding="utf-8")
        self.assertIn(
            'const prefix=def.id==="SL"?"SIMULATOR_STOP_LINE_":def.id+"_"',
            roi_editor_js,
        )

    def test_roi_updates_reject_inverted_rectangles_before_mutation(self):
        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        config.RL_TOP_ROI = 0.15
        config.RL_BOTTOM_ROI = 0.85
        client = WebStreamer(config).app.test_client()

        response = client.post(
            "/update_conf",
            json={"RL_TOP_ROI": 0.90, "RL_BOTTOM_ROI": 0.80},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("TOP_ROI < BOTTOM_ROI", response.get_json()["message"])
        self.assertEqual(config.RL_TOP_ROI, 0.15)
        self.assertEqual(config.RL_BOTTOM_ROI, 0.85)

    def test_full_config_rejects_inverted_roi_geometry(self):
        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        client = WebStreamer(config).app.test_client()
        payload = client.get("/api/config/full").get_json()
        payload["values"]["RL_TOP_ROI"] = 0.9
        payload["values"]["RL_BOTTOM_ROI"] = 0.8

        response = client.post("/api/config/full", json=payload)
        self.assertEqual(response.status_code, 400)
        self.assertIn("TOP_ROI < BOTTOM_ROI", response.get_json()["message"])
        self.assertNotEqual(getattr(config, "RL_TOP_ROI", None), 0.9)
    def test_city_crosswalk_geometry_settings_save_and_reload_from_city_json(self):
        from utils.json_config import _load_into

        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        client = WebStreamer(config).app.test_client()
        settings = {
            "CROSSWALK_VERTICAL_MIN_LINES": 5,
            "CROSSWALK_HORIZONTAL_MIN_LINES": 2,
            "CW_OLD_METHOD": False,
            "CROSSWALK_CANNY_LOW_THRESHOLD": 92,
            "CROSSWALK_CANNY_HIGH_THRESHOLD": 172,
            "CROSSWALK_HOUGH_THRESHOLD": 26,
            "CROSSWALK_HOUGH_MIN_LINE_LENGTH": 9,
            "CROSSWALK_HOUGH_MAX_LINE_GAP": 8,
            "CROSSWALK_HORIZONTAL_ANGLE_TOLERANCE_DEG": 14.0,
            "CROSSWALK_VERTICAL_ANGLE_TOLERANCE_DEG": 9.0,
            "CROSSWALK_MIN_LINE_LENGTH_RATIO": 0.13,
            "CROSSWALK_MIN_LINE_LENGTH_PX": 13,
            "CROSSWALK_MIN_BOTTOM_DISTANCE_RATIO": 0.74,
        }
        response = client.post("/set_advanced", json=settings)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertTrue(response.get_json()["success"])
        for key, value in settings.items():
            self.assertEqual(getattr(config, key), value)

        profile_path = Path(self._stream_test_directory.name) / "city.json"
        persisted = json.loads(profile_path.read_text(encoding="utf-8"))
        for key, value in settings.items():
            self.assertEqual(persisted[key], value)

        defaults = {
            "CROSSWALK_VERTICAL_MIN_LINES": 6,
            "CROSSWALK_HORIZONTAL_MIN_LINES": 3,
            "CW_OLD_METHOD": True,
            "CROSSWALK_CANNY_LOW_THRESHOLD": 100,
            "CROSSWALK_CANNY_HIGH_THRESHOLD": 150,
            "CROSSWALK_HOUGH_THRESHOLD": 20,
            "CROSSWALK_HOUGH_MIN_LINE_LENGTH": 5,
            "CROSSWALK_HOUGH_MAX_LINE_GAP": 5,
            "CROSSWALK_HORIZONTAL_ANGLE_TOLERANCE_DEG": 30.0,
            "CROSSWALK_VERTICAL_ANGLE_TOLERANCE_DEG": 30.0,
            "CROSSWALK_MIN_LINE_LENGTH_RATIO": 0.10,
            "CROSSWALK_MIN_LINE_LENGTH_PX": 10,
            "CROSSWALK_MIN_BOTTOM_DISTANCE_RATIO": 0.70,
        }
        reloaded = types.SimpleNamespace(**defaults)
        _load_into(reloaded, str(profile_path))
        for key, value in settings.items():
            self.assertEqual(getattr(reloaded, key), value)

        invalid = client.post("/set_advanced", json={"CROSSWALK_CANNY_LOW_THRESHOLD": 200})
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(config.CROSSWALK_CANNY_LOW_THRESHOLD, 92)

        settings_template = (
            PYTHON_ROOT / "stream" / "templates" / "stream" / "partials" / "panels" / "_settings_lane.html"
        ).read_text(encoding="utf-8")
        for control_id in (
            "crosswalk_vertical_min_lines", "crosswalk_horizontal_min_lines",
            "crosswalk_horizontal_angle", "crosswalk_vertical_angle",
            "crosswalk_min_line_ratio", "crosswalk_min_line_px",
            "crosswalk_bottom_ratio", "crosswalk_canny_low", "crosswalk_canny_high",
            "crosswalk_hough_threshold", "crosswalk_hough_min_line", "crosswalk_hough_max_gap",
            "crosswalk_old_method",
        ):
            self.assertIn('id="' + control_id + '"', settings_template)
        workbench_js = (PYTHON_ROOT / "stream" / "static" / "stream-workbench.js").read_text(encoding="utf-8")
        self.assertIn("payload.CROSSWALK_HORIZONTAL_ANGLE_TOLERANCE_DEG", workbench_js)
        self.assertIn("payload.CROSSWALK_VERTICAL_ANGLE_TOLERANCE_DEG", workbench_js)
        settings_js = (PYTHON_ROOT / "stream" / "templates" / "stream" / "js" / "_settings_center.js").read_text(encoding="utf-8")
        self.assertIn("data-city-only-setting", settings_js)

    def test_full_config_accepts_zero_crosswalk_line_count_thresholds(self):
        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        client = WebStreamer(config).app.test_client()
        payload = client.get("/api/config/full").get_json()
        payload["advanced"]["CROSSWALK_VERTICAL_MIN_LINES"] = 0
        payload["advanced"]["CROSSWALK_HORIZONTAL_MIN_LINES"] = 0

        response = client.post("/api/config/full", json=payload)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertTrue(response.get_json()["success"])
        self.assertEqual(config.CROSSWALK_VERTICAL_MIN_LINES, 0)
        self.assertEqual(config.CROSSWALK_HORIZONTAL_MIN_LINES, 0)

    def test_roi_updates_reject_inverted_horizontal_edges(self):
        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        config.LL_LEFT_ROI = 0.2
        config.LL_RIGHT_ROI = 0.5
        client = WebStreamer(config).app.test_client()

        response = client.post(
            "/update_conf",
            json={"LL_LEFT_ROI": 0.75, "LL_RIGHT_ROI": 0.60},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("LEFT_ROI < RIGHT_ROI", response.get_json()["message"])
        self.assertEqual(config.LL_LEFT_ROI, 0.2)
        self.assertEqual(config.LL_RIGHT_ROI, 0.5)

    def test_raw_arduino_terminal_cannot_bypass_active_software_stop(self):
        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        config.WITHOUT_ARDUINO = False
        config.RUN_LVL = "STOP"

        class Connection:
            connected = True
            def __init__(self):
                self.commands = []
                self.faults = []
            def send_custom_command(self, command):
                self.commands.append(command)
                return True
            def firmware_faults_snapshot(self):
                return list(self.faults)

        connection = Connection()
        config.arduino_connection = connection
        client = WebStreamer(config).app.test_client()

        motion = client.post("/api/arduino-command", json={"command": "motor 180"})
        self.assertEqual(motion.status_code, 409)
        self.assertEqual(connection.commands, [])

        # Explicit stop remains usable while stopped; raw resume/motion commands do not.
        stop = client.post("/api/arduino-command", json={"command": "stop"})
        self.assertEqual(stop.status_code, 200)
        self.assertEqual(connection.commands, ["stop\n"])

        config.RUN_LVL = "MOVE"
        config.robot_controller = types.SimpleNamespace(
            motion_inhibited=True, motion_inhibit_reason="traffic_stop"
        )
        resume = client.post("/api/arduino-command", json={"command": "motion enable"})
        self.assertEqual(resume.status_code, 409)
        self.assertEqual(connection.commands, ["stop\n"])

        # A STOP can leave motion_inhibited false in a partial teardown path,
        # but the controller's explicit release-required latch still blocks raw motion.
        config.robot_controller = types.SimpleNamespace(
            motion_inhibited=False,
            _motion_release_required=True,
        )
        required_release = client.post(
            "/api/arduino-command", json={"command": "motor 100"}
        )
        self.assertEqual(required_release.status_code, 409)
        self.assertEqual(connection.commands, ["stop\n"])

        config.robot_controller = types.SimpleNamespace(
            motion_inhibited=False,
            _motion_release_required=False,
            connection=connection,
        )
        connection.faults = ["host_watchdog", "control_progress"]
        firmware_fault = client.post(
            "/api/arduino-command", json={"command": "motor 100"}
        )
        self.assertEqual(firmware_fault.status_code, 409)
        self.assertEqual(connection.commands, ["stop\n"])
        connection.faults = []

        # This lock must also work before the mode controller is constructed.
        config.robot_controller = None
        config.arduino_connection = connection
        connection.faults = ["host_watchdog"]
        early_runtime_fault = client.post(
            "/api/arduino-command", json={"command": "motor 100"}
        )
        self.assertEqual(early_runtime_fault.status_code, 409)
        self.assertEqual(connection.commands, ["stop\n"])
        connection.faults = []

        config.runtime_robot = types.SimpleNamespace(
            _crosswalk_stop_pending=True
        )
        crosswalk = client.post(
            "/api/arduino-command", json={"command": "motor 100"}
        )
        self.assertEqual(crosswalk.status_code, 409)
        self.assertEqual(connection.commands, ["stop\n"])

    def test_city_race_speed_settings_are_exposed_persisted_and_live(self):
        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        config.RUN_LVL = "STOP"
        config.SPEED = 175
        config.HARDCODE_SPEED = 220
        client = WebStreamer(config).app.test_client()

        snapshot = client.get("/api/config/full").get_json()
        self.assertEqual(snapshot["advanced"]["SPEED"], 175)
        self.assertEqual(snapshot["advanced"]["HARDCODE_SPEED"], 220)
        snapshot["advanced"]["SPEED"] = 184
        snapshot["advanced"]["HARDCODE_SPEED"] = 205

        response = client.post("/api/config/full", json=snapshot)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(config.SPEED, 184)
        self.assertEqual(config.HARDCODE_SPEED, 205)
        persisted = json.loads((Path(self._stream_test_directory.name) / "city.json").read_text(encoding="utf-8"))
        self.assertEqual(persisted["SPEED"], 184)
        self.assertEqual(persisted["HARDCODE_SPEED"], 205)

    def test_sign_detector_thresholds_are_independent_live_and_persisted(self):
        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        client = WebStreamer(config).app.test_client()

        defaults = client.get("/get_advanced").get_json()["advanced"]
        self.assertEqual(defaults["YOLO_CONFIDENCE_THRESHOLD"], 0.2)
        self.assertEqual(defaults["SVM_REJECTION_THRESHOLD"], 1.0)

        response = client.post(
            "/set_advanced",
            json={
                "YOLO_CONFIDENCE_THRESHOLD": 0.67,
                "SVM_REJECTION_THRESHOLD": 0.75,
            },
        )
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(config.YOLO_CONFIDENCE_THRESHOLD, 0.67)
        self.assertEqual(config.SVM_REJECTION_THRESHOLD, 0.75)
        persisted = json.loads(
            (Path(self._stream_test_directory.name) / "city.json").read_text(encoding="utf-8")
        )
        self.assertEqual(persisted["YOLO_CONFIDENCE_THRESHOLD"], 0.67)
        self.assertEqual(persisted["SVM_REJECTION_THRESHOLD"], 0.75)

        invalid_yolo = client.post(
            "/set_advanced", json={"YOLO_CONFIDENCE_THRESHOLD": 1.01}
        )
        self.assertEqual(invalid_yolo.status_code, 400)
        self.assertEqual(config.YOLO_CONFIDENCE_THRESHOLD, 0.67)
        invalid_svm = client.post(
            "/set_advanced", json={"SVM_REJECTION_THRESHOLD": 2.01}
        )
        self.assertEqual(invalid_svm.status_code, 400)
        self.assertEqual(config.SVM_REJECTION_THRESHOLD, 0.75)

        template = (
            PYTHON_ROOT / "stream" / "templates" / "stream" / "partials"
            / "panels" / "_settings_signs.html"
        ).read_text(encoding="utf-8")
        self.assertIn('id="yolo_confidence_threshold"', template)
        self.assertIn('id="svm_rejection_threshold"', template)
        workbench = (
            PYTHON_ROOT / "stream" / "static" / "stream-workbench.js"
        ).read_text(encoding="utf-8")
        self.assertIn("payload.YOLO_CONFIDENCE_THRESHOLD", workbench)
        self.assertIn("payload.SVM_REJECTION_THRESHOLD", workbench)

    def test_lane_loss_pulse_recovery_settings_are_stopped_only_and_bounded(self):
        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        config.RUN_LVL = "MOVE"
        config.SPEED = 175
        config.WITHOUT_ARDUINO = False
        config.LANE_LOSS_PULSE_RECOVERY_ENABLED = False
        config.LANE_LOSS_RECOVERY_PULSES = 20
        config.LANE_LOSS_RECOVERY_SPEED = 80
        config.LANE_LOSS_RECOVERY_NO_PROGRESS_TIMEOUT_S = 3.0
        config.LANE_LOSS_RECOVERY_MAX_DURATION_S = 30.0
        client = WebStreamer(config).app.test_client()

        settings = client.get("/get_advanced").get_json()["advanced"]
        self.assertFalse(settings["LANE_LOSS_PULSE_RECOVERY_ENABLED"])
        self.assertEqual(settings["LANE_LOSS_RECOVERY_PULSES"], 20)
        self.assertEqual(settings["LANE_LOSS_RECOVERY_SPEED"], 80)

        moving_edit = client.post(
            "/set_advanced",
            json={"LANE_LOSS_PULSE_RECOVERY_ENABLED": True},
        )
        self.assertEqual(moving_edit.status_code, 409)
        self.assertFalse(config.LANE_LOSS_PULSE_RECOVERY_ENABLED)

        config.RUN_LVL = "STOP"
        accepted = client.post(
            "/set_advanced",
            json={
                "LANE_LOSS_PULSE_RECOVERY_ENABLED": True,
                "LANE_LOSS_RECOVERY_PULSES": 35,
                "LANE_LOSS_RECOVERY_SPEED": 90,
                "LANE_LOSS_RECOVERY_NO_PROGRESS_TIMEOUT_S": 4.0,
                "LANE_LOSS_RECOVERY_MAX_DURATION_S": 25.0,
            },
        )
        self.assertEqual(accepted.status_code, 200, accepted.get_json())
        self.assertTrue(config.LANE_LOSS_PULSE_RECOVERY_ENABLED)
        self.assertEqual(config.LANE_LOSS_RECOVERY_PULSES, 35)
        self.assertEqual(config.LANE_LOSS_RECOVERY_SPEED, 90)

        too_fast = client.post(
            "/set_advanced",
            json={"LANE_LOSS_RECOVERY_SPEED": 176},
        )
        self.assertEqual(too_fast.status_code, 400)
        self.assertIn("no greater than", too_fast.get_json()["message"])
        self.assertEqual(config.LANE_LOSS_RECOVERY_SPEED, 90)

        invalid_watchdogs = client.post(
            "/set_advanced",
            json={
                "LANE_LOSS_RECOVERY_NO_PROGRESS_TIMEOUT_S": 10.0,
                "LANE_LOSS_RECOVERY_MAX_DURATION_S": 5.0,
            },
        )
        self.assertEqual(invalid_watchdogs.status_code, 400)
        self.assertEqual(config.LANE_LOSS_RECOVERY_NO_PROGRESS_TIMEOUT_S, 4.0)
        self.assertEqual(config.LANE_LOSS_RECOVERY_MAX_DURATION_S, 25.0)

        persisted = json.loads(
            (Path(self._stream_test_directory.name) / "city.json").read_text(encoding="utf-8")
        )
        self.assertTrue(persisted["LANE_LOSS_PULSE_RECOVERY_ENABLED"])
        self.assertEqual(persisted["LANE_LOSS_RECOVERY_PULSES"], 35)
        self.assertEqual(persisted["LANE_LOSS_RECOVERY_SPEED"], 90)

    def test_lane_policy_tuning_is_stopped_only_bounded_and_persisted(self):
        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        config.RUN_LVL = "MOVE"
        config.LANE_FRAME_MAX_AGE = 0.25
        config.LANE_LOSS_MAX_SECONDS = 0.2
        config.LANE_SINGLE_SPEED_FACTOR = 0.5
        config.LANE_LOSS_SPEED_FACTOR = 0.25
        config.LANE_RECOVERY_SPEED_STEP = 10
        config.LANE_RESUME_FULL_FRAMES = 4
        config.LANE_RESUME_SINGLE_FRAMES = 8
        config.LANE_STARTUP_MIN_SPEED = 80
        client = WebStreamer(config).app.test_client()

        settings = client.get("/get_advanced").get_json()["advanced"]
        self.assertEqual(settings["LANE_FRAME_MAX_AGE"], 0.25)
        self.assertEqual(settings["LANE_RESUME_FULL_FRAMES"], 4)
        self.assertEqual(settings["LANE_STARTUP_MIN_SPEED"], 80)

        moving_edit = client.post(
            "/set_advanced", json={"LANE_SINGLE_SPEED_FACTOR": 0.8}
        )
        self.assertEqual(moving_edit.status_code, 409)
        self.assertEqual(config.LANE_SINGLE_SPEED_FACTOR, 0.5)

        config.RUN_LVL = "STOP"
        accepted = client.post(
            "/set_advanced",
            json={
                "LANE_FRAME_MAX_AGE": 0.3,
                "LANE_LOSS_MAX_SECONDS": 0.15,
                "LANE_SINGLE_SPEED_FACTOR": 0.6,
                "LANE_LOSS_SPEED_FACTOR": 0.2,
                "LANE_RECOVERY_SPEED_STEP": 14,
                "LANE_RESUME_FULL_FRAMES": 5,
                "LANE_RESUME_SINGLE_FRAMES": 9,
                "LANE_STARTUP_MIN_SPEED": 70,
            },
        )
        self.assertEqual(accepted.status_code, 200, accepted.get_json())
        self.assertEqual(config.LANE_FRAME_MAX_AGE, 0.3)
        self.assertEqual(config.LANE_RESUME_FULL_FRAMES, 5)
        self.assertEqual(config.LANE_STARTUP_MIN_SPEED, 70)

        invalid = client.post(
            "/set_advanced",
            json={"LANE_LOSS_SPEED_FACTOR": 1.1},
        )
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(config.LANE_LOSS_SPEED_FACTOR, 0.2)

        persisted = json.loads(
            (Path(self._stream_test_directory.name) / "city.json").read_text(encoding="utf-8")
        )
        self.assertEqual(persisted["LANE_FRAME_MAX_AGE"], 0.3)
        self.assertEqual(persisted["LANE_RESUME_FULL_FRAMES"], 5)
        self.assertEqual(persisted["LANE_STARTUP_MIN_SPEED"], 70)

    def test_servo_direction_is_stopped_only_and_updates_live_controller(self):
        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        config.RUN_LVL = "MOVE"
        config.SERVO_DIRECTION = "ltr"
        controller = types.SimpleNamespace(servo_direction="ltr", pid=None)
        config.robot_controller = controller
        client = WebStreamer(config).app.test_client()

        rejected = client.post("/set_advanced", json={"SERVO_DIRECTION": "rtl"})
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(config.SERVO_DIRECTION, "ltr")
        self.assertEqual(controller.servo_direction, "ltr")

        config.RUN_LVL = "STOP"
        applied = client.post("/set_advanced", json={"SERVO_DIRECTION": "rtl"})
        self.assertEqual(applied.status_code, 200, applied.get_json())
        self.assertEqual(config.SERVO_DIRECTION, "rtl")
        self.assertEqual(controller.servo_direction, "rtl")

    def test_reverse_braking_is_mode_specific_stopped_only_and_synced(self):
        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        config.RUN_LVL = "MOVE"
        config.WITHOUT_ARDUINO = False
        config.REVERSE_BRAKING_ENABLED = False

        class FakeReverseBrakingController:
            def __init__(self):
                self.sync_calls = []

            def sync_reverse_braking(self, force=False):
                self.sync_calls.append((bool(config.REVERSE_BRAKING_ENABLED), force))
                return True

        config.robot_controller = FakeReverseBrakingController()
        client = WebStreamer(config).app.test_client()
        self.assertFalse(client.get("/get_advanced").get_json()["advanced"]["REVERSE_BRAKING_ENABLED"])

        moving_edit = client.post(
            "/set_advanced",
            json={"REVERSE_BRAKING_ENABLED": True},
        )
        self.assertEqual(moving_edit.status_code, 409)
        self.assertFalse(config.REVERSE_BRAKING_ENABLED)
        self.assertEqual(config.robot_controller.sync_calls, [])

        config.RUN_LVL = "STOP"
        enabled = client.post(
            "/set_advanced",
            json={"REVERSE_BRAKING_ENABLED": True},
        )
        self.assertEqual(enabled.status_code, 200, enabled.get_json())
        self.assertTrue(config.REVERSE_BRAKING_ENABLED)
        self.assertEqual(config.robot_controller.sync_calls[-1], (True, True))

        persisted_city = json.loads(
            (Path(self._stream_test_directory.name) / "city.json").read_text(encoding="utf-8")
        )
        self.assertTrue(persisted_city["REVERSE_BRAKING_ENABLED"])

        disabled = client.post(
            "/set_advanced",
            json={"REVERSE_BRAKING_ENABLED": False},
        )
        self.assertEqual(disabled.status_code, 200, disabled.get_json())
        self.assertFalse(config.REVERSE_BRAKING_ENABLED)
        self.assertEqual(config.robot_controller.sync_calls[-1], (False, True))

        race = self.make_config()
        race.MODE = "race"
        race.STREAM_ALLOW_CONTROL = True
        race.RUN_LVL = "STOP"
        race.WITHOUT_ARDUINO = False
        race.REVERSE_BRAKING_ENABLED = False
        race.robot_controller = FakeReverseBrakingController()
        race_client = WebStreamer(race).app.test_client()
        self.assertFalse(
            race_client.get("/get_advanced").get_json()["advanced"]["REVERSE_BRAKING_ENABLED"]
        )
        race_enabled = race_client.post(
            "/set_advanced",
            json={"REVERSE_BRAKING_ENABLED": True},
        )
        self.assertEqual(race_enabled.status_code, 200, race_enabled.get_json())
        persisted_race = json.loads(
            (Path(self._stream_test_directory.name) / "race.json").read_text(encoding="utf-8")
        )
        self.assertTrue(persisted_race["REVERSE_BRAKING_ENABLED"])

    def test_lane_speed_change_requires_software_stop(self):
        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        config.RUN_LVL = "MOVE"
        config.SPEED = 175
        config.HARDCODE_SPEED = 220
        client = WebStreamer(config).app.test_client()
        snapshot = client.get("/api/config/full").get_json()
        snapshot["advanced"]["SPEED"] = 190

        response = client.post("/api/config/full", json=snapshot)
        self.assertEqual(response.status_code, 400)
        self.assertIn("RUN_LVL=STOP", response.get_json()["message"])
        self.assertEqual(config.SPEED, 175)

    def test_stream_settings_search_indexes_and_opens_modal_controls(self):
        search_js = (PYTHON_ROOT / "stream" / "templates" / "stream" / "js" / "_settings_search.js").read_text(encoding="utf-8")
        maneuver_js = (PYTHON_ROOT / "stream" / "templates" / "stream" / "js" / "_maneuver_dialogs.js").read_text(encoding="utf-8")
        motion_panel = (PYTHON_ROOT / "stream" / "templates" / "stream" / "partials" / "panels" / "_settings_motion.html").read_text(encoding="utf-8")
        safety_panel = (PYTHON_ROOT / "stream" / "templates" / "stream" / "partials" / "panels" / "_settings_safety.html").read_text(encoding="utf-8")
        settings_center = (PYTHON_ROOT / "stream" / "templates" / "stream" / "js" / "_settings_center.js").read_text(encoding="utf-8")
        workbench = (PYTHON_ROOT / "stream" / "static" / "stream-workbench.js").read_text(encoding="utf-8")

        self.assertIn("ext_pid_settings_dialog", search_js)
        self.assertIn("openPidConfigDialog", search_js)
        self.assertIn("ext_maneuver_settings_dialog", search_js)
        self.assertIn("openManeuverConfigDialog", search_js)
        self.assertIn("maneuverHardcodeSpeed", maneuver_js)
        self.assertIn("HARDCODE_SPEED", maneuver_js)
        self.assertIn("pwm:maneuverHardcodeSpeed", maneuver_js)
        self.assertIn("ext_motion_speed", motion_panel)
        self.assertIn('id="ext_reverse_braking_enabled"', safety_panel)
        self.assertIn("ext_reverse_braking_enabled:", settings_center)
        self.assertIn("safety-reverse-braking", workbench)
        self.assertIn("REVERSE_BRAKING_ENABLED", workbench)
        self.assertIn("async function navigateToPaletteSetting(entry)", search_js)

        lane_loss_panel = (
            PYTHON_ROOT / "stream" / "templates" / "stream" / "partials"
            / "panels" / "_settings_safety.html"
        ).read_text(encoding="utf-8")
        for control_id in (
            "ext_lane_loss_recovery_enabled",
            "ext_lane_loss_recovery_pulses",
            "ext_lane_loss_recovery_speed",
            "ext_lane_loss_recovery_no_progress",
            "ext_lane_loss_recovery_max_duration",
        ):
            with self.subTest(control_id=control_id):
                self.assertIn(f'id="{control_id}"', lane_loss_panel)
                self.assertIn(f"{control_id}:", settings_center)
        self.assertIn("safety-lane-loss", workbench)
        self.assertIn("safety-lane-policy", workbench)
        self.assertIn("RACE_FRONT_SENSOR_GUARD_ENABLED", workbench)
        self.assertIn("LANE_LOSS_RECOVERY_PULSES", workbench)

    def test_city_lane_loss_continuation_is_deprecated_hidden_and_rejected(self):
        city = self.make_config()
        city.STREAM_ALLOW_CONTROL = True
        city.CITY_CONTINUE_ON_LANE_LOSS = True
        city.CITY_FRONT_SENSOR_GUARD_ENABLED = False
        city.CITY_LANE_SAFETY_STOP_ENABLED = False
        city.CONFIDENCE_AWARE_ENABLED = False
        city.RUN_LVL = "STOP"

        class FakeFrontSensorController:
            def __init__(self):
                self.sync_calls = []

            def sync_front_sensor_guard(self, force=False):
                self.sync_calls.append(
                    (bool(getattr(city, "CITY_FRONT_SENSOR_GUARD_ENABLED", True)), force)
                )
                return True

        city.robot_controller = FakeFrontSensorController()
        city_client = WebStreamer(city).app.test_client()

        advanced = city_client.get("/get_advanced").get_json()["advanced"]
        self.assertNotIn("CITY_CONTINUE_ON_LANE_LOSS", advanced)
        self.assertFalse(advanced["CITY_FRONT_SENSOR_GUARD_ENABLED"])

        rejected = city_client.post(
            "/set_advanced",
            json={"CITY_CONTINUE_ON_LANE_LOSS": True},
        )
        self.assertEqual(rejected.status_code, 409, rejected.get_json())
        self.assertTrue(city.CITY_CONTINUE_ON_LANE_LOSS)

        sensor_changed = city_client.post(
            "/set_advanced",
            json={"CITY_FRONT_SENSOR_GUARD_ENABLED": True},
        )
        self.assertEqual(sensor_changed.status_code, 200, sensor_changed.get_json())
        self.assertTrue(city.CITY_FRONT_SENSOR_GUARD_ENABLED)
        self.assertTrue(sensor_changed.get_json()["advanced"]["CITY_FRONT_SENSOR_GUARD_ENABLED"])
        self.assertEqual(city.robot_controller.sync_calls[-1], (True, True))
        persisted = json.loads(
            (Path(self._stream_test_directory.name) / "city.json").read_text(encoding="utf-8")
        )
        self.assertTrue(persisted["CITY_FRONT_SENSOR_GUARD_ENABLED"])

        motion_panel = (
            PYTHON_ROOT / "stream" / "templates" / "stream" / "partials"
            / "panels" / "_settings_motion.html"
        ).read_text(encoding="utf-8")
        safety_panel = (
            PYTHON_ROOT / "stream" / "templates" / "stream" / "partials"
            / "panels" / "_settings_safety.html"
        ).read_text(encoding="utf-8")
        settings_js = (
            PYTHON_ROOT / "stream" / "templates" / "stream" / "js"
            / "_settings_center.js"
        ).read_text(encoding="utf-8")
        workbench_js = (
            PYTHON_ROOT / "stream" / "static" / "stream-workbench.js"
        ).read_text(encoding="utf-8")
        self.assertNotIn('id="ext_city_continue_on_lane_loss"', motion_panel)
        self.assertIn('id="ext_city_front_sensor_guard_enabled"', safety_panel)
        self.assertIn('id="ext_city_lane_safety_stop_enabled"', safety_panel)
        self.assertIn('id="ext_confidence_aware_enabled"', safety_panel)
        self.assertIn("CITY_FRONT_SENSOR_GUARD_ENABLED", workbench_js)
        self.assertNotIn("motion-lane-loss", settings_js)

        race = self.make_config()
        race.MODE = "race"
        race.STREAM_ALLOW_CONTROL = True
        race.RUN_LVL = "STOP"
        race.RACE_LANE_SAFETY_STOP_ENABLED = True
        race.RACE_FRONT_SENSOR_GUARD_ENABLED = True
        race.CONFIDENCE_AWARE_ENABLED = False
        race.ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED = False
        race_client = WebStreamer(race).app.test_client()
        race_advanced = race_client.get("/get_advanced").get_json()["advanced"]
        self.assertNotIn("CITY_CONTINUE_ON_LANE_LOSS", race_advanced)
        self.assertNotIn("CITY_FRONT_SENSOR_GUARD_ENABLED", race_advanced)
        self.assertTrue(race_advanced["RACE_LANE_SAFETY_STOP_ENABLED"])
        self.assertTrue(race_advanced["RACE_FRONT_SENSOR_GUARD_ENABLED"])
        self.assertIn("CONFIDENCE_AWARE_ENABLED", race_advanced)
        self.assertIn("ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED", race_advanced)
        rejected = race_client.post(
            "/set_advanced",
            json={"CITY_FRONT_SENSOR_GUARD_ENABLED": True},
        )
        self.assertEqual(rejected.status_code, 400)

    def test_remote_stream_bind_is_rejected_without_credentials(self):
        config = self.make_config()
        config.STREAM_HOST = "0.0.0.0"

        with self.assertRaisesRegex(RuntimeError, "STREAM_USERNAME and STREAM_PASSWORD"):
            WebStreamer(config)

    def test_remote_stream_bind_requires_login_and_allows_valid_session(self):
        config = self.make_config()
        config.STREAM_HOST = "0.0.0.0"
        with patch.dict(os.environ, {
            "STREAM_USERNAME": "robot-operator",
            "STREAM_PASSWORD": "a-long-test-only-password",
        }):
            streamer = WebStreamer(config)
            client = streamer.app.test_client()

            unauthenticated = client.get("/api/config/full")
            self.assertEqual(unauthenticated.status_code, 401)

            login = client.get("/login")
            self.assertEqual(login.status_code, 200)
            response = client.post(
                "/login",
                data={
                    "username": "robot-operator",
                    "password": "a-long-test-only-password",
                },
                headers={"Origin": "http://localhost"},
            )
            self.assertEqual(response.status_code, 302)

            authenticated = client.get("/api/config/full")
            self.assertEqual(authenticated.status_code, 200)
            self.assertTrue(authenticated.get_json()["controls_enabled"] is False)

    def test_stream_api_handlers_are_split_into_modules_without_changing_routes(self):
        streamer = WebStreamer(self.make_config())

        self.assertEqual(WebStreamer.update_conf.__module__, "stream.controls_api")
        self.assertEqual(WebStreamer.full_config.__module__, "stream.configuration_api")
        self.assertEqual(WebStreamer.workspace_api.__module__, "stream.workspace_api")
        self.assertEqual(WebStreamer.mode.__module__, "stream.runtime_api")
        self.assertEqual(WebStreamer.index.__module__, "stream.pages_api")
        self.assertEqual(WebStreamer.video_feed.__module__, "stream.media_api")

        registered = {(rule.rule, rule.endpoint) for rule in streamer.app.url_map.iter_rules()}
        expected = {
            ("/", "index"),
            ("/update_conf", "update_conf"),
            ("/get_values", "get_values"),
            ("/get_advanced", "get_advanced"),
            ("/set_advanced", "set_advanced"),
            ("/get_ui", "get_ui"),
            ("/set_ui", "set_ui"),
            ("/video_feed_frame", "video_feed_frame"),
            ("/video_feed", "video_feed"),
            ("/api/stream/quality", "stream_quality_api"),
            ("/api/mode", "mode"),
            ("/api/arduino-output", "arduino_output"),
            ("/api/health", "health"),
            ("/api/config/full", "full_config"),
            ("/api/config/history", "config_history"),
            ("/api/config/presets", "config_presets"),
            ("/api/workspace", "workspace_api"),
            ("/api/logs", "server_logs"),
            ("/api/traffic-lights", "traffic_lights_api"),
            ("/api/race", "race_status_api"),
            ("/api/camera/settings", "camera_settings_api"),
            ("/api/camera/calibrations", "camera_calibrations_api"),
            ("/api/processing-rate", "processing_rate_api"),
            ("/api/safety", "safety_api"),
            ("/api/sign-requests", "sign_requests_api"),
            ("/api/stream-control/stop", "stop_stream_api"),
            ("/api/features", "features_api"),
            ("/encoder-map", "encoder_map_page"),
            ("/api/encoder-map", "encoder_map_api"),
            ("/api/encoder-map/reset-origin", "encoder_map_reset_origin"),
            ("/take_picture", "take_picture"),
            ("/toggle_record", "toggle_record"),
            ("/freeze_frame", "freeze_frame"),
            ("/unfreeze_frame", "unfreeze_frame"),
        }
        self.assertTrue(expected.issubset(registered))

        config = self.make_config()
        config.ENCODER_MAP_ENABLED = True
        response = WebStreamer(config).app.test_client().get("/encoder-map")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Estimated Odometry", response.get_data(as_text=True))

    def test_stream_exit_stops_only_stream_server_and_requires_controls(self):
        import threading

        config = self.make_config()
        config.RUN_LVL = "MOVE"
        client = WebStreamer(config).app.test_client()

        denied = client.post("/api/stream-control/stop", json={"action": "stop"})
        self.assertEqual(denied.status_code, 403)
        self.assertTrue(config.STREAM)
        self.assertEqual(config.RUN_LVL, "MOVE")

        class FakeServer:
            def __init__(self):
                self.shutdown_called = threading.Event()

            def shutdown(self):
                self.shutdown_called.set()

        config.STREAM_ALLOW_CONTROL = True
        server = FakeServer()
        config.stream_server = server
        response = client.post("/api/stream-control/stop", json={"action": "stop"})
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload["success"])
        self.assertTrue(payload["shutdown_started"])
        self.assertTrue(payload["robot_runtime_continues"])
        self.assertFalse(config.STREAM)
        self.assertTrue(config.stream_shutdown_requested)
        self.assertEqual(config.RUN_LVL, "MOVE")
        response.close()
        self.assertTrue(server.shutdown_called.wait(timeout=1.0))

    def test_exit_stream_has_a_custom_confirmation_dialog_and_endpoint_binding(self):
        stream_dir = PYTHON_ROOT / "stream"
        core = self.read_stream_runtime_js_source()
        extensions = self.read_stream_extension_modules()
        template = self.read_stream_template_source()
        css = self.read_stream_css_source()

        self.assertIn('data-action="exit-stream"', template)
        self.assertIn('id="ext_stream_exit_dialog"', template)
        self.assertIn('id="ext_stream_exit_confirm"', template)
        self.assertIn("The robot’s main City/Race loop", template)
        self.assertIn("case 'exit-stream'", core)
        self.assertIn("window.openStreamExitDialog=openStreamExitDialog", extensions)
        self.assertIn("nativeFetch('/api/stream-control/stop'", extensions)
        self.assertIn("STREAM is now false in this running process", extensions)
        self.assertIn(".menu-dropdown button.menu-danger", css)
        self.assertIn("window.location.replace('about:blank')", extensions)

        # Check the page as Flask actually renders it, not just source templates.
        live_config = self.make_config()
        live_config.STREAM_ALLOW_CONTROL = True
        rendered = WebStreamer(live_config).app.test_client().get("/")
        self.assertEqual(rendered.status_code, 200)
        rendered_html = rendered.get_data(as_text=True)
        self.assertIn('data-action="exit-stream"', rendered_html)
        self.assertIn("Exit · Stop Stream Server…", rendered_html)

    def test_fullscreen_exit_uses_a_complete_minimize_icon(self):
        stream_dir = PYTHON_ROOT / "stream"
        template = self.read_stream_template_source()
        core = self.read_stream_runtime_js_source()

        self.assertIn(
            'd="M8 3v5H3M21 8h-5V3M3 16h5v5M16 21v-5h5"',
            template,
        )
        self.assertIn("collapseIcon.style.display=active?'':'none'", core)

    def test_event_console_supports_bounded_pointer_and_keyboard_resize(self):
        stream_dir = PYTHON_ROOT / "stream"
        extensions = self.read_stream_extension_modules()
        template = self.read_stream_template_source()
        css = self.read_stream_css_source()

        self.assertIn('id="console_resize_handle"', template)
        self.assertIn('role="separator" aria-orientation="horizontal"', template)
        self.assertIn('function initializeConsoleResize()', extensions)
        self.assertIn("handle.addEventListener('pointerdown'", extensions)
        self.assertIn("handle.addEventListener('pointermove'", extensions)
        self.assertIn("event.key==='ArrowUp'", extensions)
        self.assertIn("event.key==='ArrowDown'", extensions)
        self.assertIn("event.key==='Home'", extensions)
        self.assertIn("event.key==='End'", extensions)
        self.assertIn("function closedHeight(bounds)", extensions)
        self.assertIn("const requested=startHeight-(event.clientY-startY)", extensions)
        self.assertIn("if(requested<=closed)", extensions)
        self.assertIn("toggleOpen(false)", extensions)
        self.assertIn("toggleOpen(true)", extensions)
        self.assertIn("Drag upward to open and downward to close.", template)
        self.assertIn("repeating-linear-gradient(to right, #607d98 0 5px, transparent 5px 9px)", css)
        self.assertNotIn(".bottom-console:not(.console-open) .console-resize-handle span {", css)
        self.assertIn("shortLandscape?200:(mobile?360:520)", extensions)
        self.assertIn(".bottom-console:not(.console-open) {\n  height: 42px;", css)
        self.assertNotIn(".bottom-console:not(.console-open) .console-resize-handle { display: none; }", css)
        self.assertIn("initializeConsoleResize();", extensions)
        self.assertIn(".bottom-console.console-resizing", css)
        self.assertIn("max-height: min(62dvh, 520px)", css)
        self.assertIn("max-height: min(55dvh, 360px)", css)
        self.assertIn("max-height: min(42dvh, 200px)", css)

    def test_diagnostics_export_warns_and_requires_confirmation(self):
        stream_dir = PYTHON_ROOT / "stream"
        workbench = (stream_dir / "static" / "stream-workbench.js").read_text(encoding="utf-8")
        template = self.read_stream_template_source()
        self.assertIn("if(!confirm('Diagnostics ZIP always includes '", workbench)
        self.assertIn("include_frame:includeFrame", workbench)
        self.assertIn("include_stages:includeStages", workbench)
        self.assertIn('id="wb_diagnostics_include_frame"', template)
        self.assertIn('id="wb_diagnostics_include_stages"', template)
        self.assertIn("redaction is best-effort, not anonymization", template)

    def _diagnostic_test_image_data_url(self):
        import base64
        import cv2

        ok, encoded = cv2.imencode(".jpg", np.zeros((16, 24, 3), dtype=np.uint8))
        self.assertTrue(ok)
        return "data:image/jpeg;base64," + base64.b64encode(encoded.tobytes()).decode("ascii")

    def test_diagnostic_bundle_respects_image_options_and_redacts_logs(self):
        import zipfile
        from collections import deque

        import stream

        streamer = WebStreamer(self.make_config())
        client = streamer.app.test_client()
        image_url = self._diagnostic_test_image_data_url()
        recent_logs = deque([{
            "timestamp": 1.0,
            "level": "WARNING",
            "logger": "stream",
            "message": "request failed token=diagnostic-test-secret",
        }])

        with patch.object(stream, "_STREAM_LOGS", recent_logs):
            text_only = client.post("/api/diagnostics/bundle", json={
                "include_frame": False,
                "include_stages": False,
                "frame": image_url,
                "stages": {"preview": image_url},
            })
            self.assertEqual(text_only.status_code, 200, text_only.data[:200])
            with zipfile.ZipFile(io.BytesIO(text_only.data)) as archive:
                self.assertEqual(archive.namelist(), ["diagnostic.json"])
                snapshot = json.loads(archive.read("diagnostic.json").decode("utf-8"))
            self.assertTrue(snapshot["export_options"]["images_omitted"])
            self.assertFalse(snapshot["export_options"]["camera_frame_included"])
            self.assertEqual(snapshot["export_options"]["vision_stage_images_included"], [])
            self.assertNotIn("diagnostic-test-secret", json.dumps(snapshot))
            self.assertIn("[REDACTED]", json.dumps(snapshot))

            frame_only = client.post("/api/diagnostics/bundle", json={
                "include_frame": True,
                "include_stages": False,
                "frame": image_url,
                "stages": {"preview": image_url},
            })
            self.assertEqual(frame_only.status_code, 200, frame_only.data[:200])
            with zipfile.ZipFile(io.BytesIO(frame_only.data)) as archive:
                self.assertIn("current_frame.jpg", archive.namelist())
                self.assertFalse(any(name.startswith("vision_stages/") for name in archive.namelist()))
                frame = archive.read("current_frame.jpg")
            self.assertTrue(frame.startswith(b"\xff\xd8"))

            stages_only = client.post("/api/diagnostics/bundle", json={
                "include_frame": False,
                "include_stages": True,
                "frame": image_url,
                "stages": {"preview": image_url},
            })
            self.assertEqual(stages_only.status_code, 200, stages_only.data[:200])
            with zipfile.ZipFile(io.BytesIO(stages_only.data)) as archive:
                names = archive.namelist()
                self.assertIn("vision_stages/preview.jpg", names)
                self.assertNotIn("current_frame.jpg", names)

    def test_diagnostic_bundle_rejects_invalid_json_options_images_and_stage_names(self):
        client = WebStreamer(self.make_config()).app.test_client()
        image_url = self._diagnostic_test_image_data_url()

        invalid_json_shape = client.post(
            "/api/diagnostics/bundle", data="[]", content_type="application/json"
        )
        self.assertEqual(invalid_json_shape.status_code, 400)

        invalid_flags = client.post("/api/diagnostics/bundle", json={"include_frame": "yes"})
        self.assertEqual(invalid_flags.status_code, 400)

        bad_frame = client.post("/api/diagnostics/bundle", json={
            "include_frame": True, "frame": "data:image/jpeg;base64,not-valid",
        })
        self.assertEqual(bad_frame.status_code, 400)

        bad_stage_name = client.post("/api/diagnostics/bundle", json={
            "include_stages": True, "stages": {"../camera": image_url},
        })
        self.assertEqual(bad_stage_name.status_code, 400)

        too_many_stages = client.post("/api/diagnostics/bundle", json={
            "include_stages": True, "stages": {"stage_" + str(i): image_url for i in range(13)},
        })
        self.assertEqual(too_many_stages.status_code, 400)

    def test_workspace_keyboard_shortcuts_and_command_search_are_complete(self):
        stream_dir = PYTHON_ROOT / "stream"
        settings_shortcuts = (stream_dir / "templates" / "stream" / "js" / "_settings_center.js").read_text(encoding="utf-8")
        shortcut_dialog = (stream_dir / "templates" / "stream" / "partials" / "_dialogs.html").read_text(encoding="utf-8")
        workspace_canvas = (stream_dir / "templates" / "stream" / "partials" / "_workspace_canvas.html").read_text(encoding="utf-8")
        menubar_html = (stream_dir / "templates" / "stream" / "partials" / "_menubar.html").read_text(encoding="utf-8")
        base_css = (stream_dir / "static" / "css" / "stream-base.css").read_text(encoding="utf-8")
        command_palette = (stream_dir / "templates" / "stream" / "js" / "_command_palette.js").read_text(encoding="utf-8")
        extensions = self.read_stream_extension_modules()
        template = self.read_stream_template_source()
        css = self.read_stream_css_source()
        core = self.read_stream_runtime_js_source()

        for menu_id, mnemonic in (("file", "F"), ("edit", "E"), ("view", "V"), ("tools", "T"), ("help", "H")):
            self.assertIn('data-menu-id="' + menu_id + '"', template)
            self.assertIn('<span class="menu-mnemonic">' + mnemonic + '</span>', template)

        for code in ("KeyP", "KeyC", "KeyW", "KeyS", "KeyA", "KeyD", "KeyR"):
            self.assertIn("'" + code + "'", extensions)
        for code, menu_id in (("KeyF", "file"), ("KeyE", "edit"), ("KeyV", "view"), ("KeyT", "tools"), ("KeyH", "help")):
            self.assertIn(code + ":'" + menu_id + "'", extensions)
        self.assertIn("function installWorkspaceKeyboardShortcuts()", extensions)
        self.assertIn("event.preventDefault();event.stopPropagation();", extensions)
        self.assertIn("function focusPanelNavigation()", extensions)
        self.assertIn("function adjustSettingsPanelWidth(direction)", extensions)
        self.assertIn("function changeConsoleHeight(direction)", extensions)
        self.assertIn("event.code==='Backquote'", settings_shortcuts)
        self.assertIn("if(isOpen)closeSettingsCenter();else openSettingsCenter();", settings_shortcuts)
        self.assertNotIn("e.code==='Backquote'", core)
        self.assertIn("Open / close Settings center", shortcut_dialog)
        self.assertIn("Ctrl + Backtick can still close Settings", shortcut_dialog)
        self.assertIn("Open Terminal with a second Ctrl+K; close Terminal with Ctrl+K while it is open", shortcut_dialog)
        self.assertIn('<kbd>Ctrl</kbd><kbd>Alt</kbd><kbd>C</kbd>', shortcut_dialog)
        self.assertNotIn("Ctrl+Backtick", shortcut_dialog)
        self.assertIn("Toggle robot motion (STOP / confirmed resume)", shortcut_dialog)
        self.assertIn("Event Console · Ctrl+Alt+C", workspace_canvas)
        self.assertIn("Ctrl+Alt+C','open close events log console'", command_palette)
        self.assertIn("refresh-config','Ctrl+Alt+R'", extensions)
        for shortcut in ("Ctrl", "Shift", "Alt", "Ctrl", "Alt", "F1"):
            self.assertIn('<kbd>' + shortcut + '</kbd>', menubar_html)
        for action, shortcut in (
            ('id="open-settings-center"', '<kbd>Ctrl</kbd><kbd>`</kbd>'),
            ('data-action="export-config"', '<kbd>Ctrl</kbd><kbd>Shift</kbd><kbd>E</kbd>'),
            ('data-action="refresh-config"', '<kbd>Ctrl</kbd><kbd>Alt</kbd><kbd>R</kbd>'),
            ('data-action="zoom-in"', '<kbd>+</kbd>'),
            ('data-action="zoom-out"', '<kbd>−</kbd>'),
            ('data-action="fit-view"', '<kbd>0</kbd>'),
            ('data-action="toggle-fullscreen"', '<kbd>F</kbd>'),
            ('data-action="toggle-overlays"', '<kbd>O</kbd>'),
            ('data-action="toggle-console"', '<kbd>Ctrl</kbd><kbd>Alt</kbd><kbd>C</kbd>'),
            ('data-action="toggle-properties"', '<kbd>Ctrl</kbd><kbd>Alt</kbd><kbd>P</kbd>'),
            ('data-action="tool-select"', '<kbd>V</kbd>'),
            ('data-action="tool-pan"', '<kbd>H</kbd>'),
            ('data-action="help"', '<kbd>F1</kbd>'),
        ):
            button = menubar_html.split(action, 1)[1].split('</button>', 1)[0]
            self.assertIn(shortcut, button, action)
        self.assertIn(".menu-dropdown button{", base_css)
        self.assertIn(".menu-shortcut kbd{", base_css)
        self.assertNotIn("menu-shortcut", menubar_html.split('data-action="import-config"', 1)[1].split('</button>', 1)[0])
        self.assertIn("matchedCommands=commands.filter(function(entry){return !query||paletteNormalize(entry[0]+' '+entry[2]+' '+(entry[3]||'')).includes(query);})", extensions)
        self.assertIn("app-menubar.shortcuts-visible .menu-mnemonic", css)
        self.assertIn("Focus panel navigation; use ↑/↓, Space or Enter", template)
        self.assertIn("Increase / decrease console height by one step", template)
        self.assertIn("Refresh configuration values &amp; advanced settings", template)

        # Catch stale element IDs that would throw during extension startup and
        # prevent all later command-palette and keyboard listeners from binding.
        import re
        template_ids = set(re.findall(r'\bid=["\']([^"\']+)["\']', template))
        handler_ids = set(re.findall(
            r"""\$\(['"]([A-Za-z][A-Za-z0-9_-]*)['"]\)\s*\.(?:onclick|onchange|oninput|addEventListener)\b""",
            extensions,
        ))
        self.assertFalse(
            handler_ids - template_ids,
            "Stream extension binds event handlers to missing template IDs: "
            + ", ".join(sorted(handler_ids - template_ids)),
        )
        self.assertIn('id="ext_config_file"', template)
        self.assertIn('data-action="import-config"', template)
        self.assertIn("case 'import-config':", core)
        self.assertNotIn("$('ext_export_config').onclick", extensions)
        self.assertNotIn("$('ext_undo').onclick=doUndo", extensions)

    def test_command_terminal_has_registered_commands_completion_and_ctrl_k_handoff(self):
        stream_dir = PYTHON_ROOT / "stream"
        terminal_js = (stream_dir / "templates" / "stream" / "js" / "_command_terminal.js").read_text(encoding="utf-8")
        terminal_html = (stream_dir / "templates" / "stream" / "partials" / "_command_terminal.html").read_text(encoding="utf-8")
        extension = "\n".join((stream_dir / "templates" / "stream" / "js" / name).read_text(encoding="utf-8") for name in (
            "_command_palette.js", "_command_terminal.js", "_workspace_extension.js",
        ))
        css = (stream_dir / "static" / "css" / "stream-command-terminal.css").read_text(encoding="utf-8")
        for command in (
            "robot.status", "robot.stop", "robot.resume", "arduino.status",
            "arduino.auto", "arduino.enable", "arduino.disable", "arduino.send",
            "config.list", "config.get", "config.set", "panel",
            "camera.freeze", "camera.live",
        ):
            self.assertIn("name:'" + command + "'", terminal_js)
        self.assertIn("SEND_AUTOMATIC_ARDUINO_COMMANDS:!!enabled", terminal_js)
        self.assertIn("'/set_advanced'", terminal_js)
        self.assertIn("<kbd>Ctrl</kbd>+<kbd>Space</kbd>", terminal_html)
        self.assertIn("ext_terminal_ghost_suffix", terminal_html)
        self.assertIn("event.code==='Space'", terminal_js)
        self.assertIn("if(terminalOpen){closeCommandTerminal();return;}", extension)
        self.assertIn("if(quickFindOpen){closeCommandPalette();openCommandTerminal();return;}", extension)
        self.assertIn("const terminalOpen=!!(window.isStreamCommandTerminalOpen&&window.isStreamCommandTerminalOpen())", extension)
        self.assertIn("if(window.isStreamSettingsCenterOpen&&window.isStreamSettingsCenterOpen())", extension)
        self.assertIn("document.activeElement===settingsSearch){openCommandTerminal();return;}", extension)
        self.assertIn("openCommandPalette();return;", extension)
        self.assertNotIn("settingsSearchFocused", extension)
        maneuver_escape = extension.split("const modal=$('ext_maneuver_settings_dialog')", 1)[1].split("});", 1)[0]
        self.assertIn("event.preventDefault()", maneuver_escape)
        self.assertIn("event.stopImmediatePropagation()", maneuver_escape)
        self.assertIn("setConfigDialogOpen('ext_maneuver_settings_dialog',false)", maneuver_escape)
        self.assertIn("const terminalOpener=$('ext_open_terminal')", extension)
        self.assertIn("movePaletteResultFocus(event,1)", extension + (stream_dir / "templates" / "stream" / "js" / "_command_palette.js").read_text(encoding="utf-8"))
        self.assertIn("installCommandTerminal();", extension)
        self.assertIn(".terminal-ghost-suffix", css)
        self.assertNotIn("eval(", terminal_js)
        self.assertIn("skipConfirm:name==='robot.stop'", terminal_js)
        self.assertNotIn("window.confirm('Suppress automatic Python-to-Arduino commands?", terminal_js)
        self.assertIn("Suppressing automatic sends does not stop the robot", terminal_js)
        self.assertIn("height:min(88dvh,900px)", css)
        self.assertIn("position:absolute", css)
        self.assertIn("color:#e4f3ff!important", css)
        self.assertIn("visibility:hidden", css)
        import shutil
        import subprocess
        node = shutil.which("node")
        if node:
            checked = subprocess.run([node, "--check", str(stream_dir / "templates" / "stream" / "js" / "_command_terminal.js")], capture_output=True, text=True)
            self.assertEqual(checked.returncode, 0, checked.stderr or checked.stdout)

    def test_settings_center_polish_keyboard_search_and_terminal_toolbar(self):
        stream_dir = PYTHON_ROOT / "stream"
        settings_html = (stream_dir / "templates" / "stream" / "partials" / "_settings_center.html").read_text(encoding="utf-8")
        menubar = (stream_dir / "templates" / "stream" / "partials" / "_menubar.html").read_text(encoding="utf-8")
        settings_css = (stream_dir / "static" / "css" / "stream-settings.css").read_text(encoding="utf-8")
        workspace_css = (stream_dir / "static" / "css" / "stream-workspace.css").read_text(encoding="utf-8")
        settings_js = (stream_dir / "templates" / "stream" / "js" / "_settings_center.js").read_text(encoding="utf-8")
        palette_js = (stream_dir / "templates" / "stream" / "js" / "_command_palette.js").read_text(encoding="utf-8")
        settings_search_js = (stream_dir / "templates" / "stream" / "js" / "_settings_search.js").read_text(encoding="utf-8")
        extension = (stream_dir / "templates" / "stream" / "js" / "_workspace_extension.js").read_text(encoding="utf-8")

        self.assertIn('<h1 id="stream_settings_title">Settings</h1>', settings_html)
        self.assertNotIn("ROBOT CONFIGURATION", settings_html)
        self.assertNotIn("Operational settings for the active City or Race mode", settings_html)
        self.assertNotIn("ROBOT SYSTEM", settings_html)
        self.assertNotIn("City and Race keep separate robot configuration.", settings_html)
        self.assertIn('placeholder="Search settings…"', settings_html)
        for action_id in ("ext_crosswalk_hardcode_open", "ext_pid_settings_open", "stream_settings_apply_all", "stream_settings_home"):
            self.assertIn('id="' + action_id + '"', settings_html)
        self.assertIn("settings-center-header-action", settings_html)
        self.assertIn("settings-action-icon", settings_html)
        self.assertIn("grid-template-areas:\"leading search actions\"", settings_css)
        self.assertIn(".settings-center-header-actions button.settings-center-header-action", settings_css)
        self.assertIn(".settings-center-page-heading .settings-center-page-eyebrow", settings_css)
        self.assertIn("paletteResultButtons()", palette_js)
        self.assertIn("searchable:normalize(label+' '+extra+' '+value)", settings_js)
        self.assertNotIn("label+' '+extra+' '+value+' '+categorySpec(category).label", settings_js)
        self.assertIn("searchable:paletteNormalize(name+' '+extra+' '+(keywords||''))", settings_search_js)
        self.assertNotIn("name+' '+panelTitle+' '+extra", settings_search_js)
        self.assertIn("movePaletteResultFocus(event,direction)", palette_js)
        self.assertIn("items[next].focus()", palette_js)
        self.assertIn("items[next].focus()", settings_js)
        self.assertIn("function ensureSettingsFieldReset(control,label)", settings_js)
        self.assertIn("function restoreSavedSettingsControl(control)", settings_js)
        self.assertIn("settings-field-reset", settings_css)
        self.assertIn("box-shadow:0 0 0 3px rgba(34,197,94,.17)", settings_css)
        self.assertNotIn("scheduleSettingsScrollSync", settings_js)
        self.assertNotIn("url.searchParams.set('scroll'", settings_js)
        self.assertNotIn("route.scroll", settings_js)
        watch_css = (stream_dir / "static" / "css" / "stream-watch.css").read_text(encoding="utf-8")
        stream_ui = (stream_dir / "static" / "stream-ui.js").read_text(encoding="utf-8")
        self.assertIn("(max-width: 300px) and (max-height: 560px)", watch_css)
        self.assertIn("(max-width: 300px) and (max-height: 560px)", stream_ui)
        self.assertNotIn("(max-width: 480px) and (max-height: 560px)", watch_css)
        self.assertNotIn("(max-width: 480px) and (max-height: 560px)", stream_ui)
        self.assertIn("const terminalOpen=!!(window.isStreamCommandTerminalOpen&&window.isStreamCommandTerminalOpen())", extension)
        self.assertIn("if(quickFindOpen){", extension)
        self.assertIn("if(window.isStreamSettingsCenterOpen&&window.isStreamSettingsCenterOpen())", extension)
        self.assertIn("const terminalOpener=$('ext_open_terminal')", extension)
        self.assertIn('id="ext_open_palette"', menubar)
        self.assertIn('id="ext_open_terminal"', menubar)
        self.assertIn('{% from "stream/partials/_icons.html" import icon %}', menubar)
        self.assertIn("{{ icon('terminal', 'toolbar-icon') }}", menubar)
        self.assertIn("{{ icon('search', 'toolbar-icon') }}", menubar)
        self.assertIn(".terminal-launch-button", workspace_css)
        self.assertIn(".palette-command-result:focus-visible", workspace_css)
        self.assertIn(".palette-setting-result:focus-visible", workspace_css)

    def _valid_camera_calibration_bytes(self):
        payload = io.BytesIO()
        metadata = {
            "format_version": 3,
            "calibration_model": "pinhole",
            "image_width": 640,
            "image_height": 480,
            "quality_status": "pass",
            "acceptable_for_runtime": True,
        }
        np.savez(
            payload,
            cameraMatrix=np.asarray(
                [[500.0, 0.0, 320.0], [0.0, 500.0, 240.0], [0.0, 0.0, 1.0]],
                dtype=np.float64,
            ),
            distCoeffs=np.zeros((5, 1), dtype=np.float64),
            imageSize=np.asarray([640, 480], dtype=np.int32),
            metadata=json.dumps(metadata),
        )
        return payload.getvalue()

    def test_servo_center_update_reaches_live_controller_connection_and_vision(self):
        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        config.RUN_LVL = "STOP"
        config.SERVO_CENTER = 95
        config.MIN_SERVO_ANGLE = 55.0
        config.MAX_SERVO_ANGLE = 125.0
        config.SERVO_DIRECTION = "ltr"
        connection = types.SimpleNamespace(servo_center=95)
        controller = types.SimpleNamespace(servo_center=95, connection=connection)
        vision = types.SimpleNamespace(
            servo_center=95.0, last_steering=95.0, ml_lane_detector=None
        )
        config.robot_controller = controller
        config.vision_processor = vision

        client = WebStreamer(config).app.test_client()
        payload = client.get("/api/config/full").get_json()
        payload["advanced"]["SERVO_CENTER"] = 103
        response = client.post("/api/config/full", json=payload)

        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(config.SERVO_CENTER, 103)
        self.assertEqual(controller.servo_center, 103)
        self.assertEqual(connection.servo_center, 103)
        self.assertEqual(vision.servo_center, 103.0)
        self.assertEqual(vision.last_steering, 103.0)

    def test_servo_center_generic_advanced_api_requires_stop_and_syncs_on_success(self):
        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        config.RUN_LVL = "MOVE"
        config.SERVO_CENTER = 95
        config.MIN_SERVO_ANGLE = 55.0
        config.MAX_SERVO_ANGLE = 125.0
        config.SERVO_DIRECTION = "ltr"
        controller = types.SimpleNamespace(servo_center=95, connection=types.SimpleNamespace(servo_center=95))
        config.robot_controller = controller
        client = WebStreamer(config).app.test_client()

        rejected = client.post("/set_advanced", json={"SERVO_CENTER": 101})
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(config.SERVO_CENTER, 95)

        config.RUN_LVL = "STOP"
        applied = client.post("/set_advanced", json={"SERVO_CENTER": 101})
        self.assertEqual(applied.status_code, 200, applied.get_json())
        self.assertEqual(config.SERVO_CENTER, 101)
        self.assertEqual(controller.servo_center, 101)
        self.assertEqual(controller.connection.servo_center, 101)

    def test_camera_calibration_upload_validate_select_and_stop_gate(self):
        from calibration import asset_store

        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        config.RUN_LVL = "STOP"
        config.CAMERA_CALIBRATION_FILE = CALIBRATION_ASSET_RELATIVE_DIR + "/camera_calibration.npz"
        config.APPLY_CAMERA_CALIBRATION = True
        asset_dir = Path(self._stream_test_directory.name) / "camera_calibrations"
        asset_dir.mkdir()
        previous_file = asset_dir / "camera_calibration.npz"
        previous_file.write_bytes(self._valid_camera_calibration_bytes())

        class FakeCamera:
            pi_mode = False
            picam = None

            def __init__(self):
                self.selected = None

            def set_camera_calibration_file(self, reference, enabled=True):
                self.selected = (reference, enabled)
                return {"enabled": enabled, "filename": reference.rsplit("/", 1)[-1]}

        camera = FakeCamera()
        config.camera = camera
        client = WebStreamer(config).app.test_client()

        with patch.object(asset_store, "CALIBRATION_ASSET_DIR", asset_dir):
            listed = client.get("/api/camera/calibrations")
            self.assertEqual(listed.status_code, 200, listed.get_json())
            self.assertTrue(listed.get_json()["active_calibration"]["valid"])

            uploaded = client.post(
                "/api/camera/calibrations",
                data={"file": (io.BytesIO(self._valid_camera_calibration_bytes()), "alternate profile.npz")},
                content_type="multipart/form-data",
            )
            self.assertEqual(uploaded.status_code, 200, uploaded.get_json())
            upload_data = uploaded.get_json()
            self.assertFalse(upload_data["active_changed"])
            reference = upload_data["reference"]
            self.assertIn("alternate_profile", reference)

            applied = client.post(
                "/api/camera/calibrations",
                json={"action": "select", "reference": reference, "enabled": True},
            )
            self.assertEqual(applied.status_code, 200, applied.get_json())
            self.assertEqual(camera.selected, (reference, True))
            self.assertEqual(config.CAMERA_CALIBRATION_FILE, reference)
            self.assertTrue(config.APPLY_CAMERA_CALIBRATION)

            config.RUN_LVL = "MOVE"
            denied = client.post(
                "/api/camera/calibrations",
                json={"action": "select", "reference": reference, "enabled": False},
            )
            self.assertEqual(denied.status_code, 409)
            self.assertEqual(camera.selected, (reference, True))

    def test_frame_overlay_preferences_persist_and_update_runtime_config(self):
        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        client = WebStreamer(config).app.test_client()
        response = client.post(
            "/set_ui",
            json={"frame_overlay": {
                "fps": False,
                "status": True,
                "servo_center": True,
                "hide_reject_error": True,
            }},
        )
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertFalse(config.stream_ui_settings["frame_overlay"]["fps"])
        self.assertTrue(config.stream_ui_settings["frame_overlay"]["servo_center"])
        self.assertTrue(config.stream_ui_settings["frame_overlay"]["hide_reject_error"])
        saved = json.loads((Path(self._stream_test_directory.name) / "city_ui.json").read_text(encoding="utf-8"))
        self.assertFalse(saved["frame_overlay"]["fps"])
        self.assertTrue(saved["frame_overlay"]["servo_center"])
        self.assertTrue(saved["frame_overlay"]["hide_reject_error"])

        template = self.read_stream_template_source()
        extensions = self.read_stream_extension_modules()
        self.assertIn('id="ext_overlay_hide_reject_error"', template)
        self.assertIn("'hide_reject_error'", extensions)

    def test_settings_panel_has_visible_bounded_keyboard_resizer(self):
        stream_dir = PYTHON_ROOT / "stream"
        extensions = self.read_stream_extension_modules()
        template = self.read_stream_template_source()
        css = self.read_stream_css_source()

        self.assertIn('id="panel_resize_handle"', template)
        self.assertIn('role="separator" aria-orientation="vertical"', template)
        self.assertIn('title="Drag to resize the settings panel.', template)
        self.assertIn("function initializeResize()", extensions)
        self.assertIn("handle.addEventListener('pointerdown'", extensions)
        self.assertIn("handle.addEventListener('pointermove'", extensions)
        self.assertIn("event.key==='ArrowLeft'", extensions)
        self.assertIn("event.key==='ArrowRight'", extensions)
        self.assertIn("event.key==='Home'", extensions)
        self.assertIn("event.key==='End'", extensions)
        self.assertIn("Math.min(700,window.innerWidth-360)", extensions)
        self.assertIn(".panel-resize-handle{display:none;align-items:center;justify-content:center", css)
        self.assertIn("grid-template-columns:minmax(0,1fr) 12px var(--right-pane-width)", css)
        self.assertIn(".container.dock-hidden > .panel-resize-handle { display:none !important; }", css)
        self.assertIn(".container:not(.dock-hidden) > .panel-resize-handle {\n    display: flex !important;", css)
        self.assertIn(".panel-resize-handle { display:none !important; }", css)

    def test_arduino_manual_command_history_supports_up_down_and_persisted_successes(self):
        stream_dir = PYTHON_ROOT / "stream"
        core = self.read_stream_runtime_js_source()
        state = (stream_dir / "static" / "stream-state.js").read_text(encoding="utf-8")
        template = self.read_stream_template_source()
        self.assertIn("self-driving-robot:arduino-command-history:", core)
        self.assertIn("window.StreamState.createCommandHistory", core)
        self.assertIn("limit:100", core)
        self.assertIn("input.addEventListener('keydown',function(event)", core)
        self.assertIn("if(event.key==='ArrowUp')", core)
        self.assertIn("else if(event.key==='ArrowDown')", core)
        self.assertIn("function recallArduinoCommand(direction)", core)
        self.assertIn("input.addEventListener('input',function(){commandHistory.edit(input.value);syncCommandFavoriteAdd();});", core)
        self.assertIn("commandHistory.remember(result.command||command)", core)
        self.assertIn("renderArduinoCommandHistory()", core)
        self.assertIn("commandHistory.clear()", core)
        self.assertIn("createCommandHistory", state)
        self.assertIn('id="arduino_command_history_list"', template)
        self.assertIn('id="arduino_command_history_clear"', template)
        self.assertIn("createCommandFavorites", state)
        self.assertIn("commandFavorites.add(label,command)", core)
        self.assertIn('id="arduino_command_favorites_list"', template)
        self.assertIn('id="arduino_command_favorite_add"', template)
        self.assertIn("press Enter or Send to transmit.", template)
        self.assertIn("↑ / ↓ recalls previously sent commands.", template)

    def test_stream_editor_precision_and_layout_hooks_are_present(self):
        stream_dir = PYTHON_ROOT / "stream"
        core = self.read_stream_runtime_js_source()
        extensions = self.read_stream_extension_modules()
        template = self.read_stream_template_source()
        css = self.read_stream_css_source()

        self.assertIn("if(!showRectsCheckbox.checked)return {type:'none'}", core)
        self.assertIn("let streamDisplayFps = 8.3", core)
        self.assertIn("function setStreamDisplayFps(value)", core)
        self.assertIn("Math.round(1000/streamDisplayFps)", core)
        camera = (stream_dir / "static" / "stream-camera.js").read_text(encoding="utf-8")
        self.assertIn("const STREAM_DISPLAY_FPS_MAX = 8.3", camera)
        self.assertIn("since=", camera)
        self.assertIn("if(response.status === 204)", camera)
        self.assertIn("Math.max(120,Math.round(1000/streamDisplayFps))", camera)
        self.assertIn("window.ensureStreamDockVisible=()=>setDock(true)", core)
        self.assertIn("window.setStreamWorkspaceTool=setTool", core)
        self.assertIn("function setWorkspaceViewLocked(locked,log=true,persist=true)", core)
        self.assertIn('id="workspace_zoom_percent" class="zoom-percent" type="text"', template)
        self.assertIn('aria-label="View zoom percentage"', template)
        # Zoom controls live in the camera footer, while View Lock is a camera-tool action.
        self.assertGreater(template.index('id="workspace_zoom_percent"'), template.index('class="workspace-statusbar"'))
        self.assertGreater(template.index('id="cad_selected_area"'), template.index('id="workspace_zoom_percent"'))
        tool_start = template.index('<aside class="left-toolbar"')
        tool_end = template.index('</aside>', tool_start)
        lock_pos = template.index('id="workspace_view_lock"')
        self.assertGreater(lock_pos, tool_start)
        self.assertLess(lock_pos, tool_end)
        self.assertLess(lock_pos, template.index('data-action="fit-view"', tool_start))
        self.assertEqual(template.count('id="workspace_view_lock"'), 1)
        self.assertEqual(template.count('id="workspace_lock_shackle"'), 1)
        self.assertIn('view-lock-icon', template)
        self.assertNotIn('side-view-controls', template)
        self.assertIn('Object: None', template)
        self.assertIn('viewport-fit=cover', template)
        self.assertIn('.app-menubar .command-launch-button', css)
        self.assertIn('.app-menubar .stream-auth-menu button', css)
        self.assertIn('Mobile workspace: keep every tool reachable', css)
        self.assertIn('Landscape phones have little vertical room', css)
        self.assertIn('.left-toolbar .view-lock-button', css)
        self.assertIn('overscroll-behavior: none', css)
        self.assertIn(r"raw.match(/^(?:([0-9]+(?:\.[0-9]*)?)|(\.[0-9]+))\s*%?$/)", core)
        self.assertIn("zoomPercentInput.addEventListener('focus',function(){this.select();})", core)
        self.assertIn("zoomPercentInput.addEventListener('blur',applyWorkspaceZoomPercent)", core)
        self.assertIn("if(event.key==='Enter'){event.preventDefault();if(applyWorkspaceZoomPercent())this.blur();}", core)
        self.assertIn("else if(event.key==='Escape')", core)
        self.assertIn("percent<30||percent>400", core)
        self.assertIn("if(zoomPercent)zoomPercent.disabled=workspaceViewLocked", core)
        self.assertIn("if(workspaceViewLocked)return false", core)
        self.assertIn("if(workspaceViewLocked){showToast('View is locked. Unlock it to zoom or pan.')", core)
        self.assertIn("function openStreamShortcuts()", core)
        self.assertIn("e.code==='F1'", core)
        self.assertIn("e.code==='KeyH'", core)
        self.assertIn("pixelStep/source.width", core)
        self.assertIn("function roundPixelNormalized(v)", core)
        self.assertIn("values[n.left]=roundPixelNormalized(nl)", core)
        self.assertIn("function getGridStepX()", core)
        self.assertIn("copyCoordinateText(coordinateText)", extensions)
        self.assertIn("$('ext_crosshair').addEventListener('change',function(){extCrosshair=this.checked;crosshairPinned=false;extCrosshairPoint=null;", extensions)
        self.assertIn("crosshairPoint:extCrosshairPoint?{space:extCrosshairPoint.space,u:extCrosshairPoint.u,v:extCrosshairPoint.v}:null", extensions)
        self.assertIn("function persistWorkspaceImmediately()", extensions)
        self.assertIn("function exitActiveTools()", extensions)
        self.assertIn("Crosshair mode is active · move to inspect coordinates, click to pin/copy · Esc to exit", extensions)
        self.assertIn("window.StreamState.normalizeWorkspaceToolState(view)", extensions)
        self.assertIn("extCrosshairPoint=p;crosshairPinned=true", extensions)
        self.assertNotIn("extCrosshair=false;if($('ext_crosshair'))$('ext_crosshair').checked=false", extensions)
        self.assertIn("e.code==='Escape'&&!$('roi_settings_dialog').classList.contains('is-open')&&!$('ext_stream_exit_dialog').classList.contains('is-open')&&(editorTool!=='select'||extCrosshair||crosshairPinned||extCrosshairPoint)", extensions)
        self.assertIn("workspaceSaveChain=request.then(function(){},function(){});", extensions)
        self.assertIn("$('active_tool_cancel').onclick=exitActiveTools;", extensions)
        self.assertIn("function installCoordinatePairPaste()", extensions)
        self.assertIn("extCrosshair=false", extensions)
        self.assertIn("e.code==='KeyK'", extensions)
        self.assertIn("e.code==='KeyS'", extensions)
        self.assertIn("gridColor", extensions)
        self.assertIn("const baseStep=Math.max(.001,Math.max(.025,Math.min(.25,Number(gridSpacing)||.05))*b.ih)", extensions)
        self.assertIn("const minScreenPitch=gridMode==='dots'?8:10,stride=Math.max(1,Math.ceil(minScreenPitch/baseStep)),step=baseStep*stride", extensions)
        self.assertIn("svg.replaceChildren()", extensions)
        self.assertIn("const radius=Math.max(.6,Math.min(24,(Number(gridDotSize)||2)*z))", extensions)
        self.assertIn("window.drawPrecisionOverlay=drawPrecisionOverlay", extensions)
        self.assertIn("firstColumn=Math.floor((0-b.ix)/step)", extensions)
        self.assertIn("firstRow=Math.floor((0-b.iy)/step)", extensions)
        self.assertIn("'stroke-width':Math.max(.4,Number(gridThickness)||1)", extensions)
        self.assertIn("let lastVisibleGridMode='grid'", extensions)
        self.assertIn("gridStyle:lastVisibleGridMode", extensions)
        self.assertIn("if(pointerInsideImage&&extSnap)", extensions)
        self.assertIn("space:'image'", extensions)
        self.assertIn("svg.replaceChildren()", extensions)
        self.assertIn("readout.x.textContent='X: '+Math.round(u*source.width)+' px'", core)
        self.assertIn("outside=u<0||u>1||v<0||v>1", core)
        workspace_api = (PYTHON_ROOT / "stream" / "workspace_api.py").read_text(encoding="utf-8")
        self.assertIn('minimum, maximum = (-1000000.0, 1000000.0) if space == "image" else (0.0, 1.0)', workspace_api)
        self.assertIn("annotation coordinates are out of range for ", workspace_api)
        self.assertIn("keyboardNudgePx", extensions)
        self.assertIn("streamFps:streamFps", extensions)
        self.assertIn("viewLocked:typeof window.isWorkspaceViewLocked", extensions)
        self.assertIn("window.onWorkspaceViewLockChanged=function()", extensions)
        self.assertIn("Toggle view lock", extensions)
        self.assertIn("function settingSearchEntries()", extensions)
        self.assertIn("function navigateToPaletteSetting(entry)", extensions)
        self.assertIn("function updateActiveToolBanner()", extensions)
        self.assertIn("function isPaletteCommandActive(name)", extensions)
        self.assertIn("Force Stop (RUN_LVL → STOP)", extensions)
        self.assertIn("function refreshSignRequests()", extensions)
        self.assertIn("function signRequestsAction(action)", extensions)
        self.assertIn("nativeFetch('/api/sign-requests'", extensions)
        self.assertIn("function refreshSafety()", extensions)
        self.assertIn("await Promise.all([refreshSafety(),refreshSignRequests()])", extensions)
        self.assertIn('id="ext_sign_requests_pause"', template)
        self.assertIn('id="ext_sign_requests_resume"', template)
        self.assertIn("This does not change RUN_LVL", template)
        self.assertIn('id="ext_safety_panel"', template)
        self.assertIn('id="ext_software_stop"', template)
        self.assertIn('id="ext_software_stop" aria-label="Force Stop robot motion"', template)
        self.assertIn('id="ext_software_resume" aria-label="Resume robot motion"', template)
        self.assertIn('class="editor-safety-controls"', template)
        self.assertNotIn('id="run_lvl"', template)
        self.assertIn("$('ext_software_stop').onclick=function(){safetyAction('stop')", extensions)
        self.assertIn("$('ext_software_resume').onclick=function(){safetyAction('resume')", extensions)
        self.assertIn("Ctrl+Shift+Space", extensions)
        self.assertIn("stop:function(){safetyAction('stop',{skipConfirm:true,source:'command-palette'})", extensions)
        self.assertIn("async function toggleMotionSafetyFromKeyboard()", extensions)
        self.assertIn("const action=String(state.run_level||'MOVE').trim().toUpperCase()==='STOP'?'resume':'stop';", extensions)
        self.assertIn("await safetyAction(action,{skipConfirm:action==='stop',source:'keyboard'});", extensions)
        self.assertIn("['Toggle Robot Motion (RUN_LVL)','toggle-motion','Ctrl+Shift+Space']", extensions)
        self.assertIn("'toggle-motion':toggleMotionSafetyFromKeyboard", extensions)
        self.assertIn("if(action==='resume'&&!confirm('Resume motion? Confirm the track is clear and the robot is safe to move.'))return;", extensions)
        self.assertIn("Ruler start marked. Move the pointer to preview distance", extensions)
        self.assertIn("function snapshotRulerPoint(point)", extensions)
        self.assertIn("Object.freeze({space:point.space", extensions)
        self.assertIn("function rulerPointCanvasXY(point,b)", extensions)
        self.assertIn("rulerStart=snapshotRulerPoint(p);rulerHoverPoint=snapshotRulerPoint(p)", extensions)
        self.assertIn("snapshotRulerPoint(point):null", extensions)
        self.assertIn("const a=rulerPointCanvasXY(rulerStart,b),c=rulerPointCanvasXY(rulerHoverPoint,b)", extensions)
        self.assertIn("window.onStreamWorkspaceToolChanged=function(tool)", extensions)
        self.assertIn("window.setStreamWorkspaceTool(editorTool==='pan'?'pan':'select')", extensions)
        self.assertIn("palette-active-indicator", extensions)
        self.assertNotIn("$('ext_roi_rect_tool').onclick", extensions)
        self.assertNotIn("$('ext_roi_trapezoid_tool').onclick", extensions)
        self.assertNotIn("$('ext_roi_top_factor').addEventListener", extensions)
        self.assertNotIn('id="ext_roi_rect_tool"', template)
        self.assertNotIn('id="ext_roi_trapezoid_tool"', template)
        self.assertNotIn('id="ext_roi_top_factor"', template)
        self.assertNotIn("Draw rectangle ROI preview", extensions)
        self.assertNotIn("Draw trapezoid ROI preview", extensions)
        self.assertIn('id="active_tool_banner"', template)
        self.assertIn('id="active_tool_cancel"', template)
        self.assertIn(".active-tool-banner[hidden]", css)
        self.assertIn(".palette-active-indicator{", css)
        self.assertIn("palette-setting-highlight", extensions)
        self.assertIn("window.setStreamDisplayFps(streamFps)", extensions)
        self.assertIn('id="ext_settings_results"', template)
        self.assertIn('id="ext_command_count"', template)
        self.assertIn('id="roi_setting_stream_fps"', template)
        self.assertIn('id="workspace_view_lock"', template)
        self.assertIn('id="workspace_lock_shackle"', template)
        self.assertIn(".view-lock-button.is-locked", css)
        self.assertGreater(template.index('id="workspace_view_lock"'), template.index('data-tool="pan"'))
        self.assertGreater(template.index('id="workspace_zoom_percent"'), template.index('class="workspace-statusbar"'))
        self.assertGreater(template.index('id="ext_open_palette"'), template.index('id="menu_live_status"'))
        self.assertIn("@keyframes paletteSettingFlash", css)
        self.assertIn('id="shortcut_dialog"', template)
        self.assertIn('id="roi_setting_grid_color"', template)
        self.assertIn('id="roi_setting_keyboard_nudge"', template)
        self.assertIn('id="refresh_vals"', template)
        self.assertNotIn('id="apply_all"', template)
        self.assertNotIn('id="download_json"', template)
        self.assertNotIn('class="workspace-actionbar"', template)
        self.assertIn("physical key positions", template)
        self.assertIn(".container.dock-hidden { grid-template-columns:minmax(0,1fr) !important; }", css)
        self.assertIn("#video_canvas.crosshair-active { cursor: crosshair !important; }", css)

    def test_frame_refresh_recovers_from_stalled_requests_and_unrelated_api_failures(self):
        core = self.read_stream_runtime_js_source()
        self.assertIn("const FRAME_REQUEST_TIMEOUT_MS = 8000", core)
        self.assertIn("if(!syncActive || document.hidden || frameRequestInFlight) return;", core)
        self.assertNotIn("if(!syncActive || frameRequestInFlight || !dashboardApiOnline) return;", core)
        self.assertIn("controller.abort()", core)
        self.assertIn("finishFrameRequest(new Error(", core)
        self.assertIn("document.addEventListener('visibilitychange'", core)
        self.assertIn("window.addEventListener('online'", core)

    def test_cursor_readout_keeps_frame_relative_coordinates_outside_frame(self):
        core = self.read_stream_runtime_js_source()
        self.assertIn("function clearCadReadout()", core)
        self.assertIn("canvas.addEventListener('mouseleave',clearCadReadout", core)
        self.assertIn("window.addEventListener('blur',clearCadReadout", core)
        self.assertIn("const u=(p.x-b.ix)/b.iw,v=(p.y-b.iy)/b.ih,outside=u<0||u>1||v<0||v>1", core)
        self.assertIn("readout.x.textContent='X: '+Math.round(u*source.width)+' px'", core)
        self.assertIn("readout.u.textContent='U: '+(u*100).toFixed(1)+' %'", core)
        # BEV control points deliberately keep a wider range than ordinary ROIs.
        self.assertIn("Math.max(-5.0, Math.min(5.0", core)

    def test_workspace_sanitizes_grid_color_and_pixel_nudge_settings(self):
        streamer = WebStreamer(self.make_config())

        clean = streamer._sanitize_workspace({
            "view": {
                "gridColor": "#A1B2C3",
                "keyboardNudgePx": 7,
                "streamFps": 15,
                "viewLocked": True,
            }
        })
        self.assertEqual(clean["view"]["gridColor"], "#a1b2c3")
        self.assertEqual(clean["view"]["keyboardNudgePx"], 7.0)
        self.assertEqual(clean["view"]["streamFps"], 15.0)
        self.assertIs(clean["view"]["viewLocked"], True)

        with self.assertRaises(ValueError):
            streamer._sanitize_workspace({"view": {"gridColor": "steelblue"}})
        with self.assertRaises(ValueError):
            streamer._sanitize_workspace({"view": {"keyboardNudgePx": 101}})
        with self.assertRaises(ValueError):
            streamer._sanitize_workspace({"view": {"streamFps": 31}})
        with self.assertRaises(ValueError):
            streamer._sanitize_workspace({"view": {"viewLocked": "true"}})

    def test_wildcard_bind_discovers_private_lan_address(self):
        from unittest.mock import patch
        import socket
        from stream import _stream_access_urls

        class RouteProbe:
            def connect(self, _target):
                pass

            def getsockname(self):
                return ("192.168.1.42", 49152)

            def close(self):
                pass

        with patch(
            "stream.socket.getaddrinfo",
            return_value=[
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.42", 0))
            ],
        ), patch("stream.socket.gethostname", return_value="robot"), patch(
            "stream.socket.socket", return_value=RouteProbe()
        ):
            urls = _stream_access_urls("0.0.0.0", 5000)

        self.assertIn("http://127.0.0.1:5000", urls)
        self.assertIn("http://192.168.1.42:5000", urls)

    def test_read_only_cli_flag_disables_dashboard_controls(self):
        from unittest.mock import patch
        from utils.parser import parse_args

        with patch.object(sys, "argv", ["main.py", "--stream-read-only"]):
            args = parse_args()

        self.assertIs(args.stream_control, False)
        self.assertTrue(
            args.stream,
            "--stream-read-only must also start the read-only dashboard",
        )

    def test_stream_control_cli_flags_are_mutually_exclusive(self):
        from unittest.mock import patch
        from utils.parser import parse_args

        with patch.object(
            sys,
            "argv",
            ["main.py", "--stream-control", "--stream-read-only"],
        ), self.assertRaises(SystemExit):
            parse_args()

    def test_stream_control_cli_flag_also_starts_dashboard(self):
        from unittest.mock import patch
        from utils.parser import parse_args

        with patch.object(sys, "argv", ["main.py", "--stream-control"]):
            args = parse_args()

        self.assertTrue(args.stream)
        self.assertIs(args.stream_control, True)

    def test_controls_are_enabled_when_config_allows_updates(self):
        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        streamer = WebStreamer(config)
        client = streamer.app.test_client()

        with patch.object(streamer, "save_conf_to_json"):
            response = client.post(
                "/update_conf",
                json={"RL_TOP_ROI": 0.25},
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["success"])
        self.assertEqual(config.RL_TOP_ROI, 0.25)

    def test_read_only_mode_returns_clear_forbidden_message(self):
        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = False
        response = WebStreamer(config).app.test_client().post(
            "/update_conf",
            json={"RL_TOP_ROI": 0.25},
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            response.get_json()["message"],
            "stream control is disabled",
        )

    def test_city_and_race_stream_defaults_are_disabled(self):
        from modes.city import config_city
        from modes.race import config_race

        for config in (config_city, config_race):
            with self.subTest(mode=config.MODE):
                self.assertFalse(config.STREAM)

    def test_city_and_race_defaults_bind_locally_with_controls_enabled(self):
        from modes.city import config_city
        from modes.race import config_race

        for config in (config_city, config_race):
            with self.subTest(mode=config.MODE):
                self.assertEqual(config.STREAM_HOST, "127.0.0.1")
                self.assertTrue(config.STREAM_ALLOW_CONTROL)

    def test_mode_endpoint_reports_active_city_detector(self):
        streamer = WebStreamer(self.make_config())
        client = streamer.app.test_client()

        response = client.get("/api/mode")

        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["mode"], "city")
        self.assertEqual(data["features"]["lane_detector"], "blsf-beta")
        self.assertFalse(data["features"]["bev"])

    def test_mjpeg_endpoint_has_stream_content_type(self):
        config = self.make_config()
        streamer = WebStreamer(config)
        client = streamer.app.test_client()

        response = client.get(
            "/video_feed",
            buffered=False,
        )

        self.assertIn(
            "multipart/x-mixed-replace",
            response.content_type,
        )
        response.close()

    def test_index_page_keeps_javascript_newline_escape_valid(self):
        response = WebStreamer(self.make_config()).app.test_client().get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers.get("Cache-Control", ""))
        html = response.get_data(as_text=True)
        self.assertIn("Pause Dashboard Requests", html)
        self.assertIn('id="roi_setting_jpeg_quality"', html)
        self.assertIn("This only changes JPEG encoding for dashboard frames", html)
        self.assertIn('/static/stream-core.js', html)
        self.assertIn('/static/stream-workbench.js', html)
        core = self.read_stream_runtime_js_source()
        extensions = self.read_stream_extension_modules()
        self.assertIn("refreshStreamJpegQualityFromServer()", extensions)
        self.assertIn("nativeFetch('/api/stream/quality'", extensions)

        # JavaScript was externalized from HTML; validate the served asset.
        self.assertIn(
            r"output.textContent = (j.lines || []).join('\\n');",
            core,
        )
        self.assertNotIn(
            "output.textContent = (j.lines || []).join('\n');",
            core,
        )

    def test_dashboard_polling_uses_backoff_when_server_is_unreachable(self):
        response = WebStreamer(self.make_config()).app.test_client().get("/")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        core = self.read_stream_runtime_js_source()

        self.assertIn('/static/stream-core.js', html)
        self.assertIn("async function fetchDashboardJson", core)
        self.assertIn("dashboardApiRetryAt", core)
        self.assertRegex(core, r"Math\.min\(\s*30000")
        self.assertIn("fetchDashboardJson('/api/health')", core)
        self.assertIn("fault.message", core)
        self.assertIn("details.join(' | ')", core)
        self.assertIn("fetchDashboardJson('/api/arduino-output')", core)
        self.assertIn("fetchDashboardJson('/get_values')", core)
        self.assertIn("let frameRetryAt = 0;", core)
        self.assertIn("dashboardJsonRequestsInFlight", core)
        self.assertIn("if(document.hidden || Date.now() < dashboardApiRetryAt) return null;", core)
        camera = (PYTHON_ROOT / "stream" / "static" / "stream-camera.js").read_text(encoding="utf-8")
        self.assertIn("if(!syncActive || document.hidden || frameRequestInFlight) return;", camera)
        self.assertIn("if(!syncActive || document.hidden || frameRequestInFlight) return;", core)
        self.assertNotIn("if(!syncActive || frameRequestInFlight || !dashboardApiOnline) return;", core)

    def test_camera_canvas_preserves_source_frame_aspect_ratio(self):
        import re

        response = WebStreamer(self.make_config()).app.test_client().get("/")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        css = self.read_stream_css_source()
        core = self.read_stream_runtime_js_source()

        self.assertIn('/static/stream.css', html)
        canvas_css = re.search(r"(?m)^canvas\s*\{([^}]*)\}", css)
        self.assertIsNotNone(canvas_css, "Expected a canvas CSS rule")
        self.assertIn("width: auto;", canvas_css.group(1))
        self.assertIn("height: auto;", canvas_css.group(1))
        self.assertNotIn("aspect-ratio: 3 / 2", canvas_css.group(1))

        # Drawing-buffer dimensions follow the decoded source frame, not the viewport.
        self.assertIn("const frameWidth = img.naturalWidth || img.width;", core)
        self.assertIn("const frameHeight = img.naturalHeight || img.height;", core)
        self.assertNotIn("canvas.width !== dispW", core)
        self.assertNotIn("canvas.height !== dispH", core)

    def test_rendered_inline_javascript_passes_node_syntax_check(self):
        import re
        import shutil
        import subprocess
        import tempfile

        node = shutil.which("node")
        if node is None:
            self.skipTest("Node.js is not installed; JavaScript syntax check skipped")

        response = WebStreamer(self.make_config()).app.test_client().get("/")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        scripts = [
            script for script in re.findall(r"<script\b[^>]*>(.*?)</script>", html, re.DOTALL)
            if script.strip()
        ]
        self.assertTrue(any("window.STREAM_BOOTSTRAP" in script for script in scripts))
        self.assertIn('/static/stream-core.js', html)
        self.assertIn('/static/stream-workbench.js', html)
        external_sources = re.findall(r"<script\b[^>]*\bsrc=[\"']([^\"']+)[\"']", html)
        for source in external_sources:
            filename = source.rsplit("/", 1)[-1].split("?", 1)[0]
            asset = PYTHON_ROOT / "stream" / "static" / filename
            if asset.is_file() and asset.suffix == ".js":
                scripts.append(asset.read_text(encoding="utf-8"))

        with tempfile.TemporaryDirectory() as tmp_dir:
            for index, script in enumerate(scripts):
                with self.subTest(javascript_source=index):
                    script_path = Path(tmp_dir) / f"stream-dashboard-{index}.js"
                    script_path.write_text(script, encoding="utf-8")
                    result = subprocess.run(
                        [node, "--check", str(script_path)],
                        check=False,
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr or result.stdout)

    def test_full_config_export_contains_all_ui_sections_and_current_mode(self):
        client = WebStreamer(self.make_config()).app.test_client()
        response = client.get("/api/config/full")

        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["mode"], "city")
        self.assertIn("RL_TOP_ROI", data["values"])
        self.assertIn("LANE_THRESHOLD", data["advanced"])
        self.assertIn("colors", data["ui"])
        self.assertIn("visible", data["ui"])
        self.assertIn("opacity", data["ui"])
        self.assertIn("runtime", data)

    def test_full_config_import_is_read_only_until_controls_are_enabled(self):
        config = self.make_config()
        client = WebStreamer(config).app.test_client()
        payload = {
            "schema_version": 1,
            "mode": "city",
            "values": {"RL_TOP_ROI": 0.25},
            "advanced": {},
            "ui": {},
        }

        response = client.post("/api/config/full", json=payload)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(config.RL_TOP_ROI if hasattr(config, "RL_TOP_ROI") else 0.0, 0.0)

    def test_saving_dashboard_settings_preserves_unrelated_mode_config(self):
        import json
        import tempfile

        config = self.make_config()
        streamer = WebStreamer(config)
        with tempfile.TemporaryDirectory() as tmp_dir, patch("stream.BASE_DIR", tmp_dir):
            filename = Path(tmp_dir) / "city.json"
            original = {
                "SPEED": 220,
                "SIGN_AREA_MIN_PX2": 1234,
                "WITH_SIGN": True,
                "CUSTOM_MODE_SETTING": {"enabled": True},
                "RL_TOP_ROI": 0.2,
            }
            filename.write_text(json.dumps(original), encoding="utf-8")
            config.RL_TOP_ROI = 0.35

            self.assertTrue(streamer.save_conf_to_json())
            saved = json.loads(filename.read_text(encoding="utf-8"))

        self.assertEqual(saved["SPEED"], 220)
        self.assertEqual(saved["SIGN_AREA_MIN_PX2"], 1234)
        self.assertEqual(saved["CUSTOM_MODE_SETTING"], {"enabled": True})
        self.assertEqual(saved["RL_TOP_ROI"], 0.35)

    def test_full_config_round_trip_and_history_are_persisted_atomically(self):
        import tempfile

        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        streamer = WebStreamer(config)
        client = streamer.app.test_client()

        with tempfile.TemporaryDirectory() as tmp_dir, patch("stream.BASE_DIR", tmp_dir):
            exported = client.get("/api/config/full")
            self.assertEqual(exported.status_code, 200)
            payload = exported.get_json()
            payload["values"]["RL_TOP_ROI"] = 0.25

            applied = client.post("/api/config/full", json=payload)
            self.assertEqual(applied.status_code, 200, applied.get_data(as_text=True))
            self.assertTrue(applied.get_json()["success"])
            self.assertEqual(config.RL_TOP_ROI, 0.25)

            history = client.get("/api/config/history")
            self.assertEqual(history.status_code, 200)
            self.assertGreaterEqual(len(history.get_json()["items"]), 1)

    def test_full_config_restore_preserves_active_cli_fps_above_live_edit_limit(self):
        import copy
        import tempfile
        from unittest.mock import Mock

        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        rate = types.SimpleNamespace(
            target_fps=100.0,
            set_target_fps=Mock(),
        )
        config.processing_rate_controller = rate
        config.TARGET_PROCESSING_FPS = 100.0
        client = WebStreamer(config).app.test_client()

        with tempfile.TemporaryDirectory() as tmp_dir, patch("stream.BASE_DIR", tmp_dir):
            original = client.get("/api/config/full").get_json()
            changed = copy.deepcopy(original)
            changed["values"]["RL_TOP_ROI"] = 0.25

            applied = client.post("/api/config/full", json=changed)
            self.assertEqual(applied.status_code, 200, applied.get_data(as_text=True))
            self.assertEqual(config.RL_TOP_ROI, 0.25)

            # This simulates Undo: the previous full snapshot includes the
            # startup target FPS, even though Stream only allows live edits
            # from 1..60. Restoring an unrelated ROI must not try to reset FPS.
            restored = client.post("/api/config/full", json=original)
            self.assertEqual(restored.status_code, 200, restored.get_data(as_text=True))
            self.assertEqual(config.RL_TOP_ROI, original["values"].get("RL_TOP_ROI", 0.0))
            self.assertEqual(rate.target_fps, 100.0)
            rate.set_target_fps.assert_not_called()

    def test_full_config_rejects_out_of_range_fps_import_when_it_would_change_runtime(self):
        import copy
        from unittest.mock import Mock

        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        rate = types.SimpleNamespace(
            target_fps=30.0,
            set_target_fps=Mock(),
        )
        config.processing_rate_controller = rate
        config.TARGET_PROCESSING_FPS = 30.0
        client = WebStreamer(config).app.test_client()

        payload = client.get("/api/config/full").get_json()
        foreign = copy.deepcopy(payload)
        foreign["runtime"]["target_processing_fps"] = 100.0

        response = client.post("/api/config/full", json=foreign)
        self.assertEqual(response.status_code, 400)
        self.assertIn("only be preserved unchanged", response.get_json()["message"])
        rate.set_target_fps.assert_not_called()

    def test_full_config_undo_restores_settings_without_resuming_software_stop(self):
        import copy
        import tempfile

        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        config.RUN_LVL = "MOVE"
        client = WebStreamer(config).app.test_client()

        with tempfile.TemporaryDirectory() as tmp_dir, patch("stream.BASE_DIR", tmp_dir):
            before_stop = client.get("/api/config/full").get_json()
            changed = copy.deepcopy(before_stop)
            changed["values"]["RL_TOP_ROI"] = 0.25
            applied = client.post("/api/config/full", json=changed)
            self.assertEqual(applied.status_code, 200, applied.get_data(as_text=True))

            # Simulate the operator pressing Force Stop after the edit. Undo
            # must restore the ROI but may not clear the safety stop.
            config.RUN_LVL = "STOP"
            restored = client.post("/api/config/full", json=before_stop)
            self.assertEqual(restored.status_code, 200, restored.get_data(as_text=True))
            result = restored.get_json()["config"]
            self.assertEqual(result["values"]["RL_TOP_ROI"], before_stop["values"].get("RL_TOP_ROI", 0.0))
            self.assertEqual(result["advanced"]["RUN_LVL"], "STOP")
            self.assertEqual(config.RUN_LVL, "STOP")

    def test_full_config_rejects_wrong_mode_and_non_finite_roi(self):
        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        client = WebStreamer(config).app.test_client()
        base = {
            "schema_version": 1,
            "mode": "city",
            "values": {},
            "advanced": {},
            "ui": {},
        }

        wrong_mode = dict(base, mode="race")
        response = client.post("/api/config/full", json=wrong_mode)
        self.assertEqual(response.status_code, 400)

        bad_roi = dict(base, values={"RL_TOP_ROI": float("nan")})
        response = client.post("/api/config/full", json=bad_roi)
        self.assertEqual(response.status_code, 400)

    def test_workspace_rejects_out_of_range_annotations_and_saves_profiles(self):
        import tempfile

        client = WebStreamer(self.make_config()).app.test_client()
        with tempfile.TemporaryDirectory() as tmp_dir, patch("stream.BASE_DIR", tmp_dir):
            bad = client.post(
                "/api/workspace",
                json={"action": "save_workspace", "workspace": {
                    "annotations": [{"kind": "marker", "u": 1.5, "v": 0.2}]
                }},
            )
            self.assertEqual(bad.status_code, 400)

            saved = client.post(
                "/api/workspace",
                json={"action": "save_profile", "name": "Night layout",
                      "workspace": {"view": {"zoom": 1.5, "grid": True}}},
            )
            self.assertEqual(saved.status_code, 200, saved.get_data(as_text=True))
            loaded = client.post(
                "/api/workspace",
                json={"action": "load_profile", "name": "Night layout"},
            )
            self.assertEqual(loaded.status_code, 200)
            self.assertEqual(loaded.get_json()["workspace"]["view"]["zoom"], 1.5)

    def test_software_stop_endpoint_is_gated_and_clearly_not_hardware_emergency_stop(self):
        import tempfile

        config = self.make_config()
        client = WebStreamer(config).app.test_client()
        denied = client.post("/api/safety", json={"action": "stop"})
        self.assertEqual(denied.status_code, 403)

        config.STREAM_ALLOW_CONTROL = True
        with tempfile.TemporaryDirectory() as tmp_dir, patch("stream.BASE_DIR", tmp_dir):
            stopped = client.post("/api/safety", json={"action": "stop"})
            self.assertEqual(stopped.status_code, 200)
            self.assertEqual(config.RUN_LVL, "STOP")
            self.assertFalse(stopped.get_json()["hardware_emergency_stop"])

            resumed = client.post("/api/safety", json={"action": "resume"})
            self.assertEqual(resumed.status_code, 200)
            self.assertEqual(config.RUN_LVL, "MOVE")

    def test_sign_request_pause_is_independent_from_run_level_stop(self):
        import tempfile

        class FakeSignWorker:
            def __init__(self):
                self.requests_enabled = True

            def pause_requests(self):
                self.requests_enabled = False

            def resume_requests(self):
                self.requests_enabled = True

            def status(self):
                return {
                    "requests_enabled": self.requests_enabled,
                    "worker_alive": True,
                    "queue_depth": 0,
                    "inference_in_flight": False,
                }

        config = self.make_config()
        worker = FakeSignWorker()
        config.runtime_robot = types.SimpleNamespace(sign_detector=worker)
        client = WebStreamer(config).app.test_client()

        denied = client.post("/api/sign-requests", json={"action": "pause"})
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(getattr(config, "RUN_LVL", "MOVE"), "MOVE")
        self.assertTrue(worker.requests_enabled)

        config.STREAM_ALLOW_CONTROL = True
        with tempfile.TemporaryDirectory() as tmp_dir, patch("stream.BASE_DIR", tmp_dir):
            paused = client.post("/api/sign-requests", json={"action": "pause"})
            self.assertEqual(paused.status_code, 200, paused.get_data(as_text=True))
            self.assertFalse(worker.requests_enabled)
            self.assertEqual(paused.get_json()["run_level"], "MOVE")
            self.assertFalse(paused.get_json()["motion_state_changed"])
            self.assertEqual(getattr(config, "RUN_LVL", "MOVE"), "MOVE")

            stopped = client.post("/api/safety", json={"action": "stop"})
            self.assertEqual(stopped.status_code, 200, stopped.get_data(as_text=True))
            self.assertEqual(config.RUN_LVL, "STOP")
            self.assertFalse(worker.requests_enabled)

            resumed_requests = client.post(
                "/api/sign-requests", json={"action": "resume"}
            )
            self.assertEqual(resumed_requests.status_code, 200)
            self.assertTrue(worker.requests_enabled)
            self.assertEqual(config.RUN_LVL, "STOP")

            resumed_motion = client.post("/api/safety", json={"action": "resume"})
            self.assertEqual(resumed_motion.status_code, 200)
            self.assertEqual(config.RUN_LVL, "MOVE")
            self.assertTrue(worker.requests_enabled)

    def test_server_log_endpoint_redacts_bearer_credentials(self):
        import logging

        config = self.make_config()
        client = WebStreamer(config).app.test_client()
        secret = "super-secret-token-123"
        logging.getLogger("stream.redaction_test").warning(
            "Authorization: Bearer %s", secret
        )

        response = client.get("/api/logs?level=WARNING&q=authorization&limit=10")

        self.assertEqual(response.status_code, 200)
        serialized = response.get_data(as_text=True)
        self.assertNotIn(secret, serialized)
        self.assertIn("[REDACTED]", serialized)

    def test_config_restore_preserves_software_stop_but_advanced_edit_cannot_resume(self):
        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        config.RUN_LVL = "STOP"
        client = WebStreamer(config).app.test_client()

        payload = client.get("/api/config/full").get_json()
        payload["advanced"]["RUN_LVL"] = "MOVE"
        imported = client.post("/api/config/full", json=payload)
        self.assertEqual(imported.status_code, 200, imported.get_data(as_text=True))
        self.assertEqual(imported.get_json()["config"]["advanced"]["RUN_LVL"], "STOP")
        self.assertEqual(config.RUN_LVL, "STOP")

        edited = client.post("/set_advanced", json={"RUN_LVL": "MOVE"})
        self.assertEqual(edited.status_code, 409)
        self.assertEqual(config.RUN_LVL, "STOP")

        # Only the dedicated software-safety action may explicitly resume motion.
        resumed = client.post("/api/safety", json={"action": "resume"})
        self.assertEqual(resumed.status_code, 200)
        self.assertEqual(config.RUN_LVL, "MOVE")

    def test_roi_batch_validation_does_not_apply_a_partial_update(self):
        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        config.RL_TOP_ROI = 0.15
        config.RL_BOTTOM_ROI = 0.85
        response = WebStreamer(config).app.test_client().post(
            "/update_conf",
            json={"RL_TOP_ROI": 0.25, "RL_BOTTOM_ROI": "not-a-number"},
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(config.RL_TOP_ROI, 0.15)
        self.assertEqual(config.RL_BOTTOM_ROI, 0.85)

    def test_advanced_batch_rolls_back_when_a_later_value_is_invalid(self):
        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        config.LANE_THRESHOLD = 125
        config.WITH_SIGN = False
        config.WITH_APRILTAG = False
        response = WebStreamer(config).app.test_client().post(
            "/set_advanced",
            json={"LANE_THRESHOLD": 160, "WITH_SIGN": True, "WITH_APRILTAG": True},
        )

        self.assertEqual(response.status_code, 409)
        self.assertIn("RUN_LVL=STOP", response.get_json()["message"])
        self.assertEqual(config.LANE_THRESHOLD, 125)
        self.assertFalse(config.WITH_SIGN)
        self.assertFalse(config.WITH_APRILTAG)

    def test_live_feature_rolls_back_when_config_persistence_fails(self):
        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        streamer = WebStreamer(config)
        client = streamer.app.test_client()

        with patch.object(streamer, "save_conf_to_json", return_value=False):
            response = client.post(
                "/api/features",
                json={"feature": "DETECT_OBJECT", "value": True},
            )

        self.assertEqual(response.status_code, 500)
        self.assertFalse(getattr(config, "DETECT_OBJECT", False))

    def test_layer_settings_roll_back_when_atomic_persistence_fails(self):
        import json

        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        streamer = WebStreamer(config)
        client = streamer.app.test_client()
        before = json.loads(json.dumps(streamer.ui_settings))

        with patch.object(streamer, "save_ui_settings", return_value=False):
            response = client.post("/set_ui", json={"visible": {"RL": False}})

        self.assertEqual(response.status_code, 500)
        self.assertEqual(streamer.ui_settings, before)

    def test_software_stop_is_retained_when_persistence_fails(self):
        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        streamer = WebStreamer(config)
        client = streamer.app.test_client()

        with patch.object(streamer, "save_conf_to_json", return_value=False):
            stopped = client.post("/api/safety", json={"action": "stop"})
            self.assertEqual(stopped.status_code, 500)
            self.assertEqual(config.RUN_LVL, "STOP")
            self.assertTrue(stopped.get_json()["software_stop_active"])

            resumed = client.post("/api/safety", json={"action": "resume"})
            self.assertEqual(resumed.status_code, 500)
            self.assertEqual(config.RUN_LVL, "STOP")
            self.assertTrue(resumed.get_json()["software_stop_active"])

    def test_camera_api_exposes_sensor_ranges_and_rejects_out_of_range_controls(self):
        import tempfile

        class FakePicam:
            camera_controls = {
                "ExposureTime": (100, 100000, 10000),
                "AnalogueGain": (1.0, 16.0, 6.0),
                "AeEnable": (False, True, False),
                "AwbEnable": (False, True, False),
            }

            def __init__(self):
                self.applied = []

            def set_controls(self, controls):
                self.applied.append(dict(controls))

        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        picam = FakePicam()
        config.camera = types.SimpleNamespace(
            pi_mode=True,
            picam=picam,
            _dashboard_image_controls={
                "ExposureTime": 10000,
                "AnalogueGain": 6.0,
                "AeEnable": False,
                "AwbEnable": False,
            },
            requested_frame_rate=30,
            measured_frame_rate=29,
        )
        streamer = WebStreamer(config)
        client = streamer.app.test_client()

        with tempfile.TemporaryDirectory() as tmp_dir, patch("stream.BASE_DIR", tmp_dir):
            status = client.get("/api/camera/settings")
            self.assertEqual(status.status_code, 200)
            camera = status.get_json()["camera"]
            self.assertEqual(camera["control_ranges"]["ExposureTime"], {"min": 100.0, "max": 100000.0})
            self.assertEqual(camera["control_ranges"]["AnalogueGain"], {"min": 1.0, "max": 16.0})

            invalid = client.post("/api/camera/settings", json={"ExposureTime": 100001})
            self.assertEqual(invalid.status_code, 400)
            self.assertEqual(picam.applied, [])

            valid = client.post("/api/camera/settings", json={"ExposureTime": 20000})
            self.assertEqual(valid.status_code, 200)
            self.assertEqual(picam.applied, [{"ExposureTime": 20000}])

    def test_camera_and_processing_rate_report_unavailable_capabilities_cleanly(self):
        streamer = WebStreamer(self.make_config())
        client = streamer.app.test_client()

        camera = client.get("/api/camera/settings")
        self.assertEqual(camera.status_code, 200)
        self.assertFalse(camera.get_json()["camera"]["available"])

        rate = client.get("/api/processing-rate")
        self.assertEqual(rate.status_code, 200)
        self.assertFalse(rate.get_json()["available"])

        config = streamer.config
        config.STREAM_ALLOW_CONTROL = True
        denied = client.post("/api/processing-rate", json={"target_fps": 25})
        self.assertEqual(denied.status_code, 409)

    def test_config_preset_can_be_queried_for_comparison(self):
        import tempfile

        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        client = WebStreamer(config).app.test_client()
        with tempfile.TemporaryDirectory() as tmp_dir, patch("stream.BASE_DIR", tmp_dir):
            saved = client.post("/api/config/presets", json={"action": "save", "name": "Stable"})
            self.assertEqual(saved.status_code, 200, saved.get_data(as_text=True))
            queried = client.get("/api/config/presets?name=Stable")
            self.assertEqual(queried.status_code, 200)
            self.assertIn("config", queried.get_json())

    def test_workspace_schema_migrates_v1_and_protects_future_versions(self):
        import json
        import tempfile

        config = self.make_config()
        streamer = WebStreamer(config)
        client = streamer.app.test_client()
        with tempfile.TemporaryDirectory() as tmp_dir, patch("stream.BASE_DIR", tmp_dir):
            filename = Path(tmp_dir) / "city_workspace.json"
            filename.write_text(json.dumps({
                "version": 1,
                "workspace": {
                    "view": {"tool": "roi_trapezoid", "zoom": 1.4},
                    "annotations": [{"kind": "roi_trapezoid", "x": 0.1, "y": 0.2}],
                },
                "profiles": {},
            }), encoding="utf-8")

            response = client.get("/api/workspace")
            self.assertEqual(response.status_code, 200)
            payload = response.get_json()
            self.assertEqual(payload["version"], 2)
            self.assertEqual(payload["workspace_schema_version"], 2)
            self.assertIsNone(payload["migration_warning"])
            self.assertEqual(payload["workspace"]["schemaVersion"], 2)
            self.assertEqual(payload["workspace"]["view"]["tool"], "select")
            self.assertEqual(payload["workspace"]["view"]["zoom"], 1.4)
            self.assertEqual(payload["workspace"]["annotations"], [])

            future_data = {
                "version": 99,
                "workspace": {"schemaVersion": 99, "view": {"zoom": 2.0}},
                "profiles": {},
            }
            original = json.dumps(future_data)
            filename.write_text(original, encoding="utf-8")
            future_get = client.get("/api/workspace")
            self.assertEqual(future_get.status_code, 200)
            self.assertIn("unsupported", future_get.get_json()["migration_warning"])
            self.assertEqual(future_get.get_json()["workspace"], {})
            rejected = client.post("/api/workspace", json={
                "action": "save_workspace", "workspace": {"view": {"zoom": 1.5}},
            })
            self.assertEqual(rejected.status_code, 409)
            self.assertEqual(filename.read_text(encoding="utf-8"), original)

            future_data = {
                "version": 1,
                "workspace": {"schemaVersion": 99, "view": {"zoom": 2.0}},
                "profiles": {},
            }
            original_nested = json.dumps(future_data)
            filename.write_text(original_nested, encoding="utf-8")
            nested_get = client.get("/api/workspace")
            self.assertIn("schemaVersion 99", nested_get.get_json()["migration_warning"])
            nested_post = client.post("/api/workspace", json={
                "action": "save_workspace", "workspace": {"view": {"zoom": 1.5}},
            })
            self.assertEqual(nested_post.status_code, 409)
            self.assertEqual(filename.read_text(encoding="utf-8"), original_nested)

            with self.assertRaises(ValueError):
                streamer._sanitize_workspace({"schemaVersion": 99, "view": {}})

    def test_workspace_migrates_legacy_visual_custom_roi_annotations(self):
        import tempfile

        client = WebStreamer(self.make_config()).app.test_client()
        with tempfile.TemporaryDirectory() as tmp_dir, patch("stream.BASE_DIR", tmp_dir):
            migrated = client.post(
                "/api/workspace",
                json={"action": "save_workspace", "workspace": {
                    "view": {"tool": "roi_trapezoid", "rightPaneWidth": 380},
                    "annotations": [
                        {
                            "kind": "roi_trapezoid", "x": 0.1, "y": 0.2,
                            "w": 0.5, "h": 0.4, "topFactor": 0.45,
                            "label": "Legacy preview-only region"
                        },
                        {"kind": "marker", "u": 0.25, "v": 0.35, "label": "Keep this note"},
                    ],
                }},
            )
            self.assertEqual(migrated.status_code, 200, migrated.get_data(as_text=True))
            workspace = migrated.get_json()["workspace"]
            self.assertEqual(workspace["schemaVersion"], 2)
            self.assertEqual(workspace["view"]["tool"], "select")
            self.assertEqual(workspace["view"]["rightPaneWidth"], 380.0)
            self.assertEqual(workspace["annotations"], [
                {"kind": "marker", "u": 0.25, "v": 0.35, "label": "Keep this note"}
            ])

            unsupported = client.post(
                "/api/workspace",
                json={"action": "save_workspace", "workspace": {
                    "annotations": [{"kind": "unknown-tool", "u": 0.1, "v": 0.2}],
                }},
            )
            self.assertEqual(unsupported.status_code, 400)

    def test_live_feature_controls_are_gated_and_persisted(self):
        import tempfile

        config = self.make_config()
        config.apply_marker_mode = lambda mode: (
            setattr(config, "WITH_SIGN", mode == "sign"),
            setattr(config, "WITH_APRILTAG", mode == "apriltag"),
            setattr(config, "USE_SIGN", mode == "sign"),
        )
        client = WebStreamer(config).app.test_client()

        before = client.get("/api/features")
        self.assertEqual(before.status_code, 200)
        self.assertFalse(before.get_json()["controls_enabled"])

        config.STREAM_ALLOW_CONTROL = True
        with tempfile.TemporaryDirectory() as tmp_dir, patch("stream.BASE_DIR", tmp_dir):
            enabled = client.post(
                "/api/features",
                json={"feature": "DETECT_OBJECT", "value": True},
            )
            self.assertEqual(enabled.status_code, 200, enabled.get_data(as_text=True))
            self.assertTrue(config.DETECT_OBJECT)
            exported = client.get("/api/config/full").get_json()
            self.assertTrue(exported["advanced"]["DETECT_OBJECT"])

            marker = client.post(
                "/api/features",
                json={"feature": "marker_mode", "value": "apriltag"},
            )
            self.assertEqual(marker.status_code, 200, marker.get_data(as_text=True))
            self.assertTrue(config.WITH_APRILTAG)
            self.assertFalse(config.WITH_SIGN)

            startup_only = client.post(
                "/api/features",
                json={"feature": "TRAFFIC_LIGHTS_ENABLED", "value": True},
            )
            self.assertEqual(startup_only.status_code, 400)

    def test_atomic_state_write_retries_transient_windows_permission_error(self):
        import json
        import os
        import tempfile

        from stream import WebStreamer

        original_replace = os.replace
        replace_attempts = []

        def fail_once(source, destination):
            replace_attempts.append((source, destination))
            if len(replace_attempts) == 1:
                raise PermissionError(5, "Access is denied", destination)
            return original_replace(source, destination)

        with tempfile.TemporaryDirectory() as tmp_dir:
            path = str(Path(tmp_dir) / "race_config_history.json")
            with patch("stream.os.replace", side_effect=fail_once), patch(
                "stream.time.sleep"
            ) as sleep:
                WebStreamer._write_json_atomic(path, {"version": 1, "items": []})

            self.assertEqual(len(replace_attempts), 2)
            sleep.assert_called_once()
            with open(path, "r", encoding="utf-8") as handle:
                self.assertEqual(json.load(handle), {"version": 1, "items": []})

    def test_concurrent_history_records_do_not_overwrite_each_other(self):
        import json
        import tempfile
        from concurrent.futures import ThreadPoolExecutor

        config = self.make_config()
        streamer = WebStreamer(config)

        with tempfile.TemporaryDirectory() as tmp_dir, patch("stream.BASE_DIR", tmp_dir):
            labels = [f"parallel-{index}" for index in range(24)]

            def record(index):
                streamer._record_config_history(labels[index], {"sequence": index})

            with ThreadPoolExecutor(max_workers=8) as executor:
                list(executor.map(record, range(len(labels))))

            history_path = Path(tmp_dir) / "city_config_history.json"
            with history_path.open("r", encoding="utf-8") as handle:
                history = json.load(handle)

        stored_labels = {item["label"] for item in history["items"]}
        self.assertEqual(stored_labels, set(labels))

    def test_video_frame_endpoint_does_not_cache_live_frames(self):
        config = self.make_config()
        config.debug_frames_list = []
        config.stream_frame_seq = 0
        streamer = WebStreamer(config)
        client = streamer.app.test_client()

        publish_debug_frame(
            config,
            np.zeros((32, 48, 3), dtype=np.uint8),
        )
        first = client.get("/video_feed_frame")

        publish_debug_frame(
            config,
            np.full((32, 48, 3), 255, dtype=np.uint8),
        )
        second = client.get("/video_feed_frame")

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertNotEqual(first.data, second.data)
        self.assertEqual(second.headers["X-Stream-Frame-Sequence"], "2")
        self.assertIn("no-store", second.headers["Cache-Control"])

    def test_video_feed_frame_records_jpeg_encode_duration(self):
        config = self.make_config()
        config.runtime_metrics = RuntimeMetrics()
        response = WebStreamer(config).app.test_client().get(
            "/video_feed_frame"
        )

        self.assertEqual(response.status_code, 200)
        timing = config.runtime_metrics.snapshot()["timing"]["stream_encode"]
        self.assertEqual(timing["count"], 1)
        self.assertGreaterEqual(timing["p95_ms"], 0.0)

    def test_missing_video_frame_is_retryable_and_not_cacheable(self):
        config = self.make_config()
        config.debug_frames_list = []
        config.stream_frame_seq = 0
        request_started = time.monotonic()
        response = WebStreamer(config).app.test_client().get(
            "/video_feed_frame"
        )

        self.assertEqual(response.status_code, 204)
        self.assertGreaterEqual(
            config.stream_last_viewer_request_at, request_started
        )
        self.assertIn("no-store", response.headers["Cache-Control"])

    def test_camera_fallback_publishes_a_preview_before_debug_overlay_exists(self):
        import cv2

        config = self.make_config()
        config.debug_frames_list = []
        config.stream_frame_seq = 0
        config.stream_frame_timestamps = []
        camera_frame = np.empty((24, 36, 3), dtype=np.uint8)
        camera_frame[:] = (17, 73, 129)

        # A fresh annotated frame is preferred, but the first valid camera
        # frame must be visible even before debug overlay generation finishes.
        self.assertTrue(publish_camera_frame_fallback(config, camera_frame))
        self.assertEqual(config.stream_frame_seq, 1)

        response = WebStreamer(config).app.test_client().get("/video_feed_frame")
        self.assertEqual(response.status_code, 200)
        decoded = cv2.imdecode(
            np.frombuffer(response.data, dtype=np.uint8), cv2.IMREAD_COLOR
        )
        self.assertIsNotNone(decoded)
        self.assertLessEqual(
            int(np.max(np.abs(decoded[0, 0].astype(np.int16) - np.array([17, 73, 129])))),
            2,
        )

    def test_camera_fallback_does_not_replace_a_fresh_debug_frame(self):
        config = self.make_config()
        config.debug_frames_list = []
        config.stream_frame_seq = 0
        config.stream_frame_timestamps = []
        debug_frame = np.full((20, 30, 3), 211, dtype=np.uint8)
        publish_debug_frame(config, debug_frame)
        original_sequence = config.stream_frame_seq

        camera_frame = np.zeros((20, 30, 3), dtype=np.uint8)
        self.assertFalse(publish_camera_frame_fallback(config, camera_frame))
        self.assertEqual(config.stream_frame_seq, original_sequence)
        np.testing.assert_array_equal(config.debug_frames_list[-1][0, 0], [211, 211, 211])

    def test_frozen_frame_reuses_jpeg_cache_while_live_stream_advances(self):
        import cv2

        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        config.debug_frames_list = [np.zeros((32, 48, 3), dtype=np.uint8)]
        config.stream_frame_seq = 1
        streamer = WebStreamer(config)
        client = streamer.app.test_client()

        with patch("stream.media_api.cv2.imencode", wraps=cv2.imencode) as encode:
            frozen = client.post("/freeze_frame")
            self.assertEqual(frozen.status_code, 200)
            first = client.get("/video_feed_frame")
            self.assertEqual(first.status_code, 200)
            self.assertTrue(first.headers["X-Stream-Frame-Sequence"].startswith("frozen-"))

            # Advancing live sequence numbers must not invalidate the frozen image.
            publish_debug_frame(config, np.full((32, 48, 3), 255, dtype=np.uint8))
            second = client.get("/video_feed_frame")
            self.assertEqual(second.status_code, 200)
            self.assertEqual(first.data, second.data)
            self.assertEqual(encode.call_count, 1)

            resumed = client.post("/unfreeze_frame")
            self.assertEqual(resumed.status_code, 200)
            live = client.get("/video_feed_frame")
            self.assertEqual(live.status_code, 200)
            self.assertNotEqual(first.data, live.data)
            self.assertEqual(encode.call_count, 2)

    def test_stream_jpeg_quality_api_updates_cached_and_live_encoders(self):
        import cv2

        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = True
        streamer = WebStreamer(config)
        client = streamer.app.test_client()

        initial = client.get("/api/stream/quality")
        self.assertEqual(initial.status_code, 200)
        self.assertEqual(initial.get_json()["quality"], 85)
        self.assertTrue(initial.get_json()["runtime_only"])

        with patch("stream.media_api.cv2.imencode", wraps=cv2.imencode) as encode:
            first = client.get("/video_feed_frame")
            self.assertEqual(first.status_code, 200)
            self.assertEqual(first.headers["X-Stream-JPEG-Quality"], "85")

            changed = client.post("/api/stream/quality", json={"quality": 60})
            self.assertEqual(changed.status_code, 200)
            self.assertEqual(changed.get_json()["quality"], 60)
            self.assertEqual(config.STREAM_JPEG_QUALITY, 60)

            # Same source frame ID: changing quality must invalidate cached JPEG.
            second = client.get("/video_feed_frame")
            self.assertEqual(second.status_code, 200)
            self.assertEqual(second.headers["X-Stream-JPEG-Quality"], "60")
            self.assertEqual(encode.call_count, 2)
            self.assertEqual(
                encode.call_args_list[0].args[2],
                [cv2.IMWRITE_JPEG_QUALITY, 85],
            )
            self.assertEqual(
                encode.call_args_list[1].args[2],
                [cv2.IMWRITE_JPEG_QUALITY, 60],
            )

        self.assertEqual(client.get("/api/stream/quality").get_json()["quality"], 60)
        invalid = client.post("/api/stream/quality", json={"quality": 101})
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(config.STREAM_JPEG_QUALITY, 60)

    def test_stream_jpeg_quality_mutation_respects_read_only_mode(self):
        config = self.make_config()
        config.STREAM_ALLOW_CONTROL = False
        client = WebStreamer(config).app.test_client()

        self.assertEqual(client.get("/api/stream/quality").status_code, 200)
        denied = client.post("/api/stream/quality", json={"quality": 50})
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(getattr(config, "STREAM_JPEG_QUALITY", 85), 85)

    def test_mjpeg_encoder_uses_active_jpeg_quality(self):
        import cv2

        config = self.make_config()
        config.STREAM_JPEG_QUALITY = 45
        streamer = WebStreamer(config)
        client = streamer.app.test_client()

        with patch("stream.media_api.cv2.imencode", wraps=cv2.imencode) as encode:
            response = client.get("/video_feed", buffered=False)
            try:
                next(iter(response.response))
            finally:
                response.close()

        self.assertGreaterEqual(encode.call_count, 1)
        self.assertEqual(
            encode.call_args_list[0].args[2],
            [cv2.IMWRITE_JPEG_QUALITY, 45],
        )

    def test_dashboard_request_pause_is_distinct_from_robot_stop(self):
        stream_dir = PYTHON_ROOT / "stream"
        core = self.read_stream_runtime_js_source()
        template = self.read_stream_template_source()
        self.assertIn("Pause Dashboard Requests", template)
        self.assertIn("Resume Dashboard Requests", core)
        self.assertIn("clearInterval(fetchFrameTimer)", core)
        self.assertIn("Dashboard polling paused; robot motion is unchanged", core)
        self.assertIn("window.setStreamExtensionPollingEnabled(false)", core)
        self.assertIn("window.setStreamExtensionPollingEnabled(true)", core)
        extensions = self.read_stream_extension_modules()
        self.assertIn("clearInterval(extHealthTimer)", extensions)
        self.assertIn("clearInterval(extSettingsTimer)", extensions)
        self.assertIn("extSettingsTimer=setInterval", extensions)
        self.assertIn("if(extensionPollingEnabled){", extensions)
        # The polling button must never send a RUN_LVL/safety mutation.
        stop_handler = core.split("function setDashboardRequestsActive", 1)[1].split(
            "Advanced API Sync", 1
        )[0]
        self.assertNotIn("/api/safety", stop_handler)
        self.assertIn("RUN_LVL", template)
        self.assertIn("does not stop the robot or change RUN_LVL", template)


    def test_manual_controller_angle_limit_accepts_numeric_entry(self):
        manual_ui = (PYTHON_ROOT / "test" / "test_manual_control.py").read_text(
            encoding="utf-8"
        )

        self.assertIn(
            'id="angle_limit_number" class="angle-limit-number" type="number" min="10" max="90"',
            manual_ui,
        )
        self.assertIn("angleLimitSlider.value=String(value)", manual_ui)
        self.assertIn(
            "angleLimitNumber.addEventListener('change',()=>syncAngleLimitNumber(true))",
            manual_ui,
        )
        self.assertIn(
            "socket.emit('set_setting',{key:'angle_limit_deg',value:value})",
            manual_ui,
        )
        self.assertIn(
            "document.activeElement.id !== 'angle_limit_number'",
            manual_ui,
        )



    def test_python_log_console_uses_runtime_logs_and_has_a_dedicated_tab(self):
        import stream
        import time

        entry = {
            "timestamp": time.time(),
            "level": "ERROR",
            "logger": "modes.race.race",
            "message": "unit-python-log-console-regression",
        }
        with stream._STREAM_LOG_LOCK:
            stream._STREAM_LOGS.append(entry)
        try:
            response = WebStreamer(self.make_config()).app.test_client().get(
                "/api/logs?limit=20&q=unit-python-log-console-regression"
            )
            self.assertEqual(response.status_code, 200)
            payload = response.get_json()
            self.assertTrue(any(
                item.get("message") == entry["message"]
                for item in payload.get("items", [])
            ))
        finally:
            with stream._STREAM_LOG_LOCK:
                try:
                    stream._STREAM_LOGS.remove(entry)
                except ValueError:
                    pass

        stream_dir = PYTHON_ROOT / "stream"
        template = self.read_stream_template_source()
        core = self.read_stream_runtime_js_source()
        css = self.read_stream_css_source()
        self.assertIn('data-console-tab="python"', template)
        self.assertIn('id="console_python"', template)
        self.assertIn("fetch('/api/logs?limit=200'", core)
        self.assertIn("workspacePythonLogs", core)
        self.assertIn("console_python').hidden=consoleTab!=='python'", core)
        self.assertIn('id="settings_drawer_backdrop"', template)
        self.assertIn("right: max(4px, env(safe-area-inset-right, 0px))", css)
        self.assertIn("Mobile polish: a true right-side settings drawer", css)
        extensions = self.read_stream_extension_modules()
        self.assertIn("['events','api','python'].forEach(renderWorkspaceEventLog)", extensions)
        self.assertIn("python_logs:workspacePythonLogs", extensions)

    def test_ctrl_c_interrupted_shared_camera_wait_is_not_marked_as_runtime_fault(self):
        race_source = (
            PYTHON_ROOT / "modes" / "race" / "race.py"
        ).read_text(encoding="utf-8")
        self.assertIn(
            "isinstance(e, InterruptedError) and self._shutdown_requested()",
            race_source,
        )
        self.assertIn(
            "exiting Race loop cleanly",
            race_source,
        )
        city_source = (
            PYTHON_ROOT / "modes" / "city" / "city.py"
        ).read_text(encoding="utf-8")
        self.assertIn(
            "isinstance(e, InterruptedError) and self._shutdown_requested()",
            city_source,
        )
        self.assertIn(
            "exiting City loop cleanly",
            city_source,
        )
        stream_source = (PYTHON_ROOT / "stream" / "__init__.py").read_text(
            encoding="utf-8"
        )
        self.assertIn(
            "Stream dashboard closed; HTTP server socket released",
            stream_source,
        )


    def test_toolbar_active_state_tooltips_and_view_permissions_stay_in_sync(self):
        stream_dir = PYTHON_ROOT / "stream"
        core = self.read_stream_runtime_js_source()
        extensions = self.read_stream_extension_modules()
        template = self.read_stream_template_source()
        css = self.read_stream_css_source()

        # The same toolbar pressed-state styling is used by Pan/Select and Console.
        self.assertIn("toolButton.setAttribute('aria-pressed',String(visible))", core)
        self.assertIn('.tool-button[aria-pressed="true"]', css)
        self.assertIn("button.removeAttribute('title')", core)
        self.assertIn("button.querySelector('.tool-tip')", core)
        self.assertIn("window.syncStreamOverlayControlUI=syncOverlayControlUI", core)
        self.assertIn("window.syncStreamOverlayControlUI()", extensions)
        self.assertIn("view.viewLocked===true", extensions)
        self.assertNotIn("lane_center_guide", core)

        # No "Live" banner is left below the canvas; frozen/paused states remain.
        self.assertNotIn("Camera frame: Live", core)
        self.assertIn("frameModeDisplay.hidden = !paused && !isFrozen", core)
        self.assertIn("Frozen frame · precise tuning", core)

        # Login and write permission are separate: readonly mode disables writes
        # immediately while keeping visual inspection controls available.
        self.assertIn("syncStreamPermissionUI();", core)
        self.assertIn("document.documentElement.dataset.streamControlPermission=permission", core)
        self.assertIn("'show_rects'", core)
        self.assertIn("'ext_overlays'", core)
        self.assertIn("Read-only dashboard: runtime/configuration changes are disabled", core)
        toolbar = template.split('<aside class="left-toolbar"', 1)[1].split("</aside>", 1)[0]
        self.assertNotIn("title=", toolbar)
        self.assertIn('aria-label="Show ROI overlays"', toolbar)
        self.assertIn('aria-label="Open Event Console" aria-pressed="false"', toolbar)
        self.assertIn('id="frame_mode" class="small status-line" hidden></div>', template)

    def test_project_uses_one_custom_tooltip_system(self):
        stream_dir = PYTHON_ROOT / "stream"
        tooltip_js = (stream_dir / "static" / "stream-tooltips.js").read_text(encoding="utf-8")
        tooltip_css = (stream_dir / "static" / "css" / "stream-tooltips.css").read_text(encoding="utf-8")
        manifest = (stream_dir / "static" / "stream.css").read_text(encoding="utf-8")
        scripts = (stream_dir / "templates" / "stream" / "partials" / "_scripts.html").read_text(encoding="utf-8")
        simulator = (stream_dir / "templates" / "simulator_editor.html").read_text(encoding="utf-8")
        runtime_panels = (stream_dir / "templates" / "stream" / "js" / "_runtime_panels.js").read_text(encoding="utf-8")
        workspace_shortcuts = (stream_dir / "templates" / "stream" / "js" / "_workspace_shortcuts.js").read_text(encoding="utf-8")
        design_system = (stream_dir / "static" / "css" / "stream-design-system.css").read_text(encoding="utf-8")

        self.assertIn('css/stream-tooltips.css', manifest)
        self.assertIn("filename='stream-tooltips.js'", scripts)
        self.assertIn("filename='stream-tooltips.js'", simulator)
        for behavior in ("MutationObserver", "pointerover", "pointerout", "focusin", "aria-describedby", "aria-description", "pendingTrigger", "keyboardFocusedTrigger", "document.documentElement.appendChild(portal)", "offsetWidth"):
            self.assertIn(behavior, tooltip_js)
        self.assertIn("stream-global-tooltip", tooltip_css)
        self.assertIn("linear-gradient", tooltip_css)
        self.assertIn("tooltip.dataset.streamTooltip=text", runtime_panels)
        self.assertIn("removeAttribute('title')", runtime_panels)
        self.assertIn("stream_global_tooltip", tooltip_js)
        self.assertNotIn("installRunLevelStatusPortal", workspace_shortcuts)
        self.assertNotIn("safety-status-portal", workspace_shortcuts + design_system)
        self.assertIn("safety-state-tooltip::after", design_system)


    def test_settings_center_deep_link_mobile_navigation_and_dirty_category_state(self):
        stream_dir = PYTHON_ROOT / "stream"
        settings_html = (stream_dir / "templates" / "stream" / "partials" / "_settings_center.html").read_text(encoding="utf-8")
        settings_js = (stream_dir / "templates" / "stream" / "js" / "_settings_center.js").read_text(encoding="utf-8")
        settings_css = (stream_dir / "static" / "css" / "stream-settings.css").read_text(encoding="utf-8")
        auth_js = (stream_dir / "static" / "stream-auth.js").read_text(encoding="utf-8")
        auth_api = (stream_dir / "auth_api.py").read_text(encoding="utf-8")

        self.assertIn('id="stream_settings_menu_toggle"', settings_html)
        self.assertIn('id="stream_settings_sidebar_backdrop"', settings_html)
        self.assertIn('id="stream_settings_search_toggle"', settings_html)
        self.assertIn('id="stream_settings_search_panel"', settings_html)
        self.assertIn('id="stream_settings_home"', settings_html)
        self.assertNotIn('id="stream_settings_done"', settings_html)
        self.assertIn('data-settings-dirty="tracking"', settings_html)
        self.assertIn("CATEGORY_ROUTE_SLUGS", settings_js)
        self.assertIn("line-tracking", settings_js)
        self.assertIn("aliases[slug]||aliases[normalize(slug)]", settings_js)
        self.assertIn("'pid-tuning','pid tuning'", settings_js)
        self.assertIn("open-dialogs", settings_js)
        self.assertIn("scrollTop", settings_js)
        self.assertIn("syncStreamSettingsDialogUrl", settings_js)
        self.assertIn("CATEGORY_GROUPS", settings_js)
        self.assertIn("motion:['motion-speed','motion-hardcode','motion-servo','pid','maneuver']", settings_js)
        self.assertIn("control.id==='stream_settings_search'", settings_js)
        self.assertIn("inTrackedDialog", settings_js)
        self.assertIn(".settings-center.is-mobile-nav-open .settings-center-sidebar", settings_css)
        self.assertIn("flex-direction:column!important", settings_css)
        self.assertIn("height:56px!important", settings_css)
        self.assertIn("translateX(-105%)", settings_css)
        self.assertIn("background:transparent!important", settings_css)
        self.assertIn("encodeURIComponent(currentTarget)", auth_js)
        self.assertIn("_safe_login_next", auth_api)

    def test_header_controls_stay_left_while_panel_toggle_is_pinned_right(self):
        stream_dir = PYTHON_ROOT / "stream"
        template = self.read_stream_template_source()
        css = self.read_stream_css_source()

        header_start = template.index('<div class="controls editor-controls"')
        header_end = template.index('<div class="workspace-main">', header_start)
        header = template[header_start:header_end]
        left_group = header.index('class="editor-controls-left"')
        right_group = header.index('class="editor-controls-right"')
        self.assertLess(left_group, right_group)
        self.assertLess(
            header.index('id="variable_select"'),
            header.index('id="toggle_dock_btn"'),
        )
        self.assertIn('class="editor-control-group editor-selection-group"', header)
        self.assertIn('class="editor-control-group editor-view-group"', header)
        self.assertIn('class="editor-control-group editor-settings-group"', header)
        self.assertEqual(header.count('class="editor-control-divider"'), 2)
        self.assertIn('role="separator" aria-orientation="vertical"', header)
        self.assertIn(".editor-controls > .editor-controls-left", css)
        self.assertIn(".editor-controls > .editor-controls-right", css)
        self.assertIn("border-left: 1px solid #344457", css)
        self.assertIn("@media (max-width: 720px)", css)
        self.assertIn("flex: 1 1 0 !important;", css)


    def test_race_safety_settings_are_stopped_mode_scoped_and_firmware_synced(self):
        race = self.make_config()
        race.MODE = "race"
        race.STREAM_ALLOW_CONTROL = True
        race.RUN_LVL = "STOP"
        race.RACE_LANE_SAFETY_STOP_ENABLED = True
        race.RACE_FRONT_SENSOR_GUARD_ENABLED = True
        race.CONFIDENCE_AWARE_ENABLED = False
        race.ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED = False

        class FakeRaceController:
            def __init__(self):
                self.calls = []

            def sync_front_sensor_guard(self, force=False):
                self.calls.append((race.RACE_FRONT_SENSOR_GUARD_ENABLED, force))
                return True

        race.robot_controller = FakeRaceController()
        client = WebStreamer(race).app.test_client()
        updated = client.post("/set_advanced", json={
            "RACE_LANE_SAFETY_STOP_ENABLED": False,
            "RACE_FRONT_SENSOR_GUARD_ENABLED": False,
        })
        self.assertEqual(updated.status_code, 200, updated.get_json())
        self.assertFalse(race.RACE_LANE_SAFETY_STOP_ENABLED)
        self.assertFalse(race.RACE_FRONT_SENSOR_GUARD_ENABLED)
        self.assertEqual(race.robot_controller.calls[-1], (False, True))
        persisted = json.loads(
            (Path(self._stream_test_directory.name) / "race.json").read_text(encoding="utf-8")
        )
        self.assertFalse(persisted["RACE_LANE_SAFETY_STOP_ENABLED"])
        self.assertFalse(persisted["RACE_FRONT_SENSOR_GUARD_ENABLED"])

    def test_confidence_and_adaptive_settings_are_saved_with_measured_geometry(self):
        race = self.make_config()
        race.MODE = "race"
        race.STREAM_ALLOW_CONTROL = True
        race.RUN_LVL = "MOVE"
        race.WITHOUT_ARDUINO = False
        race.CONFIDENCE_AWARE_ENABLED = False
        race.CONFIDENCE_SLOW_THRESHOLD = 0.65
        race.CONFIDENCE_STOP_THRESHOLD = 0.30
        race.ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED = False
        race.OBSTACLE_TRIGGER_DISTANCE_CM = 35.0
        race.OBSTACLE_STOP_DISTANCE_CM = 4.0
        race.OBSTACLE_LANE_WIDTH_CM = None
        race.OBSTACLE_ROBOT_WIDTH_CM = None
        race.OBSTACLE_CLEARANCE_CM = None
        race.ENCODER_PULSE_DISTANCE_CM = 0.42
        race.ENCODER_WHEELBASE_CM = 24.0
        race.ENCODER_ROAD_ANGLE_MIN_DEG = -18.0
        race.ENCODER_ROAD_ANGLE_MAX_DEG = 18.0
        race.MIN_SERVO_ANGLE = 55.0
        race.MAX_SERVO_ANGLE = 125.0
        race.SERVO_CENTER = 95.0
        race.LANE_LOSS_PULSE_RECOVERY_ENABLED = False
        client = WebStreamer(race).app.test_client()

        settings = client.get("/get_advanced").get_json()["advanced"]
        self.assertIsNone(settings["OBSTACLE_LANE_WIDTH_CM"])
        self.assertEqual(settings["CONFIDENCE_SLOW_THRESHOLD"], 0.65)

        moving = client.post(
            "/set_advanced",
            json={"CONFIDENCE_SLOW_THRESHOLD": 0.75},
        )
        self.assertEqual(moving.status_code, 400, moving.get_json())
        self.assertEqual(race.CONFIDENCE_SLOW_THRESHOLD, 0.65)

        race.RUN_LVL = "STOP"
        tuned = client.post(
            "/set_advanced",
            json={
                "CONFIDENCE_AWARE_ENABLED": True,
                "CONFIDENCE_SLOW_THRESHOLD": 0.78,
                "CONFIDENCE_STOP_THRESHOLD": 0.24,
                "OBSTACLE_TRIGGER_DISTANCE_CM": 45.0,
                "OBSTACLE_STOP_DISTANCE_CM": 6.0,
                "OBSTACLE_LANE_WIDTH_CM": 60.0,
                "OBSTACLE_ROBOT_WIDTH_CM": 28.0,
                "OBSTACLE_CLEARANCE_CM": 6.0,
                "ENCODER_PULSE_DISTANCE_CM": 0.43,
                "ENCODER_WHEELBASE_CM": 25.0,
                "ENCODER_ROAD_ANGLE_MIN_DEG": -19.0,
                "ENCODER_ROAD_ANGLE_MAX_DEG": 19.0,
            },
        )
        self.assertEqual(tuned.status_code, 200, tuned.get_json())
        self.assertTrue(race.CONFIDENCE_AWARE_ENABLED)
        self.assertEqual(race.CONFIDENCE_SLOW_THRESHOLD, 0.78)
        self.assertEqual(race.CONFIDENCE_STOP_THRESHOLD, 0.24)
        self.assertEqual(race.OBSTACLE_LANE_WIDTH_CM, 60.0)

        bad_geometry = client.post(
            "/set_advanced",
            json={
                "ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED": True,
                "OBSTACLE_LANE_WIDTH_CM": None,
            },
        )
        self.assertEqual(bad_geometry.status_code, 400, bad_geometry.get_json())
        self.assertIn("measured lane width", bad_geometry.get_json()["message"])
        self.assertFalse(race.ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED)

        enabled = client.post(
            "/set_advanced",
            json={"ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED": True},
        )
        self.assertEqual(enabled.status_code, 200, enabled.get_json())
        self.assertTrue(race.ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED)
        persisted = json.loads(
            (Path(self._stream_test_directory.name) / "race.json").read_text(encoding="utf-8")
        )
        self.assertEqual(persisted["CONFIDENCE_SLOW_THRESHOLD"], 0.78)
        self.assertEqual(persisted["OBSTACLE_TRIGGER_DISTANCE_CM"], 45.0)
        self.assertEqual(persisted["OBSTACLE_LANE_WIDTH_CM"], 60.0)
        self.assertEqual(persisted["ENCODER_PULSE_DISTANCE_CM"], 0.43)
        self.assertEqual(persisted["ENCODER_WHEELBASE_CM"], 25.0)
        self.assertEqual(persisted["ENCODER_ROAD_ANGLE_MIN_DEG"], -19.0)
        self.assertEqual(persisted["ENCODER_ROAD_ANGLE_MAX_DEG"], 19.0)
        self.assertTrue(persisted["ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED"])

    def test_settings_panel_contains_advanced_confidence_and_obstacle_tuning(self):
        template = self.read_stream_template_source()
        for control_id in (
            "ext_confidence_slow_threshold",
            "ext_confidence_stop_threshold",
            "ext_adaptive_trigger_distance",
            "ext_adaptive_stop_distance",
            "ext_adaptive_lane_width",
            "ext_adaptive_robot_width",
            "ext_adaptive_clearance", "ext_adaptive_pulse_distance",
            "ext_adaptive_wheelbase", "ext_adaptive_road_angle_min",
            "ext_adaptive_road_angle_max",
        ):
            with self.subTest(control_id=control_id):
                self.assertIn(f'id="{control_id}"', template)

    def test_safety_settings_cannot_be_changed_while_moving(self):
        city = self.make_config()
        city.STREAM_ALLOW_CONTROL = True
        city.RUN_LVL = "MOVE"
        city.CITY_LANE_SAFETY_STOP_ENABLED = False
        client = WebStreamer(city).app.test_client()
        response = client.post("/set_advanced", json={"CITY_LANE_SAFETY_STOP_ENABLED": True})
        self.assertEqual(response.status_code, 400, response.get_json())
        self.assertIn("RUN_LVL=STOP", response.get_json()["message"])
        self.assertFalse(city.CITY_LANE_SAFETY_STOP_ENABLED)

    def test_race_adaptive_obstacle_requires_physical_arduino(self):
        race = self.make_config()
        race.MODE = "race"
        race.STREAM_ALLOW_CONTROL = True
        race.RUN_LVL = "STOP"
        race.WITHOUT_ARDUINO = True
        race.RACE_LANE_SAFETY_STOP_ENABLED = True
        race.RACE_FRONT_SENSOR_GUARD_ENABLED = True
        race.CONFIDENCE_AWARE_ENABLED = False
        race.ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED = False
        client = WebStreamer(race).app.test_client()
        response = client.post(
            "/set_advanced", json={"ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED": True}
        )
        self.assertEqual(response.status_code, 400, response.get_json())
        self.assertIn("physical Arduino", response.get_json()["message"])
        self.assertFalse(race.ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED)

if __name__ == "__main__":
    unittest.main()
