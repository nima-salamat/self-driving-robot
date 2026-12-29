import importlib
import os
import signal
import threading
import math

from utils import json_config
from utils.config_mode import set_city_mode, set_race_mode
from utils.health import HealthMonitor
from utils.logging_setup import configure_logging, shutdown_logging
from utils.parser import parse_args
from utils.preflight import run_preflight
from utils.arduino_firmware import (
    ArduinoFirmwareUploadError,
    upload_arduino_firmware,
)
from utils.runtime_metrics import RuntimeMetrics
from utils.processing_rate import DEFAULT_TARGET_FPS
from utils.runtime_execution import (
    apply_runtime_execution_cli_overrides,
    load_runtime_execution_config,
)
from modes.registry import get_mode_spec, is_simulation_mode
import base_config


def _configure_opencv_runtime(config):
    """Bound OpenCV internal threads to avoid nested worker oversubscription."""
    requested = getattr(config, "OPENCV_NUM_THREADS", 1)
    if (
        isinstance(requested, bool)
        or not isinstance(requested, int)
        or not 1 <= requested <= 32
    ):
        raise SystemExit("OPENCV_NUM_THREADS must be an integer between 1 and 32")
    try:
        import cv2
        cv2.setNumThreads(requested)
        actual = int(cv2.getNumThreads())
    except Exception as exc:
        raise SystemExit(
            f"Could not configure OpenCV thread budget ({type(exc).__name__}: {exc})"
        ) from None
    print(
        f"[Runtime] OpenCV internal threads: requested={requested} actual={actual}",
        flush=True,
    )


def _install_shutdown_handlers(shutdown_event):
    def request_shutdown(signum, _frame):
        shutdown_event.set()

    signal.signal(signal.SIGINT, request_shutdown)
    signal.signal(signal.SIGTERM, request_shutdown)


def _apply_platform_defaults(
    config, platform_name=None, *, physical_camera=True
):
    """Apply operating-system defaults before per-run CLI overrides."""
    platform_name = os.name if platform_name is None else platform_name
    if platform_name == "nt":
        # The Arduino serial transport is intentionally disabled on Windows.
        config.WITHOUT_ARDUINO = True
        if physical_camera:
            # Windows physical runs default to a USB webcam, even when the saved
            # Raspberry Pi profile contains CAMERA_MODE="picam". An explicit
            # --camera-mode CLI option is applied afterward and still takes priority.
            config.CAMERA_MODE = "webcam"


def _validate_ml_lane_runtime(config):
    """Fail before opening hardware when the explicitly selected ML runtime is missing."""
    if not bool(getattr(config, "USE_ML_LANE_DETECTOR", False)):
        return

    try:
        importlib.import_module("ncnn")
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"
        raise SystemExit(
            "ML lane detection is enabled, but the NCNN Python runtime could "
            f"not be loaded ({detail}). Install the project dependencies in "
            "the same Python environment used to run this command. From the "
            "repository root run: python3 -m pip install -r requirements.txt"
        ) from None


