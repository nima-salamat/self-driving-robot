import argparse
import math

from utils.processing_rate import DEFAULT_TARGET_FPS
from modes.registry import get_mode_names


def _positive_finite_fps(value):
    try:
        fps = float(value)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError("must be a positive finite number")
    if not math.isfinite(fps) or fps <= 0:
        raise argparse.ArgumentTypeError("must be a positive finite number")
    return fps


def _finite_nonnegative(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError("must be a finite non-negative number")
    if not math.isfinite(number) or number < 0:
        raise argparse.ArgumentTypeError("must be a finite non-negative number")
    return number


def _confidence(value):
    number = _finite_nonnegative(value)
    if number > 1:
        raise argparse.ArgumentTypeError("must be between 0 and 1")
    return number


def _port(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError("must be an integer from 1 to 65535")
    if not 1 <= number <= 65535:
        raise argparse.ArgumentTypeError("must be an integer from 1 to 65535")
    return number


def _positive_int(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError("must be a positive integer")
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def _sensor_angle(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError("must be an integer between 0 and 90")
    if not 0 <= number <= 90:
        raise argparse.ArgumentTypeError("must be an integer between -90 and 90")
    return number


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Self-driving robot runtime.",
    )

    parser.add_argument(
        "--mode",
        choices=get_mode_names(),
        default="city",
        help="Run mode: city/race for hardware; carla/avis/avis-race for simulators (default: city).",
    )

    middleware_group = parser.add_mutually_exclusive_group()
    middleware_group.add_argument(
        "--middleware",
        dest="middleware_enabled",
        action="store_true",
        default=None,
        help="Enable the process-local middleware for physical City/Race modes.",
    )
    middleware_group.add_argument(
        "--no-middleware",
        dest="middleware_enabled",
        action="store_false",
        default=None,
        help="Use the legacy direct perception path in physical City/Race modes.",
    )
    parser.add_argument(
        "--middleware-profile",
        choices=("balanced", "low-latency", "diagnostic"),
        default=None,
        help="Middleware profile: balanced (default), experimental event-wakeup, or detailed diagnostics.",
    )
    parser.add_argument(
        "--middleware-executor",
        choices=("cooperative", "event-wakeup"),
        default=None,
        help="Dispatch wakeup strategy; event-wakeup keeps the cooperative single-threaded executor.",
    )
    parser.add_argument(
        "--middleware-trace",
        choices=("off", "summary", "detailed"),
        default=None,
        help="Bounded metadata-only pipeline tracing (default depends on profile).",
    )
    parser.add_argument(
        "--middleware-trace-file",
        default=None,
        metavar="PATH",
        help="Write the retained trace window as JSONL on shutdown; requires tracing.",
    )
    parser.add_argument(
        "--middleware-max-frame-age-ms",
        type=_positive_finite_fps,
        default=None,
        metavar="MS",
        help="Reject lane frames/results older than this age (default: 250 ms).",
    )
    parser.add_argument(
        "--middleware-request-timeout-ms",
        type=_positive_finite_fps,
        default=None,
        metavar="MS",
        help="Maximum wait for a lane result (default: 2000 ms).",
    )
    middleware_telemetry_group = parser.add_mutually_exclusive_group()
    middleware_telemetry_group.add_argument(
        "--middleware-telemetry",
        dest="middleware_telemetry_enabled",
        action="store_true",
        default=None,
        help="Publish read-only buffered Arduino telemetry in the middleware graph.",
    )
    middleware_telemetry_group.add_argument(
        "--no-middleware-telemetry",
        dest="middleware_telemetry_enabled",
        action="store_false",
        default=None,
        help="Disable the optional read-only Arduino telemetry node.",
    )

    parser.add_argument(
        "--target-fps",
        type=_positive_finite_fps,
        default=None,
        metavar="N",
        help=(
            "Maximum desired rate of complete vision-processing cycles per "
            f"second, including frame acquisition, perception, and applicable "
            f"inference (default: {DEFAULT_TARGET_FPS:g} when no value is saved "
            "in the active mode JSON); does not set camera FPS."
        ),
    )

    parser.add_argument("--race-start-on-stop-sign", action="store_true", default=False,
                        help="Race mode waits for STOP, then 1 second of fresh STOP absence.")
    parser.add_argument("--race-stop-absence-seconds", type=_finite_nonnegative, default=None,
                        metavar="SECONDS", help="Continuous fresh STOP absence required to start (default: 1.0).")
    parser.add_argument("--race-stop-confidence-threshold", type=_confidence, default=None,
                        metavar="0..1", help="Minimum YOLO sign confidence for Race start/finish STOP (default: 0.2).")
    parser.add_argument("--race-finish-after-seconds", type=_finite_nonnegative, default=None,
                        metavar="SECONDS", help="Enter Race finishing phase and enable STOP monitoring this many seconds after race start.")
    parser.add_argument("--race-finish-speed", type=int, default=None, metavar="SPEED",
                        help="Target speed in the Race finishing phase (valid controller range: -255..255).")

    parser.add_argument("--traffic-lights", action="store_true", default=False,
                        help="Enable safety-gated traffic-light crossing in City mode only.")
    parser.add_argument("--traffic-light-wait-before-check", action="store_true", default=False,
                        help="With --traffic-lights, wait CROSSWALK_SLEEP before first observation.")

    parser.add_argument(
        "--debug",
        action="store_true",
        default=None,
        help="Enable diagnostic visualizations; independent of --log-level.",
    )

    parser.add_argument(
        "--log-level",
        type=str.upper,
        choices=("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"),
        default="INFO",
        metavar="LEVEL",
        help="Minimum severity for console and output/robot.log (default: INFO).",
    )

    parser.add_argument(
        "--stream",
        action="store_true",
        default=False,
        help="Enable the web stream; disabled unless this flag is supplied.",
    )

    parser.add_argument(
        "--stream-request-logs",
        action="store_true",
        default=False,
        help="Show HTTP request/access logs from the stream server (off by default).",
    )

    parser.add_argument("--encoder-map", action="store_true", default=False,
                        help="Enable opt-in encoder odometry and the /encoder-map page (requires --stream).")
    parser.add_argument("--encoder-pulse-distance-cm", type=float, default=None, metavar="FLOAT",
                        help="Measured travel in cm per FALLING encoder pulse; overrides active mode config.")
    parser.add_argument("--encoder-wheelbase-cm", type=float, default=None, metavar="FLOAT",
                        help="Measured wheelbase in cm; overrides active mode config for calibrated odometry.")
    parser.add_argument("--encoder-road-wheel-angle-at-servo-min-deg", type=float, default=None, metavar="FLOAT",
                        help="Measured signed road-wheel angle at configured minimum servo command; overrides active mode config.")
    parser.add_argument("--encoder-road-wheel-angle-at-servo-max-deg", type=float, default=None, metavar="FLOAT",
                        help="Measured signed road-wheel angle at configured maximum servo command; overrides active mode config.")

    parser.add_argument("--confidence-aware", action="store_true", default=None,
                        help="Enable heuristic confidence-aware speed limiting.")
    parser.add_argument("--confidence-slow-threshold", type=float, default=None, metavar="FLOAT",
                        help="Confidence score below which speed is limited (default: 0.65).")
    parser.add_argument("--confidence-stop-threshold", type=float, default=None, metavar="FLOAT",
                        help="Confidence score at/below which speed is stopped (default: 0.30).")

    parser.add_argument("--adaptive-obstacle-avoidance", action="store_true", default=None,
                        help="Explicitly request host-adaptive obstacle handling (Race only).")
    parser.add_argument("--obstacle-trigger-distance-cm", type=float, default=None, metavar="FLOAT",
                        help="Begin obstacle assessment at this front range (default: 35 cm).")
    parser.add_argument("--obstacle-stop-distance-cm", type=float, default=None, metavar="FLOAT",
                        help="Firmware emergency stop threshold (default: 4 cm; not a proven safe stopping distance).")
    parser.add_argument("--obstacle-lane-width-cm", type=float, default=None, metavar="FLOAT",
                        help="Measured traversable lane width in cm.")
    parser.add_argument("--obstacle-robot-width-cm", type=float, default=None, metavar="FLOAT",
                        help="Measured robot width in cm.")
    parser.add_argument("--obstacle-clearance-cm", type=float, default=None, metavar="FLOAT",
                        help="Required measured side clearance in cm.")

    parser.add_argument(
        "--stream-host",
        default=None,
        help=("Address to bind the dashboard to (default: 127.0.0.1, local-only). "
              "Non-loopback addresses require login credentials or --stream-insecure."),
    )
    parser.add_argument(
        "--stream-insecure",
        action="store_true",
        default=False,
        help=(
            "Explicitly allow unauthenticated Stream access on a non-loopback bind. "
            "Use only on a trusted, isolated LAN; HTTP is not encrypted."
        ),
    )

    stream_control_group = parser.add_mutually_exclusive_group()
    stream_control_group.add_argument(
        "--stream-control",
        dest="stream_control",
        action="store_true",
        default=None,
        help="Enable dashboard controls and start the stream (enabled by default).",
    )
    stream_control_group.add_argument(
        "--stream-read-only",
        dest="stream_control",
        action="store_false",
        default=None,
        help="Start the stream in read-only mode; implies --stream and disables dashboard mutation endpoints.",
    )

    parser.add_argument(
        "--without-arduino",
        action="store_true",
        default=None,
        help="Run without opening the Arduino serial connection; overrides the mode configuration.",
    )

    city_lane_safety_group = parser.add_mutually_exclusive_group()
    city_lane_safety_group.add_argument(
        "--city-lane-safety-stop",
        dest="city_lane_safety_stop",
        action="store_true",
        default=None,
        help=(
            "City only: opt in to strict lane-loss SAFE_STOP, reduced-speed "
            "single-boundary operation and confirmed automatic lane reacquisition."
        ),
    )
    city_lane_safety_group.add_argument(
        "--no-city-lane-safety-stop",
        dest="city_lane_safety_stop",
        action="store_false",
        default=None,
        help="City only: keep lane-loss STOP/automatic resume disabled (default).",
    )

    lane_loss_group = parser.add_mutually_exclusive_group()
    lane_loss_group.add_argument(
        "--city-continue-on-lane-loss",
        dest="city_continue_on_lane_loss",
        action="store_true",
        default=None,
        help=(
            "City only: allow up to 1 second of temporary lane loss after a valid "
            "lane has been acquired, using the last acknowledged steering angle "
            "and reduced speed; also requires --city-lane-safety-stop."
        ),
    )
    lane_loss_group.add_argument(
        "--strict-lane-loss-stop",
        dest="city_continue_on_lane_loss",
        action="store_false",
        default=None,
        help="City only: disable bounded continuation while --city-lane-safety-stop remains enabled.",
    )
    parser.add_argument(
        "--city-relaxed-perception-test",
        dest="city_relaxed_perception_test",
        action="store_true",
        default=False,
        help=(
            "City bench-test profile: continue with the last acknowledged "
            "steering angle at a low capped speed when lane geometry is missing "
            "or a recoverable lane request times out. Fresh camera frames and "
            "Arduino/firmware emergency interlocks remain mandatory."
        ),
    )

    parser.add_argument(
        "--upload-arduino",
        action="store_true",
        default=False,
        help=(
            "Before starting physical City/Race, compile and upload the repository "
            "Mega2560 firmware, then verify the uploaded binary."
        ),
    )

    parser.add_argument(
        "--fps",
        action="store_true",
        default=None,
        help="Show the runtime FPS counter; overrides the mode configuration.",
    )

    parser.add_argument(
        "--performance",
        action="store_true",
        default=None,
        help="Enable runtime performance diagnostics; overrides the mode configuration.",
    )

    parser.add_argument(
        "--preflight",
        action="store_true",
        default=None,
        help="Run startup diagnostics and exit without entering the control loop.",
    )

    parser.add_argument(
        "--read-arduino-output",
        action="store_true",
        default=None,
        help="Print telemetry lines received from Arduino.",
    )

    parser.add_argument(
        "--send-traffic-stop-command",
        action="store_true",
        default=None,
        help="Send the Arduino STOP command when a traffic STOP sign is detected.",
    )

    parser.add_argument(
        "--camera-execution",
        choices=("in-process", "process"),
        default=None,
        metavar="BACKEND",
        help="Camera capture backend: in-process (default) or experimental process isolation.",
    )
    parser.add_argument(
        "--sign-execution",
        choices=("thread", "process"),
        default=None,
        metavar="BACKEND",
        help="Traffic-sign inference backend: thread (default) or experimental process isolation.",
    )
    parser.add_argument(
        "--multiprocess-camera",
        dest="multiprocess_camera",
        action="store_true",
        default=False,
        help="Compatibility shortcut for --camera-execution process (camera only).",
    )
    parser.add_argument(
        "--multiprocess",
        dest="multiprocess",
        action="store_true",
        default=False,
        help="Deprecated compatibility alias: enable both camera and sign process backends.",
    )

    parser.add_argument(
        "--async-perception",
        action="store_true",
        default=False,
        help=(
            "Enable frame-scoped asyncio coordination for independent perception "
            "requests in physical City/Race modes; does not enable multiprocessing."
        ),
    )
    parser.add_argument(
        "--process-pool",
        action="store_true",
        default=False,
        help=(
            "Enable the full process-perception topology in City/Race: camera "
            "capture and traffic-sign inference use dedicated processes, and "
            "eligible AprilTag/traffic-light/object detectors use the auxiliary "
            "process pool. Lane tracking and control stay in the main runtime."
        ),
    )
    parser.add_argument(
        "--process-pool-max-workers",
        type=_positive_int,
        default=None,
        metavar="N",
        help=(
            "Maximum auxiliary process-pool workers (1..64); auto-sized to "
            "available CPU capacity by default and requires --process-pool."
        ),
    )

    parser.add_argument(
        "--sign-intra-op-threads",
        type=int,
        default=None,
        metavar="N",
        help=(
            "CPU thread budget for ONNX traffic-sign inference in process mode "
            "(default: 1); requires --sign-execution process, --multiprocess, "
            "or --process-pool."
        ),
    )

    parser.add_argument(
        "--camera-mode",
        choices=["picam", "webcam", "opencv"],
        default=None,
        help="Select the camera backend; overrides the mode configuration.",
    )

    parser.add_argument(
        "--camera-index",
        type=int,
        default=None,
        metavar="INDEX",
        help="OpenCV camera index when using webcam/opencv; overrides the mode configuration.",
    )

    parser.add_argument(
        "--ml-lane-model",
        choices=[
            "unet_depthwise_nano",
            "unet_depthwise_small",
        ],
        default=None,
        help="Enable ML lane detection with the selected model.",
    )

    parser.add_argument(
        "--city-lane-detector",
        choices=["default", "blsf-beta"],
        default=None,
        help=(
            "City mode lane detector. 'blsf-beta' enables the experimental "
            "classical BLSF pipeline; default keeps the existing detector."
        ),
    )

    parser.add_argument("--simulator-host", default=None, help="Simulator host/IP.")
    parser.add_argument("--simulator-port", type=_port, default=None, help="Simulator port (CARLA 2000; AVIS Engine 25001).")
    parser.add_argument("--simulator-timeout", dest="simulator_timeout", type=_positive_finite_fps, default=None, metavar="SECONDS")
    parser.add_argument("--simulator-vehicle-filter", default=None, help="CARLA vehicle blueprint filter.")
    lidar_group = parser.add_mutually_exclusive_group()
    lidar_group.add_argument("--simulator-lidar", dest="simulator_lidar", action="store_true", default=None)
    lidar_group.add_argument("--no-simulator-lidar", dest="simulator_lidar", action="store_false", default=None)
    parser.add_argument("--simulator-lidar-range-m", type=_positive_finite_fps, default=None)
    parser.add_argument("--simulator-lidar-channels", type=_positive_int, default=None)
    parser.add_argument("--simulator-lidar-points-per-second", type=_positive_int, default=None)
    parser.add_argument("--simulator-lidar-rotation-frequency", type=_positive_finite_fps, default=None)
    parser.add_argument("--simulator-camera-fov", type=_positive_finite_fps, default=None)
    parser.add_argument("--simulator-target-speed", type=_finite_nonnegative, default=None, help="km/h for CARLA; 0..100 percent for AVIS.")
    parser.add_argument("--simulator-throttle-limit", type=_confidence, default=None)
    lane_group = parser.add_mutually_exclusive_group()
    lane_group.add_argument("--simulator-stop-on-lost-lane", dest="simulator_stop_on_lost_lane", action="store_true", default=None)
    lane_group.add_argument("--simulator-keep-speed-on-lost-lane", dest="simulator_stop_on_lost_lane", action="store_false", default=None)
    crosswalk_group = parser.add_mutually_exclusive_group()
    crosswalk_group.add_argument("--simulator-stop-on-crosswalk", dest="simulator_stop_on_crosswalk", action="store_true", default=None)
    crosswalk_group.add_argument("--simulator-continue-on-crosswalk", dest="simulator_stop_on_crosswalk", action="store_false", default=None)
    steer_group = parser.add_mutually_exclusive_group()
    steer_group.add_argument("--simulator-steering-inverted", dest="simulator_steering_inverted", action="store_true", default=None)
    steer_group.add_argument("--simulator-steering-normal", dest="simulator_steering_inverted", action="store_false", default=None)
    parser.add_argument("--simulator-avis-sensor-angle", type=_sensor_angle, default=None, metavar="DEGREES")
    parser.add_argument("--simulator-obstacle-stop-distance-cm", type=_finite_nonnegative, default=None,
                        metavar="CM", help="Brake when the nearest forward range is at or below this distance; 0 disables the range stop.")

    args = parser.parse_args(argv)

    if args.multiprocess and (
        args.camera_execution is not None
        or args.sign_execution is not None
        or args.multiprocess_camera
    ):
        parser.error("--multiprocess cannot be combined with individual execution-backend selectors")
    if args.multiprocess_camera and args.camera_execution is not None:
        parser.error("--multiprocess-camera cannot be combined with --camera-execution")
    if args.process_pool_max_workers is not None:
        if not args.process_pool:
            parser.error("--process-pool-max-workers requires --process-pool")
        if args.process_pool_max_workers > 64:
            parser.error("--process-pool-max-workers must be between 1 and 64")
    if args.process_pool and args.mode not in {"city", "race"}:
        parser.error("--process-pool is currently supported only in physical City/Race modes")

    # Preserve the old attribute for callers that used it as an umbrella flag.
    if args.multiprocess:
        args.multiprocess_camera = True

    # A dashboard access-mode flag is an explicit request to run the dashboard.
    # Without this implication, --stream-read-only alone silently disables the
    # server because --stream defaults to False.
    if args.stream_control is not None:
        args.stream = True
    if args.stream_insecure and not args.stream:
        parser.error("--stream-insecure requires --stream (or --stream-read-only/--stream-control)")
    return args
