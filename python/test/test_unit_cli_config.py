import argparse
import contextlib
import io
import sys
import types
import unittest
from unittest.mock import patch

from main import _apply_cli_overrides
from utils.parser import parse_args


class CliConfigPrecedenceTests(unittest.TestCase):
    def test_target_fps_default_and_explicit_values_propagate(self):
        # No CLI override must leave a JSON-persisted target rate untouched.
        self.assertIsNone(parse_args([]).target_fps)
        config = types.SimpleNamespace(TARGET_PROCESSING_FPS=22.0)
        args = parse_args(["--mode", "race"])
        _apply_cli_overrides(config, args)
        self.assertEqual(config.TARGET_PROCESSING_FPS, 22.0)

        args = parse_args(["--mode", "race", "--target-fps", "25"])
        _apply_cli_overrides(config, args)
        self.assertEqual(config.TARGET_PROCESSING_FPS, 25.0)

        for target in (20, 15):
            args = parse_args(["--target-fps", str(target)])
            _apply_cli_overrides(config, args)
            self.assertEqual(config.TARGET_PROCESSING_FPS, float(target))

    def test_settings_owned_features_and_thresholds_survive_absent_cli_overrides(self):
        args = parse_args(["--mode", "race"])
        self.assertIsNone(args.confidence_aware)
        self.assertIsNone(args.adaptive_obstacle_avoidance)
        self.assertIsNone(args.confidence_slow_threshold)
        self.assertIsNone(args.confidence_stop_threshold)
        self.assertIsNone(args.obstacle_trigger_distance_cm)
        self.assertIsNone(args.obstacle_stop_distance_cm)

        config = types.SimpleNamespace(
            STREAM=True,
            CONFIDENCE_AWARE_ENABLED=True,
            CONFIDENCE_SLOW_THRESHOLD=0.72,
            CONFIDENCE_STOP_THRESHOLD=0.24,
            ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED=True,
            OBSTACLE_TRIGGER_DISTANCE_CM=42.0,
            OBSTACLE_STOP_DISTANCE_CM=5.0,
            OBSTACLE_LANE_WIDTH_CM=52.0,
            OBSTACLE_ROBOT_WIDTH_CM=24.0,
            OBSTACLE_CLEARANCE_CM=6.0,
        )
        _apply_cli_overrides(config, args)

        self.assertTrue(config.CONFIDENCE_AWARE_ENABLED)
        self.assertEqual(config.CONFIDENCE_SLOW_THRESHOLD, 0.72)
        self.assertEqual(config.CONFIDENCE_STOP_THRESHOLD, 0.24)
        self.assertTrue(config.ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED)
        self.assertEqual(config.OBSTACLE_TRIGGER_DISTANCE_CM, 42.0)
        self.assertEqual(config.OBSTACLE_STOP_DISTANCE_CM, 5.0)
        self.assertEqual(config.OBSTACLE_LANE_WIDTH_CM, 52.0)
        self.assertEqual(config.OBSTACLE_ROBOT_WIDTH_CM, 24.0)
        self.assertEqual(config.OBSTACLE_CLEARANCE_CM, 6.0)

        explicit = parse_args([
            "--mode", "race", "--confidence-aware", "--adaptive-obstacle-avoidance",
            "--confidence-slow-threshold", "0.8", "--confidence-stop-threshold", "0.2",
            "--obstacle-trigger-distance-cm", "48", "--obstacle-stop-distance-cm", "6",
            "--obstacle-lane-width-cm", "60", "--obstacle-robot-width-cm", "26",
            "--obstacle-clearance-cm", "7",
        ])
        _apply_cli_overrides(config, explicit)
        self.assertTrue(config.CONFIDENCE_AWARE_ENABLED)
        self.assertTrue(config.ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED)
        self.assertEqual(config.CONFIDENCE_SLOW_THRESHOLD, 0.8)
        self.assertEqual(config.CONFIDENCE_STOP_THRESHOLD, 0.2)
        self.assertEqual(config.OBSTACLE_TRIGGER_DISTANCE_CM, 48.0)
        self.assertEqual(config.OBSTACLE_STOP_DISTANCE_CM, 6.0)
        self.assertEqual(config.OBSTACLE_LANE_WIDTH_CM, 60.0)
        self.assertEqual(config.OBSTACLE_ROBOT_WIDTH_CM, 26.0)
        self.assertEqual(config.OBSTACLE_CLEARANCE_CM, 7.0)

    def test_adaptive_obstacle_validation_uses_persisted_settings(self):
        from main import _validate_opt_in_features

        config = types.SimpleNamespace(
            MIDDLEWARE_ENABLED=True,
            WITHOUT_ARDUINO=False,
            STREAM=True,
            USE_ML_LANE_DETECTOR=False,
            ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED=True,
            CONFIDENCE_AWARE_ENABLED=True,
            CONFIDENCE_SLOW_THRESHOLD=0.7,
            CONFIDENCE_STOP_THRESHOLD=0.25,
            ENCODER_PULSE_DISTANCE_CM=0.4,
            ENCODER_WHEELBASE_CM=25.0,
            ENCODER_ROAD_ANGLE_MIN_DEG=-25.0,
            ENCODER_ROAD_ANGLE_MAX_DEG=25.0,
            MIN_SERVO_ANGLE=55.0,
            MAX_SERVO_ANGLE=125.0,
            SERVO_CENTER=95,
            OBSTACLE_TRIGGER_DISTANCE_CM=40.0,
            OBSTACLE_STOP_DISTANCE_CM=5.0,
            OBSTACLE_LANE_WIDTH_CM=55.0,
            OBSTACLE_ROBOT_WIDTH_CM=25.0,
            OBSTACLE_CLEARANCE_CM=5.0,
        )
        _validate_opt_in_features(config, parse_args(["--mode", "race", "--stream"]))

        config.OBSTACLE_LANE_WIDTH_CM = None
        with self.assertRaisesRegex(SystemExit, "OBSTACLE_LANE_WIDTH_CM"):
            _validate_opt_in_features(config, parse_args(["--mode", "race", "--stream"]))

        config.OBSTACLE_LANE_WIDTH_CM = 55.0
        config.ENCODER_WHEELBASE_CM = -1.0
        with self.assertRaisesRegex(SystemExit, "ENCODER_WHEELBASE_CM"):
            _validate_opt_in_features(config, parse_args(["--mode", "race", "--stream"]))

        config.ENCODER_WHEELBASE_CM = 24.0
        config.ENCODER_ROAD_ANGLE_MIN_DEG = float("nan")
        with self.assertRaisesRegex(SystemExit, "road-wheel calibration"):
            _validate_opt_in_features(config, parse_args(["--mode", "race", "--stream"]))

    def test_race_stop_start_and_finish_require_an_enabled_marker_detector(self):
        from main import _validate_opt_in_features

        config = types.SimpleNamespace(
            WITH_SIGN=False,
            WITH_APRILTAG=False,
            SIGN_DETECTOR_METHOD="yolo",
            RACE_STOP_ABSENCE_SECONDS=1.0,
            RACE_STOP_CONFIDENCE_THRESHOLD=0.2,
            ENCODER_PULSE_DISTANCE_CM=None,
            ENCODER_WHEELBASE_CM=None,
            ENCODER_ROAD_ANGLE_MIN_DEG=None,
            ENCODER_ROAD_ANGLE_MAX_DEG=None,
        )
        for argv in (
            ["--mode", "race", "--race-start-on-stop-sign"],
            ["--mode", "race", "--race-finish-after-seconds", "10", "--race-finish-speed", "100"],
        ):
            with self.subTest(argv=argv), self.assertRaisesRegex(
                SystemExit, "requires an enabled STOP marker detector"
            ):
                _validate_opt_in_features(config, parse_args(argv))

        config.WITH_SIGN = True
        _validate_opt_in_features(
            config, parse_args(["--mode", "race", "--race-start-on-stop-sign"])
        )
        config.WITH_SIGN = True
        config.WITH_APRILTAG = False
        config.SIGN_DETECTOR_METHOD = "svm"
        with self.assertRaisesRegex(SystemExit, "requires the YOLO detector"):
            _validate_opt_in_features(
                config, parse_args(["--mode", "race", "--race-start-on-stop-sign"])
            )

        config.WITH_SIGN = False
        config.WITH_APRILTAG = True
        # AprilTag STOP IDs do not depend on YOLO's confidence field.
        _validate_opt_in_features(
            config, parse_args(["--mode", "race", "--race-start-on-stop-sign"])
        )

    def test_auxiliary_process_pool_is_strictly_opt_in_and_cpu_limit_is_optional(self):
        default_args = parse_args(["--mode", "city"])
        self.assertFalse(default_args.process_pool)
        self.assertIsNone(default_args.process_pool_max_workers)

        config = types.SimpleNamespace(
            AUXILIARY_DETECTOR_PROCESS_POOL_ENABLED=True,
            AUXILIARY_DETECTOR_PROCESS_POOL_MAX_WORKERS=4,
            MULTIPROCESS_CAMERA=True,
            MULTIPROCESS_SIGN_DETECTOR=True,
        )
        _apply_cli_overrides(config, default_args)
        self.assertFalse(config.AUXILIARY_DETECTOR_PROCESS_POOL_ENABLED)
        self.assertIsNone(config.AUXILIARY_DETECTOR_PROCESS_POOL_MAX_WORKERS)
        self.assertFalse(config.MULTIPROCESS_CAMERA)
        self.assertFalse(config.MULTIPROCESS_SIGN_DETECTOR)

        args = parse_args([
            "--mode", "race", "--process-pool",
            "--process-pool-max-workers", "2",
        ])
        self.assertTrue(args.process_pool)
        self.assertEqual(args.process_pool_max_workers, 2)
        _apply_cli_overrides(config, args)
        self.assertTrue(config.AUXILIARY_DETECTOR_PROCESS_POOL_ENABLED)
        self.assertEqual(config.AUXILIARY_DETECTOR_PROCESS_POOL_MAX_WORKERS, 2)
        self.assertTrue(config.MULTIPROCESS_CAMERA)
        self.assertTrue(config.MULTIPROCESS_SIGN_DETECTOR)
        self.assertEqual(config.MULTIPROCESS_SIGN_INTRA_OP_THREADS, 1)

    def test_auxiliary_process_pool_rejects_missing_flag_and_simulator_mode(self):
        with self.assertRaises(SystemExit):
            parse_args([
                "--mode", "city", "--process-pool-max-workers", "2"
            ])
        with self.assertRaises(SystemExit):
            parse_args(["--mode", "avis", "--process-pool"])
        with self.assertRaises(SystemExit):
            parse_args([
                "--mode", "city", "--process-pool",
                "--process-pool-max-workers", "65",
            ])

    def test_multiprocess_camera_is_strictly_opt_in(self):
        config = types.SimpleNamespace(MULTIPROCESS_CAMERA=True)

        args = parse_args([])
        self.assertFalse(args.multiprocess_camera)
        _apply_cli_overrides(config, args)
        self.assertFalse(config.MULTIPROCESS_CAMERA)

        args = parse_args(["--multiprocess-camera"])
        self.assertTrue(args.multiprocess_camera)
        _apply_cli_overrides(config, args)
        self.assertTrue(config.MULTIPROCESS_CAMERA)

    def test_target_fps_rejects_invalid_values(self):
        for target in ("0", "-1", "nan", "inf", "-inf", "bad"):
            with self.subTest(target=target), self.assertRaises(SystemExit):
                parse_args(["--target-fps", target])

    def test_help_describes_processing_rate_and_camera_distinction(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), self.assertRaises(SystemExit) as caught:
            parse_args(["--help"])
        self.assertEqual(caught.exception.code, 0)
        help_text = " ".join(output.getvalue().split())
        self.assertIn("vision-processing cycles", help_text)
        self.assertIn("does not set camera FPS", help_text)
        self.assertIn("default: 30", help_text)
        self.assertIn("saved in the active mode JSON", help_text)

    def test_absent_override_flags_do_not_change_config(self):
        with patch.object(sys, "argv", ["main.py"]):
            args = parse_args()

        self.assertIsNone(args.debug)
        self.assertFalse(args.stream)
        self.assertIsNone(args.camera_mode)
        self.assertIsNone(args.camera_index)

    def test_stream_only_disables_local_debug_rendering_unless_explicitly_requested(self):
        config = types.SimpleNamespace(DEBUG=True, STREAM=False)

        _apply_cli_overrides(
            config, parse_args(["--mode", "city", "--stream"])
        )
        self.assertTrue(config.STREAM)
        self.assertFalse(config.DEBUG)

        _apply_cli_overrides(
            config, parse_args(["--mode", "city", "--stream", "--debug"])
        )
        self.assertTrue(config.STREAM)
        self.assertTrue(config.DEBUG)

    def test_explicit_flags_are_recorded(self):
        with patch.object(
            sys,
            "argv",
            [
                "main.py",
                "--debug",
                "--camera-mode",
                "webcam",
                "--camera-index",
                "2",
            ],
        ):
            args = parse_args()

        self.assertTrue(args.debug)
        self.assertEqual(args.camera_mode, "webcam")
        self.assertEqual(args.camera_index, 2)

    def test_camera_and_sign_execution_backends_are_independent(self):
        for flag, expected_camera, expected_sign in (
            ("--multiprocess-camera", True, False),
            ("--multiprocess", True, True),
        ):
            with self.subTest(flag=flag):
                with patch.object(sys, "argv", ["main.py", flag]):
                    args = parse_args()
                config = types.SimpleNamespace()
                _apply_cli_overrides(config, args)
                self.assertTrue(args.multiprocess_camera)
                self.assertEqual(config.MULTIPROCESS_CAMERA, expected_camera)
                self.assertEqual(config.MULTIPROCESS_SIGN_DETECTOR, expected_sign)
                self.assertEqual(
                    config.MULTIPROCESS_SIGN_INTRA_OP_THREADS,
                    1 if expected_sign else None,
                )

        config = types.SimpleNamespace()
        _apply_cli_overrides(config, parse_args([
            "--camera-execution", "process", "--sign-execution", "thread"
        ]))
        self.assertTrue(config.MULTIPROCESS_CAMERA)
        self.assertFalse(config.MULTIPROCESS_SIGN_DETECTOR)

        config = types.SimpleNamespace()
        _apply_cli_overrides(config, parse_args([
            "--camera-execution", "in-process", "--sign-execution", "process"
        ]))
        self.assertFalse(config.MULTIPROCESS_CAMERA)
        self.assertTrue(config.MULTIPROCESS_SIGN_DETECTOR)

    def test_sign_threads_require_selected_sign_process_backend(self):
        from main import _validate_opt_in_features

        config = types.SimpleNamespace()
        args = parse_args(["--sign-execution", "process", "--sign-intra-op-threads", "1"])
        _apply_cli_overrides(config, args)
        self.assertEqual(config.MULTIPROCESS_SIGN_INTRA_OP_THREADS, 1)
        _validate_opt_in_features(config, args)

        config = types.SimpleNamespace()
        args = parse_args(["--sign-intra-op-threads", "1"])
        with self.assertRaises(SystemExit):
            _apply_cli_overrides(config, args)

        bad_args = parse_args(["--multiprocess", "--sign-intra-op-threads", "0"])
        with self.assertRaises(SystemExit):
            _apply_cli_overrides(types.SimpleNamespace(), bad_args)

        with self.assertRaises(SystemExit):
            parse_args(["--multiprocess", "--sign-execution", "thread"])

    def test_multiprocess_is_strictly_opt_in_even_if_config_is_true(self):
        with patch.object(sys, "argv", ["main.py"]):
            args = parse_args()
        config = types.SimpleNamespace(
            MULTIPROCESS_CAMERA=True,
            MULTIPROCESS_SIGN_DETECTOR=True,
        )
        _apply_cli_overrides(config, args)
        self.assertFalse(config.MULTIPROCESS_CAMERA)
        self.assertFalse(config.MULTIPROCESS_SIGN_DETECTOR)

    def test_city_lane_safety_stop_is_an_explicit_cli_opt_in(self):
        default_args = parse_args(["--mode", "city"])
        self.assertIsNone(default_args.city_lane_safety_stop)

        config = types.SimpleNamespace(CITY_LANE_SAFETY_STOP_ENABLED=False)
        _apply_cli_overrides(
            config, parse_args(["--mode", "city", "--city-lane-safety-stop"])
        )
        self.assertTrue(config.CITY_LANE_SAFETY_STOP_ENABLED)

        _apply_cli_overrides(
            config, parse_args(["--mode", "city", "--no-city-lane-safety-stop"])
        )
        self.assertFalse(config.CITY_LANE_SAFETY_STOP_ENABLED)

    def test_without_arduino_flag_is_a_boolean_cli_override(self):
        config = types.SimpleNamespace(WITHOUT_ARDUINO=False)

        args = parse_args(["--mode", "city", "--without-arduino"])
        self.assertIs(args.without_arduino, True)
        _apply_cli_overrides(config, args)
        self.assertIs(config.WITHOUT_ARDUINO, True)

        # Omitting the switch leaves the selected mode's saved configuration
        # unchanged; it is not a three-state string/argument option.
        args = parse_args(["--mode", "city"])
        self.assertIsNone(args.without_arduino)
        config.WITHOUT_ARDUINO = False
        _apply_cli_overrides(config, args)
        self.assertIs(config.WITHOUT_ARDUINO, False)

    def test_stream_is_disabled_unless_flag_is_supplied(self):
        for mode in ("city", "race"):
            with self.subTest(mode=mode):
                # Simulate a mode/JSON configuration that previously enabled
                # the stream by default.
                config = types.SimpleNamespace(STREAM=True)
                with patch.object(sys, "argv", ["main.py", "--mode", mode]):
                    args = parse_args()
                self.assertFalse(args.stream)
                _apply_cli_overrides(config, args)
                self.assertFalse(config.STREAM)

                # Passing --stream is the explicit opt-in in both modes.
                config.STREAM = False
                with patch.object(
                    sys,
                    "argv",
                    ["main.py", "--mode", mode, "--stream"],
                ):
                    args = parse_args()
                self.assertTrue(args.stream)
                _apply_cli_overrides(config, args)
                self.assertTrue(config.STREAM)

    def test_only_explicit_values_override_json_values(self):
        config = types.SimpleNamespace(
            DEBUG=True,
            STREAM=True,
            SHOW_FPS=False,
            PERFORMANCE=False,
            WITHOUT_ARDUINO=False,
            READ_ARDUINO_OUTPUT=False,
            STREAM_ALLOW_CONTROL=False,
            CAMERA_MODE="picam",
            USBCAM_ADDR=0,
        )
        args = types.SimpleNamespace(
            debug=None,
            stream=None,
            fps=None,
            performance=True,
            without_arduino=None,
            read_arduino_output=None,
            stream_control=None,
            camera_mode="webcam",
            camera_index=2,
            ml_lane_model=None,
        )

        _apply_cli_overrides(config, args)

        self.assertTrue(config.DEBUG)
        self.assertTrue(config.STREAM)
        self.assertTrue(config.PERFORMANCE)
        self.assertEqual(config.CAMERA_MODE, "webcam")
        self.assertEqual(config.USBCAM_ADDR, 2)


if __name__ == "__main__":
    unittest.main()