def _apply_cli_overrides(config, args):
    overrides = {
        "DEBUG": args.debug,
        "STREAM": args.stream,
        "SHOW_FPS": args.fps,
        "PERFORMANCE": args.performance,
        "WITHOUT_ARDUINO": args.without_arduino,
        "CITY_LANE_SAFETY_STOP_ENABLED": getattr(args, "city_lane_safety_stop", None),
        "CITY_CONTINUE_ON_LANE_LOSS": getattr(args, "city_continue_on_lane_loss", None),
        "CITY_RELAXED_PERCEPTION_TEST": bool(
            getattr(args, "city_relaxed_perception_test", False)
        ),
        "READ_ARDUINO_OUTPUT": args.read_arduino_output,
        "SEND_TRAFFIC_STOP_COMMAND": getattr(args, "send_traffic_stop_command", None),
        "STREAM_ALLOW_CONTROL": args.stream_control,
        "CAMERA_MODE": args.camera_mode,
        "USBCAM_ADDR": args.camera_index,
        "CITY_LANE_DETECTOR": getattr(args, "city_lane_detector", None),
        "MIDDLEWARE_ENABLED": getattr(args, "middleware_enabled", None),
        "MIDDLEWARE_PROFILE": getattr(args, "middleware_profile", None),
        "MIDDLEWARE_EXECUTOR": getattr(args, "middleware_executor", None),
        "MIDDLEWARE_TRACE": getattr(args, "middleware_trace", None),
        "MIDDLEWARE_TRACE_FILE": getattr(args, "middleware_trace_file", None),
        "MIDDLEWARE_MAX_FRAME_AGE_MS": getattr(args, "middleware_max_frame_age_ms", None),
        "MIDDLEWARE_REQUEST_TIMEOUT_MS": getattr(args, "middleware_request_timeout_ms", None),
        "MIDDLEWARE_TELEMETRY_ENABLED": getattr(args, "middleware_telemetry_enabled", None),
        "STREAM_HOST": getattr(args, "stream_host", None),
        # Unauthenticated network access is a strict CLI opt-in; a saved mode
        # profile must never silently expose the dashboard without login.
        "STREAM_INSECURE": bool(getattr(args, "stream_insecure", False)),
        # Request access logs are a strict CLI opt-in. An omitted flag must
        # suppress noisy HTTP polling logs even if stale JSON sets it true.
        "STREAM_REQUEST_LOGS": getattr(args, "stream_request_logs", False),
        "TARGET_PROCESSING_FPS": getattr(args, "target_fps", DEFAULT_TARGET_FPS),
        "SIMULATOR_HOST": getattr(args, "simulator_host", None),
        "SIMULATOR_PORT": getattr(args, "simulator_port", None),
        "SIMULATOR_TIMEOUT_S": getattr(args, "simulator_timeout", None),
        "SIMULATOR_VEHICLE_FILTER": getattr(args, "simulator_vehicle_filter", None),
        "SIMULATOR_LIDAR_ENABLED": getattr(args, "simulator_lidar", None),
        "SIMULATOR_LIDAR_RANGE_M": getattr(args, "simulator_lidar_range_m", None),
        "SIMULATOR_LIDAR_CHANNELS": getattr(args, "simulator_lidar_channels", None),
        "SIMULATOR_LIDAR_POINTS_PER_SECOND": getattr(args, "simulator_lidar_points_per_second", None),
        "SIMULATOR_CAMERA_FOV": getattr(args, "simulator_camera_fov", None),
        "SIMULATOR_TARGET_SPEED": getattr(args, "simulator_target_speed", None),
        "SIMULATOR_THROTTLE_LIMIT": getattr(args, "simulator_throttle_limit", None),
        "SIMULATOR_STOP_ON_LOST_LANE": getattr(args, "simulator_stop_on_lost_lane", None),
        "SIMULATOR_STOP_ON_CROSSWALK": getattr(args, "simulator_stop_on_crosswalk", None),
        "SIMULATOR_OBSTACLE_STOP_DISTANCE_CM": getattr(args, "simulator_obstacle_stop_distance_cm", None),
        "SIMULATOR_LIDAR_ROTATION_FREQUENCY": getattr(args, "simulator_lidar_rotation_frequency", None),
        "SIMULATOR_STEERING_INVERTED": getattr(args, "simulator_steering_inverted", None),
        "SIMULATOR_AVIS_SENSOR_ANGLE": getattr(args, "simulator_avis_sensor_angle", None),
    }

    for name, value in overrides.items():
        if value is not None:
            setattr(config, name, value)

    # The mode configuration historically enables local DEBUG rendering by
    # default. A dashboard-only run must not inherit that synchronous path:
    # --stream uses the asynchronous preview renderer unless --debug is
    # explicitly requested by the operator.
    if bool(getattr(args, "stream", False)) and getattr(args, "debug", None) is None:
        config.DEBUG = False

    try:
        apply_runtime_execution_cli_overrides(config, args)
    except (TypeError, ValueError) as exc:
        raise SystemExit(f"Invalid runtime execution configuration: {exc}") from None

    # Async coordination is independent. --process-pool also selects
    # process-backed camera capture and sign inference, then enables the
    # auxiliary detector pool for any configured independent detectors.
    # Stale mode JSON cannot silently enable either feature.
    config.ASYNC_PERCEPTION_ENABLED = bool(
        getattr(args, "async_perception", False)
    )
    config.AUXILIARY_DETECTOR_PROCESS_POOL_ENABLED = bool(
        getattr(args, "process_pool", False)
    )
    config.AUXILIARY_DETECTOR_PROCESS_POOL_MAX_WORKERS = (
        getattr(args, "process_pool_max_workers", None)
        if config.AUXILIARY_DETECTOR_PROCESS_POOL_ENABLED else None
    )

    if getattr(args, "mode", None) == "race":
        config.RACE_START_ON_STOP_SIGN = bool(
            getattr(args, "race_start_on_stop_sign", False)
        )
        # Timed finishing is a strict paired CLI opt-in; JSON cannot enable it.
        config.RACE_FINISH_AFTER_SECONDS = None
        config.RACE_FINISH_SPEED = None
        for name, value in (
            ("RACE_STOP_ABSENCE_SECONDS", getattr(args, "race_stop_absence_seconds", None)),
            ("RACE_STOP_CONFIDENCE_THRESHOLD", getattr(args, "race_stop_confidence_threshold", None)),
        ):
            if value is not None:
                setattr(config, name, value)
        finish_after = getattr(args, "race_finish_after_seconds", None)
        finish_speed = getattr(args, "race_finish_speed", None)
        if finish_after is not None or finish_speed is not None:
            config.RACE_FINISH_AFTER_SECONDS = finish_after
            config.RACE_FINISH_SPEED = finish_speed

    config.TRAFFIC_LIGHTS_ENABLED = bool(getattr(args, "traffic_lights", False))
    config.TRAFFIC_LIGHT_WAIT_BEFORE_CHECK = bool(getattr(args, "traffic_light_wait_before_check", False))

    # Encoder-map UI remains a strict CLI opt-in. Confidence and adaptive
    # obstacle policies are persisted mode settings; explicit CLI flags still
    # take precedence when supplied.
    config.ENCODER_MAP_ENABLED = bool(getattr(args, "encoder_map", False))
    for name, argument in (
        ("CONFIDENCE_AWARE_ENABLED", "confidence_aware"),
        ("ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED", "adaptive_obstacle_avoidance"),
    ):
        override = getattr(args, argument, None)
        if override is not None:
            setattr(config, name, bool(override))
    # Optional physical calibration values follow the normal precedence:
    # mode defaults -> mode JSON -> explicit CLI override. An omitted CLI
    # argument must not erase a calibration already set for this mode.
    for name, value in (
        ("ENCODER_PULSE_DISTANCE_CM", getattr(args, "encoder_pulse_distance_cm", None)),
        ("ENCODER_WHEELBASE_CM", getattr(args, "encoder_wheelbase_cm", None)),
        ("ENCODER_ROAD_ANGLE_MIN_DEG", getattr(args, "encoder_road_wheel_angle_at_servo_min_deg", None)),
        ("ENCODER_ROAD_ANGLE_MAX_DEG", getattr(args, "encoder_road_wheel_angle_at_servo_max_deg", None)),
    ):
        if value is not None:
            setattr(config, name, value)

    for name, value in (
        ("CONFIDENCE_SLOW_THRESHOLD", getattr(args, "confidence_slow_threshold", None)),
        ("CONFIDENCE_STOP_THRESHOLD", getattr(args, "confidence_stop_threshold", None)),
        ("OBSTACLE_TRIGGER_DISTANCE_CM", getattr(args, "obstacle_trigger_distance_cm", None)),
        ("OBSTACLE_STOP_DISTANCE_CM", getattr(args, "obstacle_stop_distance_cm", None)),
        ("OBSTACLE_LANE_WIDTH_CM", getattr(args, "obstacle_lane_width_cm", None)),
        ("OBSTACLE_ROBOT_WIDTH_CM", getattr(args, "obstacle_robot_width_cm", None)),
        ("OBSTACLE_CLEARANCE_CM", getattr(args, "obstacle_clearance_cm", None)),
    ):
        if value is not None:
            setattr(config, name, value)

    if getattr(args, "ml_lane_model", None) is not None:
        config.USE_ML_LANE_DETECTOR = True
        config.ML_LANE_MODEL = args.ml_lane_model


def _validate_opt_in_features(config, args):
    process_pool = bool(getattr(args, "process_pool", False))
    async_perception = bool(getattr(args, "async_perception", False))
    process_pool_workers = getattr(args, "process_pool_max_workers", None)
    if async_perception and getattr(args, "mode", None) not in {"city", "race"}:
        raise SystemExit(
            "--async-perception is currently supported only in physical City/Race modes"
        )
    if async_perception and not bool(getattr(config, "MIDDLEWARE_ENABLED", True)):
        raise SystemExit(
            "--async-perception requires Middleware; remove --no-middleware"
        )
    if process_pool and getattr(args, "mode", None) not in {"city", "race"}:
        raise SystemExit(
            "--process-pool is currently supported only in physical City/Race modes"
        )
    if process_pool and not bool(getattr(config, "MIDDLEWARE_ENABLED", True)):
        raise SystemExit(
            "--process-pool requires Middleware; remove --no-middleware"
        )
    if process_pool_workers is not None:
        if not process_pool:
            raise SystemExit("--process-pool-max-workers requires --process-pool")
        if (
            isinstance(process_pool_workers, bool)
            or not isinstance(process_pool_workers, int)
            or not 1 <= process_pool_workers <= 64
        ):
            raise SystemExit("--process-pool-max-workers must be between 1 and 64")

    sign_threads = getattr(args, "sign_intra_op_threads", None)
    if sign_threads is not None:
        if not bool(getattr(config, "MULTIPROCESS_SIGN_DETECTOR", False)):
            raise SystemExit(
                "--sign-intra-op-threads requires the sign process backend "
                "(--sign-execution process or --multiprocess)"
            )
        if sign_threads < 1:
            raise SystemExit("--sign-intra-op-threads must be a positive integer")

    def positive(value, name):
        if value is None or not math.isfinite(float(value)) or float(value) <= 0:
            raise SystemExit(f"{name} must be supplied as a positive finite value")

    # Calibration has already been merged using active mode defaults, its JSON,
    # then explicit CLI overrides.
    encoder_pulse_distance = getattr(config, "ENCODER_PULSE_DISTANCE_CM", None)
    encoder_wheelbase = getattr(config, "ENCODER_WHEELBASE_CM", None)
    encoder_road_min = getattr(config, "ENCODER_ROAD_ANGLE_MIN_DEG", None)
    encoder_road_max = getattr(config, "ENCODER_ROAD_ANGLE_MAX_DEG", None)

    if (args.race_start_on_stop_sign or args.race_finish_after_seconds is not None or
            args.race_finish_speed is not None) and args.mode != "race":
        raise SystemExit("Race start/finish options are supported only in race mode")
    if args.race_finish_after_seconds is not None and args.race_finish_speed is None:
        raise SystemExit("--race-finish-after-seconds requires --race-finish-speed")
    if args.race_finish_speed is not None and args.race_finish_after_seconds is None:
        raise SystemExit("--race-finish-speed requires --race-finish-after-seconds")
    if args.race_finish_speed is not None and not -255 <= args.race_finish_speed <= 255:
        raise SystemExit("--race-finish-speed must be between -255 and 255")
    if args.mode == "race" and args.race_start_on_stop_sign:
        absence = float(getattr(config, "RACE_STOP_ABSENCE_SECONDS", 1.0))
        if not math.isfinite(absence) or absence < 0:
            raise SystemExit("Race STOP absence duration must be finite and non-negative")
    if args.mode == "race" and (
        args.race_start_on_stop_sign or args.race_finish_after_seconds is not None
    ):
        threshold = float(getattr(config, "RACE_STOP_CONFIDENCE_THRESHOLD", 0.2))
        if not math.isfinite(threshold) or not 0 <= threshold <= 1:
            raise SystemExit("Race STOP confidence threshold must be between 0 and 1")
        if not (
            bool(getattr(config, "WITH_SIGN", False))
            or bool(getattr(config, "WITH_APRILTAG", False))
        ):
            raise SystemExit(
                "Race STOP start/finish requires an enabled STOP marker detector "
                "(WITH_SIGN or WITH_APRILTAG) in the active mode configuration"
            )
    if (
        args.mode == "race"
        and (args.race_start_on_stop_sign or args.race_finish_after_seconds is not None)
        and bool(getattr(config, "WITH_SIGN", False))
        and not bool(getattr(config, "WITH_APRILTAG", False))
        and getattr(config, "SIGN_DETECTOR_METHOD", "yolo") == "svm"
    ):
        raise SystemExit(
            "Race STOP start/finish requires the YOLO detector, which exposes "
            "model confidence; the SVM detector does not expose confidence"
        )

    if args.encoder_map:
        if not args.stream:
            raise SystemExit("--encoder-map requires --stream")
        if not is_simulation_mode(args.mode) and (args.without_arduino or getattr(config, "WITHOUT_ARDUINO", False)):
            raise SystemExit("--encoder-map requires an active Arduino serial connection outside simulator modes")
        positive(encoder_pulse_distance, "--encoder-pulse-distance-cm or active mode ENCODER_PULSE_DISTANCE_CM")
        wheelbase = encoder_wheelbase
        road_min = encoder_road_min
        road_max = encoder_road_max
        supplied = (wheelbase is not None, road_min is not None, road_max is not None)
        if any(supplied) and not all(supplied):
            raise SystemExit("2D odometry requires all of --encoder-wheelbase-cm and both --encoder-road-wheel-angle-at-servo-{min,max}-deg; omit all three for pulse/distance-only view")
        if all(supplied):
            positive(wheelbase, "--encoder-wheelbase-cm")
            if not (math.isfinite(road_min) and math.isfinite(road_max) and
                    -45 <= road_min < 0 < road_max <= 45):
                raise SystemExit("road-wheel calibration must be finite, signed, and satisfy -45 <= min < 0 < max <= 45 degrees")
        low = float(getattr(config, "MIN_SERVO_ANGLE", 55))
        high = float(getattr(config, "MAX_SERVO_ANGLE", 125))
        center = float(getattr(config, "SERVO_CENTER", 95))
        if not low < center < high:
            raise SystemExit("active servo limits must contain the calibrated SERVO_CENTER")
        if all(supplied):
            center_wheel_angle = road_min + (center - low) / (high - low) * (road_max - road_min)
            if abs(center_wheel_angle) > 5.0:
                raise SystemExit("steering calibration must map the active calibrated servo center to within 5 degrees of zero road-wheel angle")
    if bool(getattr(config, "CONFIDENCE_AWARE_ENABLED", False)):
        slow = float(getattr(config, "CONFIDENCE_SLOW_THRESHOLD", 0.65))
        stop = float(getattr(config, "CONFIDENCE_STOP_THRESHOLD", 0.30))
        if not (math.isfinite(slow) and math.isfinite(stop) and 0 <= stop < slow <= 1):
            raise SystemExit("confidence thresholds must satisfy 0 <= stop < slow <= 1")

    if bool(getattr(config, "ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED", False)):
        if args.mode != "race":
            raise SystemExit("adaptive obstacle avoidance is currently supported only in Race mode")
        if bool(getattr(config, "WITHOUT_ARDUINO", False)):
            raise SystemExit("adaptive obstacle avoidance requires an active physical Arduino connection")
        positive(encoder_pulse_distance, "ENCODER_PULSE_DISTANCE_CM in the active mode profile")
        if not bool(getattr(config, "STREAM", False)):
            raise SystemExit("adaptive obstacle avoidance requires --stream for live diagnostics")
        if getattr(config, "USE_ML_LANE_DETECTOR", False):
            raise SystemExit("adaptive obstacle avoidance requires the default Race lane detector; ML geometry is not calibrated for corridor assessment")
        trigger = getattr(config, "OBSTACLE_TRIGGER_DISTANCE_CM", None)
        emergency = getattr(config, "OBSTACLE_STOP_DISTANCE_CM", None)
        lane_width = getattr(config, "OBSTACLE_LANE_WIDTH_CM", None)
        robot_width = getattr(config, "OBSTACLE_ROBOT_WIDTH_CM", None)
        clearance = getattr(config, "OBSTACLE_CLEARANCE_CM", None)
        positive(trigger, "OBSTACLE_TRIGGER_DISTANCE_CM")
        positive(emergency, "OBSTACLE_STOP_DISTANCE_CM")
        positive(lane_width, "measured OBSTACLE_LANE_WIDTH_CM")
        positive(robot_width, "measured OBSTACLE_ROBOT_WIDTH_CM")
        positive(clearance, "measured OBSTACLE_CLEARANCE_CM")
        if emergency >= trigger:
            raise SystemExit("obstacle distances must satisfy 0 < emergency stop < trigger distance")
        if lane_width <= robot_width + 2 * clearance:
            raise SystemExit("measured lane width must exceed robot width plus required clearance on both sides")
        if encoder_wheelbase is None or encoder_road_min is None or encoder_road_max is None:
            raise SystemExit("adaptive obstacle avoidance requires calibrated steering geometry in the active mode config or via --encoder-wheelbase-cm and both road-wheel-angle-at-servo-limit options")
        positive(encoder_wheelbase, "ENCODER_WHEELBASE_CM")
        if not (
            math.isfinite(float(encoder_road_min))
            and math.isfinite(float(encoder_road_max))
            and -45.0 <= float(encoder_road_min) < 0.0 < float(encoder_road_max) <= 45.0
        ):
            raise SystemExit("road-wheel calibration must be finite, measured, and satisfy -45 <= min < 0 < max <= 45 degrees")
        low = float(getattr(config, "MIN_SERVO_ANGLE", 55))
        high = float(getattr(config, "MAX_SERVO_ANGLE", 125))
        center = float(getattr(config, "SERVO_CENTER", 95))
        if high <= low:
            raise SystemExit("active servo limits must define a positive range")
        angle_at_center = float(encoder_road_min) + (center - low) / (high - low) * (float(encoder_road_max) - float(encoder_road_min))
        if abs(angle_at_center) > 5.0:
            raise SystemExit("steering calibration must map SERVO_CENTER to approximately zero road-wheel angle")


def _validate_selected_config(config):
    low = float(getattr(config, "MIN_SERVO_ANGLE", 55))
    high = float(getattr(config, "MAX_SERVO_ANGLE", 125))
    center = float(getattr(config, "SERVO_CENTER", 95))
    if not low < center < high:
        raise SystemExit("active servo limits must satisfy MIN_SERVO_ANGLE < SERVO_CENTER < MAX_SERVO_ANGLE")
    if getattr(config, "ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED", False):
        if getattr(config, "USE_ML_LANE_DETECTOR", False):
            raise SystemExit("adaptive obstacle avoidance requires the default Race classical lane processor")


if __name__ == "__main__":
    args = parse_args()
    spec = get_mode_spec(args.mode)

    if spec.config_profile == "city":
        from modes.city import config_city as config
        set_city_mode()
    else:
        from modes.race import config_race as config
        set_race_mode()

    if spec.runtime_kind == "simulation":
        from modes.simulation import start
    elif args.mode == "city":
        from modes.city import start
    else:
        from modes.race import start

    base_config.MODE = args.mode
    base_config.CONFIG_MODULE = config
    json_config.load()
    config.MODE = args.mode
    try:
        # Worker topology is intentionally stored outside city.json/race.json.
        # These profiles describe experimental execution backends, not vision
        # tuning, and are versioned independently from mode configuration.
        config.RUNTIME_EXECUTION_CONFIG = load_runtime_execution_config()
    except (OSError, ValueError) as exc:
        raise SystemExit(f"Invalid runtime execution profile: {exc}") from None
    if spec.runtime_kind == "simulation":
        from modes.simulation.settings import load_simulator_settings
        load_simulator_settings(config, args.mode, spec.simulator_backend)
        config.SIMULATION_VISION_PROFILE = spec.vision_profile
        config.WITHOUT_ARDUINO = True
        config.READ_ARDUINO_OUTPUT = False
    _apply_platform_defaults(
        config, physical_camera=spec.runtime_kind != "simulation"
    )

    _apply_cli_overrides(config, args)
    if spec.runtime_kind == "simulation":
        # These modes use a dedicated adapter/controller and intentionally do
        # not inherit physical-only orchestration flags from city.json/race.json.
        config.WITHOUT_ARDUINO = True
        config.READ_ARDUINO_OUTPUT = False
        for name in (
            "WITH_SIGN", "WITH_APRILTAG", "USE_SIGN", "DETECT_OBJECT",
            "RECORD_VIDEO", "TRAFFIC_LIGHTS_ENABLED",
            "ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED", "CONFIDENCE_AWARE_ENABLED",
        ):
            if hasattr(config, name):
                setattr(config, name, False)
    middleware_cli_names = (
        "middleware_enabled", "middleware_profile", "middleware_executor",
        "middleware_trace", "middleware_trace_file",
        "middleware_max_frame_age_ms", "middleware_request_timeout_ms",
        "middleware_telemetry_enabled",
    )
    middleware_cli_used = any(getattr(args, name, None) is not None for name in middleware_cli_names)
    if spec.runtime_kind == "simulation" and middleware_cli_used:
        raise SystemExit("--middleware-* options apply only to physical city/race modes")
    if spec.runtime_kind != "simulation":
        from middleware.runtime_options import MiddlewareRuntimeOptions
        try:
            MiddlewareRuntimeOptions.from_config(config)
        except (TypeError, ValueError) as exc:
            raise SystemExit(f"Invalid middleware configuration: {exc}") from None

    _validate_opt_in_features(config, args)
    _validate_selected_config(config)

    if args.upload_arduino:
        if spec.runtime_kind == "simulation":
            raise SystemExit("--upload-arduino is supported only in physical City/Race modes")
        if bool(getattr(config, "WITHOUT_ARDUINO", False)):
            raise SystemExit("--upload-arduino cannot be used when Arduino is disabled")

    if args.traffic_lights and args.mode != "city":
        raise SystemExit("--traffic-lights is supported only in city mode")
    if args.traffic_light_wait_before_check and args.mode != "city":
        raise SystemExit("--traffic-light-wait-before-check is supported only in city mode")
    if args.traffic_light_wait_before_check and not args.traffic_lights:
        raise SystemExit("--traffic-light-wait-before-check requires --traffic-lights")

    if args.ml_lane_model is not None and args.mode not in {"race", "avis-race"}:
        raise SystemExit("--ml-lane-model is supported only with Race vision (race or avis-race mode)")

    if args.city_lane_detector is not None and args.mode not in {"city", "carla", "avis"}:
        raise SystemExit("--city-lane-detector is supported only with City vision (city, carla or avis mode)")

    if args.city_continue_on_lane_loss is not None and args.mode != "city":
        raise SystemExit("--city-continue-on-lane-loss and --strict-lane-loss-stop are supported only in city mode")
    if args.city_lane_safety_stop is not None and args.mode != "city":
        raise SystemExit("--city-lane-safety-stop and --no-city-lane-safety-stop are supported only in city mode")
    if args.city_relaxed_perception_test and args.mode != "city":
        raise SystemExit("--city-relaxed-perception-test is supported only in physical City mode")

    if spec.runtime_kind != "simulation" and any(
        getattr(args, name, None) is not None
        for name in (
            "simulator_host", "simulator_port", "simulator_timeout",
            "simulator_vehicle_filter", "simulator_lidar", "simulator_lidar_range_m",
            "simulator_lidar_channels", "simulator_lidar_points_per_second",
            "simulator_lidar_rotation_frequency", "simulator_camera_fov", "simulator_target_speed",
            "simulator_throttle_limit", "simulator_stop_on_lost_lane", "simulator_stop_on_crosswalk",
            "simulator_obstacle_stop_distance_cm",
            "simulator_steering_inverted", "simulator_avis_sensor_angle",
        )
    ):
        raise SystemExit("--simulator-* options require a simulator mode")

    if spec.runtime_kind == "simulation":
        if args.camera_mode is not None or args.camera_index is not None:
            raise SystemExit("Physical camera options are unavailable in simulator modes; configure the simulator camera instead")
        if (
            bool(getattr(config, "MULTIPROCESS_CAMERA", False))
            or bool(getattr(config, "MULTIPROCESS_SIGN_DETECTOR", False))
        ):
            raise SystemExit(
                "process camera/sign backends are not available for simulator adapters yet"
            )
        carla_only_options = (
            "simulator_vehicle_filter", "simulator_lidar", "simulator_lidar_range_m",
            "simulator_lidar_channels", "simulator_lidar_points_per_second",
            "simulator_lidar_rotation_frequency", "simulator_camera_fov",
        )
        if spec.simulator_backend != "carla" and any(
            getattr(args, name, None) is not None for name in carla_only_options
        ):
            raise SystemExit("CARLA sensor/vehicle options require --mode carla")
        if spec.simulator_backend != "avis" and args.simulator_avis_sensor_angle is not None:
            raise SystemExit("--simulator-avis-sensor-angle requires --mode avis or --mode avis-race")
        if spec.vision_profile != "city" and args.simulator_stop_on_crosswalk is not None:
            raise SystemExit("--simulator-stop-on-crosswalk is supported only with City vision")
        if (args.simulator_stop_on_crosswalk is not None and
                getattr(config, "CITY_LANE_DETECTOR", "default") == "blsf-beta"):
            raise SystemExit("--simulator-stop-on-crosswalk requires the default City vision processor")
        if args.simulator_target_speed is not None:
            maximum_speed = 100 if spec.simulator_backend == "avis" else 200
            if args.simulator_target_speed > maximum_speed:
                raise SystemExit(f"--simulator-target-speed must be at most {maximum_speed} for {spec.simulator_backend.upper()}")
        if args.simulator_obstacle_stop_distance_cm is not None and args.simulator_obstacle_stop_distance_cm > 500:
            raise SystemExit("--simulator-obstacle-stop-distance-cm must be between 0 and 500")
        if args.simulator_lidar_range_m is not None and args.simulator_lidar_range_m > 500:
            raise SystemExit("--simulator-lidar-range-m must be at most 500")
        if args.simulator_lidar_channels is not None and args.simulator_lidar_channels > 256:
            raise SystemExit("--simulator-lidar-channels must be at most 256")
        if args.simulator_lidar_points_per_second is not None and args.simulator_lidar_points_per_second > 2000000:
            raise SystemExit("--simulator-lidar-points-per-second must be at most 2000000")
        if args.simulator_lidar_rotation_frequency is not None and args.simulator_lidar_rotation_frequency > 50:
            raise SystemExit("--simulator-lidar-rotation-frequency must be at most 50")
        if args.simulator_camera_fov is not None and not 10 <= args.simulator_camera_fov <= 150:
            raise SystemExit("--simulator-camera-fov must be between 10 and 150 degrees")
        if args.simulator_timeout is not None and args.simulator_timeout > 60:
            raise SystemExit("--simulator-timeout must be at most 60 seconds")
        if (spec.simulator_backend == "avis" and args.simulator_timeout is not None
                and args.simulator_timeout > 1.0):
            raise SystemExit("--simulator-timeout must be at most 1 second for AVIS Engine")

    if args.camera_index is not None and args.camera_index < 0:
        raise SystemExit("--camera-index must be a non-negative integer")

    config.MODE = args.mode
    base_config.MODE = args.mode

    configure_logging(
        level=args.log_level,
        log_dir=getattr(config, "OUTPUT_DIR", "output"),
    )
    _configure_opencv_runtime(config)
    if os.name == "nt":
        print("[Runtime] Windows detected; Arduino is disabled by default.", flush=True)
    if bool(getattr(config, "WITHOUT_ARDUINO", False)):
        print(
            "[Runtime] Arduino hardware is disabled for this run "
            "(--without-arduino); actuator writes use the local virtual controller.",
            flush=True,
        )

    if args.preflight:
        report = run_preflight(config)
        print(report.format())
        raise SystemExit(0 if report.ok else 1)

    if args.upload_arduino:
        try:
            # This must happen before start() constructs RobotController and
            # opens the serial transport; avrdude needs exclusive port access.
            upload_arduino_firmware(config)
        except ArduinoFirmwareUploadError as exc:
            raise SystemExit(f"[Arduino] Firmware upload aborted: {exc}") from None

    config.runtime_metrics = RuntimeMetrics()
    config.health_monitor = HealthMonitor()

    _validate_ml_lane_runtime(config)

    shutdown_event = threading.Event()
    config.SHUTDOWN_EVENT = shutdown_event
    base_config.SHUTDOWN_EVENT = shutdown_event
    _install_shutdown_handlers(shutdown_event)

    try:
        start()
    finally:
        # Stop the QueueListener while Python can still create/join its queue
        # threads. The atexit registration remains as an idempotent fallback
        # for early exits such as --preflight and startup validation failures.
        shutdown_logging()
