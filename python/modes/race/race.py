import modes.race.config_race as config_race 

from utils.config_mode import set_race_mode
# set_race_mode()

from manager.output_manager import OutputManager
from modes.physical_runtime import PhysicalModeRuntimeMixin
from modes.race.behaviors import RaceStartFinishMixin, RaceObstacleBehaviorMixin
from modes.race.diagnostics import RaceDiagnosticsMixin
from modes.race.streaming import RaceStreamingMixin
from vision.camera import Camera
from vision.race_vision_processing import VisionProcessor
from visualization.lane_debug_overlay import roi_color_bgr
from vision.apriltag import (
    ApriltagDetector,
    crop_debug_frame_roi,
    merge_debug_frame_roi,
    roi_bounds,
    translate_apriltag_detections,
)
from vision.object_detector import ObjectDetector
from traffic_sign_detector.svm_detector import TrafficSignDetector as SVMTrafficSignDetector
from traffic_sign_detector.yolo_detector import TrafficSignDetector as YOLOTrafficSignDetector
from traffic_sign_detector.async_detector import AsyncSignDetector
from traffic_sign_detector.process_detector import ProcessSignDetector
from traffic_sign_detector.area_filter import (
    accepts_sign_detection,
    normalize_sign_name,
)
from traffic_sign_detector.overlay import (
    draw_sign_result_overlay,
    translate_sign_coordinate,
)
from traffic_sign_detector.stop_hold import StopSignHold
from middleware.pipeline import PerceptionFrameRejected
from traffic_sign_detector.race_start_gate import RaceStartGate, RaceFinishState
from train_sign_detector.labels import SIGN_LABELS
from controller import RobotController
from controller.odometry import EncoderOdometry
from controller.perception_confidence import PerceptionConfidenceEstimator, ConfidenceSpeedLimiter
from controller.physical_lane_policy import (
    apply_physical_lane_policy,
    handle_motor_command_result,
    stop_for_actuator_failure,
)
from controller.adaptive_obstacle import AdaptiveObstaclePlanner
from modes.race.config_race import (
    SPEED, SERVO_CENTER,
    TURN_LEFT, TURN_RIGHT, STRAIGHT, STOP)
from stream import publish_camera_frame_fallback, publish_vision_debug, start_stream, stop_stream
from vision.frame_health import is_camera_frame_obscured
import logging
import cv2
import math
import numpy as np
import time
import threading
from functools import wraps
from utils.fps import FPS
from utils.processing_rate import ProcessingRateController, DEFAULT_TARGET_FPS
from utils.roi_manager import crop_image

# Set to False to completely bypass sign and tag processing

def _measure_stage(stage_name):
    """Collect duration for an expensive method when performance metrics exist."""
    def decorate(function):
        @wraps(function)
        def measured(self, *args, **kwargs):
            started = time.monotonic()
            try:
                return function(self, *args, **kwargs)
            finally:
                metrics = getattr(self, "metrics", None)
                if metrics is not None:
                    metrics.record_stage(
                        stage_name, (time.monotonic() - started) * 1000.0
                    )
        return measured
    return decorate


def _draw_process_sign_overlay(debug_frame, source_frame, coordinate, label, config):
    """Draw process-returned ROI coordinates locally to avoid shipping debug frames over IPC."""
    if debug_frame is None or source_frame is None or not coordinate or not label:
        return
    try:
        top = int(float(getattr(config, "ST_TOP_ROI", 0.0)) * source_frame.shape[0])
        left = int(float(getattr(config, "ST_LEFT_ROI", 0.0)) * source_frame.shape[1])
        (x1, y1), (x2, y2) = coordinate
        p1 = (int(x1) + left, int(y1) + top)
        p2 = (int(x2) + left, int(y2) + top)
        cv2.rectangle(debug_frame, p1, p2, roi_color_bgr(config, "ST"), 2)
        cv2.putText(
            debug_frame, str(label), (p1[0], max(0, p1[1] - 10)),
            cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 255), 2, cv2.LINE_AA,
        )
    except (TypeError, ValueError, IndexError, AttributeError):
        logger.debug("Skipping invalid process sign overlay", exc_info=True)


logger = logging.getLogger(__name__)


def _validate_race_sign_detector_policy(config, *, require_sign=False):
    """Reject SVM when Race needs confidence-qualified STOP observations.

    The SVM adapter currently returns a class label and geometry, not a
    calibrated confidence value. Race deliberately refuses to infer confidence
    from a hard class label; a missing score cannot be treated as STOP present.
    """
    method = str(getattr(config, "SIGN_DETECTOR_METHOD", "yolo")).strip().lower()
    if method != "svm":
        return

    start_gate_requires_sign = bool(
        getattr(config, "RACE_START_ON_STOP_SIGN", False)
    )
    sign_only_monitoring = bool(
        getattr(config, "WITH_SIGN", False)
        and not getattr(config, "WITH_APRILTAG", False)
    )
    if start_gate_requires_sign or require_sign or sign_only_monitoring:
        raise ValueError(
            "Race STOP detection requires a confidence-scored sign detector. "
            "The SVM detector returns class labels without calibrated confidence; "
            "select YOLO or use AprilTag-only marker detection instead."
        )


def _cleanup_failed_runtime_construction(config):
    """Release resources already created if Robot.__init__ aborts partway through."""
    resources = (
        ("sign_detector", "close"),
        ("output_manager", "close"),
        ("camera", "release"),
        ("arduino_connection", "close"),
    )
    seen = set()
    for attribute, method_name in resources:
        resource = getattr(config, attribute, None)
        if resource is None or id(resource) in seen:
            continue
        seen.add(id(resource))
        method = getattr(resource, method_name, None)
        if not callable(method):
            continue
        try:
            method()
        except Exception:
            logger.exception(
                "Failed to release partial runtime resource %s during startup rollback",
                attribute,
            )
    for attribute in (
        "sign_detector", "output_manager", "camera", "robot_controller",
        "arduino_connection", "encoder_odometry", "runtime_robot",
    ):
        if hasattr(config, attribute):
            try:
                delattr(config, attribute)
            except Exception:
                logger.debug("Could not clear partial runtime reference %s", attribute, exc_info=True)
STOP_SIGN_CLASS_ID = next(
    class_id for class_id, name in SIGN_LABELS.items() if name == "STOP"
)

# keep defaults (config_race can override)
OUTPUT_DIR = getattr(config_race, "OUTPUT_DIR", "output")
VIDEO_FPS = getattr(config_race, "VIDEO_FPS", 20)
VIDEO_CODEC = getattr(config_race, "VIDEO_CODEC", "mp4v")

if not hasattr(config_race, "debug_frames_list") or not isinstance(config_race.debug_frames_list, list):
    config_race.debug_frames_list = [None, None]

config_race.DEBUG = False


class Robot(
    PhysicalModeRuntimeMixin, RaceStartFinishMixin, RaceObstacleBehaviorMixin,
    RaceDiagnosticsMixin, RaceStreamingMixin,
):
    @property
    def runtime_config(self):
        return config_race

    @property
    def runtime_processing_rate_factory(self):
        return ProcessingRateController

    def __init__(self):
        # Validate this before opening camera/serial resources. A class-only SVM
        # result cannot satisfy Race's confidence-qualified STOP policy.
        _validate_race_sign_detector_policy(config_race)
        self.metrics = getattr(config_race, "runtime_metrics", None)
        self.health = getattr(config_race, "health_monitor", None)
        self.camera = Camera(config=config_race)
        self.control = RobotController(config=config_race)
        config_race.arduino_connection = self.control.connection
        config_race.robot_controller = self.control
        self.flask_thread = None
        self.runtime_exception = None
        self._next_control_time = time.monotonic()
        self.processing_rate = ProcessingRateController(
            getattr(config_race, "TARGET_PROCESSING_FPS", DEFAULT_TARGET_FPS)
        )
        config_race.processing_rate_controller = self.processing_rate
        
        if (
            getattr(config_race, "ENCODER_MAP_ENABLED", False)
            or getattr(config_race, "ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED", False)
            or getattr(config_race, "LANE_LOSS_PULSE_RECOVERY_ENABLED", False)
        ):
            self.odometry = EncoderOdometry(
                config_race.ENCODER_PULSE_DISTANCE_CM,
                wheelbase_cm=config_race.ENCODER_WHEELBASE_CM,
                servo_center=self.control.servo_center,
                servo_min=self.control.min_servo_angle,
                servo_max=self.control.max_servo_angle,
                road_angle_min_deg=config_race.ENCODER_ROAD_ANGLE_MIN_DEG,
                road_angle_max_deg=config_race.ENCODER_ROAD_ANGLE_MAX_DEG,
            )
            if not self.control.request_encoder_telemetry():
                raise RuntimeError("Selected firmware did not acknowledge encoder telemetry ODOM2")
            self.control._encoder_telemetry_ready = True
            config_race.encoder_odometry = self.odometry
        else:
            self.odometry = None

        if getattr(config_race, "CONFIDENCE_AWARE_ENABLED", False):
            self.confidence_estimator = PerceptionConfidenceEstimator()
            self.confidence_limiter = ConfidenceSpeedLimiter(
                config_race.CONFIDENCE_SLOW_THRESHOLD,
                config_race.CONFIDENCE_STOP_THRESHOLD,
            )
            config_race.perception_confidence = None
        else:
            self.confidence_estimator = self.confidence_limiter = None

        if getattr(config_race, "ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED", False):
            if not self.control.request_adaptive_lane_mode(config_race.OBSTACLE_STOP_DISTANCE_CM):
                raise RuntimeError("Firmware did not acknowledge host-adaptive lane ownership")
            self.control._adaptive_mode_ready = True
            self.obstacle_planner = AdaptiveObstaclePlanner(
                config_race.OBSTACLE_TRIGGER_DISTANCE_CM,
                config_race.OBSTACLE_STOP_DISTANCE_CM,
                config_race.OBSTACLE_LANE_WIDTH_CM,
                config_race.OBSTACLE_ROBOT_WIDTH_CM,
                config_race.OBSTACLE_CLEARANCE_CM,
                servo_center=self.control.servo_center,
                servo_min=self.control.min_servo_angle,
                servo_max=self.control.max_servo_angle,
            )
            config_race.adaptive_reconnected = False
        else:
            self.obstacle_planner = None
            # Preserve legacy sequence configuration and EEPROM persistence.
            # Preserve the previous geometry-derived default exactly (48 pulses; servo angles 60/120).
            # Values now come from this mode's JSON-backed settings.
            cmd_avoid_left = config_race.OBSTACLE_LANE_LEFT_SEQUENCE
            cmd_return_right = config_race.OBSTACLE_LANE_RIGHT_SEQUENCE
            if not getattr(config_race, "WITHOUT_ARDUINO", False) and not self._shutdown_requested():
                if not self.control.configure_lane_sequences(
                    cmd_avoid_left,
                    cmd_return_right,
                    persist=True,
                    command_delay_s=0.4,
                ):
                    raise RuntimeError(
                        "Arduino did not confirm the Race obstacle lane sequences; "
                        "startup aborted to prevent using stale EEPROM configuration."
                    )


        self.vision = VisionProcessor()
        config_race.vision_processor = self.vision
        self.apriltag_detector = ApriltagDetector(config=config_race)
        self.last_tag = None
        self.stop_last_seen = None
        self.read_sign_counter = 0
        self.last_sign_result_id = 0
        self.stop_hold = StopSignHold()
        self.race_start_gate = (
            RaceStartGate(
                getattr(config_race, "RACE_STOP_ABSENCE_SECONDS", 1.0),
                getattr(config_race, "SIGN_RESULT_MAX_AGE", 0.75),
            )
            if getattr(config_race, "RACE_START_ON_STOP_SIGN", False)
            else None
        )
        self.race_finish = (
            RaceFinishState(config_race.RACE_FINISH_AFTER_SECONDS, config_race.RACE_FINISH_SPEED)
            if getattr(config_race, "RACE_FINISH_AFTER_SECONDS", None) is not None
            else None
        )
        self._race_timer_started = False
        self._race_start_gate_motion_released = self.race_start_gate is None
        self.stop_hold_detector_kind = None
        self.last_sign_observation_fresh = False
        self.last_sign_observation_at = None
        self._last_stop_command_at = None
        self._last_stop_release_attempt_at = None
        # This records Python's controller gate, not a confirmed MCU latch.
        self._mcu_stop_latched = False
        self._stop_connection_state = None
        
        # Initialize sign detector strictly based on USE_SIGN variable
        self._marker_lock = threading.RLock()
        self.sign_detector = None
        self._sign_worker = None
        if config_race.WITH_SIGN:
            try:
                self._ensure_sign_detector()
            except Exception:
                # A process-backed detector can fail during spawn/model load.
                # Do not leak the already-started camera worker in a failed
                # Robot constructor.
                try:
                    self.camera.release()
                except Exception:
                    logger.exception("Failed to release camera after sign-worker startup failure")
                try:
                    self.control.connection.close()
                except Exception:
                    logger.exception("Failed to close serial after sign-worker startup failure")
                raise
        # Keep the worker idle until the active-race STOP monitor starts.
        if self.sign_detector is not None and self.race_start_gate is None:
            self.sign_detector.pause()
        setattr(config_race, "sign_detector", self.sign_detector)
        config_race.apply_marker_mode = self.apply_marker_mode
            
        # OutputManager instance 
        self.output = OutputManager(config_module=config_race, output_dir=OUTPUT_DIR)
        self.fps = FPS(config=config_race)
        self.object_detector = ObjectDetector()

        if self.health is not None:
            from utils.health import HealthState
            self.health.set_lifecycle(HealthState.READY)


        config_race.runtime_robot = self

    def _ensure_sign_detector(self):
        worker = getattr(self, "_sign_worker", None)
        current = getattr(self, "sign_detector", None)
        is_middleware_client = (
            current is not None
            and type(current).__name__ == "SignDetectionClient"
            and type(current).__module__ == "middleware.adapters.detectors"
        )
        if worker is None and current is not None and not is_middleware_client:
            worker = current
        if worker is None:
            if bool(getattr(config_race, "MULTIPROCESS_SIGN_DETECTOR", False)):
                camera = getattr(self, "camera", None)
                frame_width = int(getattr(camera, "width", getattr(config_race, "CAM_WIDTH", 640)))
                frame_height = int(getattr(camera, "height", getattr(config_race, "CAM_HEIGHT", 480)))
                worker = ProcessSignDetector(
                    config_race.SIGN_DETECTOR_METHOD,
                    intra_op_num_threads=getattr(
                        config_race, "MULTIPROCESS_SIGN_INTRA_OP_THREADS", 1
                    ),
                    svm_temporal_tracking_enabled=bool(
                        getattr(config_race, "SVM_TEMPORAL_TRACKING_ENABLED", False)
                    ),
                    max_frame_bytes=max(1, frame_width * frame_height * 3),
                )
            else:
                detector = (
                    SVMTrafficSignDetector(
                        temporal_tracking_enabled=bool(
                            getattr(config_race, "SVM_TEMPORAL_TRACKING_ENABLED", False)
                        )
                    )
                    if config_race.SIGN_DETECTOR_METHOD == "svm"
                    else YOLOTrafficSignDetector(
                        intra_op_num_threads=getattr(
                            config_race, "YOLO_INTRA_OP_THREADS", 1
                        )
                    )
                )
                worker = AsyncSignDetector(detector)
            self._sign_worker = worker

        pipeline = getattr(self, "_perception_middleware", None)
        if pipeline is not None and not pipeline.closed:
            pipeline.attach_sign_worker(worker)
            self.sign_detector = pipeline.sign_client
        else:
            self.sign_detector = worker
        setattr(config_race, "sign_detector", self.sign_detector)

    def apply_marker_mode(self, mode):
        mode = str(mode).lower()
        with self._marker_lock:
            if mode == "sign":
                _validate_race_sign_detector_policy(
                    config_race, require_sign=True
                )
                self._ensure_sign_detector()
            elif mode not in {"apriltag", "none"}:
                raise ValueError(f"unsupported marker mode: {mode}")
            config_race.WITH_SIGN = mode == "sign"
            config_race.WITH_APRILTAG = mode == "apriltag"
            if hasattr(config_race, "USE_SIGN"):
                config_race.USE_SIGN = config_race.WITH_SIGN





    def _run_stop_hold_cycle(self):
        """Check STOP on every camera frame while keeping Debug/Stream alive."""
        frame, frame_resized = self._capture_camera_frame(with_resize=True)
        if not self.camera.last_capture_valid or frame_resized is None:
            self._keep_stop_hold()
            self._pace_control_loop()
            return

        if is_camera_frame_obscured(frame):
            self._keep_stop_hold()
            self._handle_camera_obscured_frame(frame_resized)
            self._pace_control_loop()
            return

        self._clear_camera_obscured_state()
        publish_camera_frame_fallback(config_race, frame)
        debug_frame = frame.copy() if (config_race.STREAM or config_race.DEBUG) else None
        sign_text, _, debug_frame, _ = self.handle_read_sign_or_tag(
            frame,
            debug_frame,
            force_check=True,
        )
        if self._consume_auxiliary_perception_error():
            self._keep_stop_hold()
            self._pace_control_loop()
            return
        if self.stop_hold.active:
            self._release_stop_hold_if_ready()
        still_holding = self.stop_hold.active
        if still_holding:
            self._keep_stop_hold()

        if config_race.STREAM or config_race.DEBUG:
            status = "STOP HOLD" if still_holding else "STOP CLEARED - resuming next frame"
            result = {
                "steering_angle": int(getattr(config_race, "SERVO_CENTER", SERVO_CENTER)),
                "error": 0,
                "lane_type": "stop_hold" if still_holding else "stop_cleared",
                "perception_valid": True,
                "crosswalk": False,
                "debug": {"combined": debug_frame if debug_frame is not None else frame_resized},
            }
            self.handle_debug_stream(
                result,
                frame_resized,
                int(getattr(config_race, "SERVO_CENTER", SERVO_CENTER)),
                status,
                "STOP" if still_holding else "STOP CLEARED",
            )

        self._pace_control_loop()


   

    def _read_stop_sign_if_active(self, frame, debug_frame):
        """Monitor STOP after the timed Race phase begins, when configured."""
        finish_state = getattr(self, "race_finish", None)
        if finish_state is not None and (
            not getattr(self, "_race_timer_started", False)
            or not finish_state.finishing
        ):
            return "None", debug_frame

        if not (config_race.WITH_SIGN or config_race.WITH_APRILTAG):
            return "None", debug_frame

        detector = getattr(self, "sign_detector", None)
        if config_race.WITH_SIGN:
            if detector is None:
                self._ensure_sign_detector()
                detector = self.sign_detector
            detector.resume()

        sign_text, _, debug_frame, _ = self.handle_read_sign_or_tag(
            frame,
            debug_frame,
            force_check=True,
            phase_only="monitor",
        )
        if self._consume_auxiliary_perception_error():
            self._maintain_perception_safety_stop()
            return "", debug_frame
        return sign_text, debug_frame

    def _hold_last_steering_if_lane_missing(self, result):
        """Apply the race policy for a temporarily missing lane estimate."""
        if result.get("lane_type") != "none":
            return False

        held_angle = self.control.last_angle
        if held_angle is None:
            held_angle = getattr(self.control, "current_angle", None)
        if held_angle is None:
            held_angle = int(getattr(config_race, "SERVO_CENTER", SERVO_CENTER))

        result["steering_angle"] = int(held_angle)
        logger.debug(
            "Race lane markings not detected; holding steering angle %s",
            held_angle,
        )
        return True

    def run(self):
        logger.info("starting")
        self.fps.start()
        try:
            if getattr(self, "vision", None) is not None:
                self._start_perception_middleware(self.vision, "race")
            if self.health is not None:
                from utils.health import HealthState
                self.health.set_lifecycle(HealthState.RUNNING)

            if getattr(self, "race_start_gate", None) is not None:
                self._set_race_inhibited(True, "race_start_gate")

            while not self._shutdown_requested():
                self.fps.loop_update()
                self.fps.maybe_log_performance()
                if self._consume_middleware_runtime_fault():
                    # Stop before traffic-light, crosswalk, race-gate, or
                    # lane-loss branches can submit another motor command.
                    self._pace_control_loop()
                    continue
                start_gate = getattr(self, "race_start_gate", None)
                if (
                    start_gate is not None
                    and not getattr(
                        self, "_race_start_gate_motion_released", start_gate.released
                    )
                ):
                    self._run_race_start_gate_cycle()
                    continue
                if self.stop_hold.active:
                    self._run_stop_hold_cycle()
                    continue

                if config_race.RUN_LVL == "STOP":
                    # Operator-selected STOP uses the same mode-owned MCU latch.
                    self._set_mcu_stop_latched(True)

                    if config_race.STREAM or config_race.DEBUG:
                        frame, frame_resized = self._capture_camera_frame(with_resize=True)
                        if self.camera.last_capture_valid and frame_resized is not None:
                            # Match Vision output dimensions so frame text and guides keep a stable scale.
                            result = {
                                "steering_angle": int(getattr(config_race, "SERVO_CENTER", SERVO_CENTER)),
                                "error": 0,
                                "lane_type": "stopped",
                                "perception_valid": True,
                                "debug": {"combined": frame_resized},
                            }
                            publish_vision_debug(config_race, result)
                            self.handle_debug_stream(
                                result, frame_resized, int(getattr(config_race, "SERVO_CENTER", SERVO_CENTER)),
                                False, "stopped"
                            )
                    self._pace_control_loop()
                    continue

                # The MCU stop latch stays closed until a fresh lane/control
                # cycle renews the control-progress lease.

                if config_race.SHOW_FPS:
                    self.fps.print_every_second(
                        self.fps.instant_fps,
                        "|",
                        self.fps.second_fps,
                        "|",
                        self.fps.avg_fps,
                    )

                if config_race.DEBUG:
                    cv2.waitKey(1)

                # Keep perception and the actuator decision in one cycle.
                # STOP-hold and operator-stop paths above remain unthrottled.
                if not self._wait_for_processing_slot():
                    break
                
                angle = int(getattr(config_race, "SERVO_CENTER", SERVO_CENTER))
            
                frame, frame_resized = self._capture_camera_frame(with_resize=True)
                self.camera.last_frame = frame
                if not self.camera.last_capture_valid or frame_resized is None:
                    if getattr(self, "_physical_lane_policy", None) is not None:
                        self._physical_lane_policy.reset()
                    if not self.control.stop(reason="camera_frame_invalid"):
                        stop_for_actuator_failure(
                            self, config_race, "Invalid-camera-frame STOP"
                        )
                    self._pace_control_loop()
                    continue
                if is_camera_frame_obscured(frame):
                    if getattr(self, "_physical_lane_policy", None) is not None:
                        self._physical_lane_policy.reset()
                    self._handle_camera_obscured_frame(frame_resized)
                    self._pace_control_loop()
                    continue
                self._clear_camera_obscured_state()
                publish_camera_frame_fallback(config_race, frame)
                if config_race.STREAM or config_race.DEBUG:
                    debug_frame = frame.copy()
                else:
                    debug_frame = None
                
                perception_started = time.monotonic()
                lane_started = time.monotonic()
                result = self._detect_lane_or_hold(frame_resized, debug_frame)
                if result is None:
                    self._pace_control_loop()
                    continue
                publish_vision_debug(config_race, result)
                self.fps.update()
                if getattr(self, "metrics", None) is not None:
                    self.metrics.record_stage(
                        "lane", (time.monotonic() - lane_started) * 1000.0
                    )
                observation_at = getattr(getattr(self, "camera", None), "last_capture_at", None)
                confidence = None
                if getattr(self, "confidence_estimator", None) is not None:
                    confidence_started = time.monotonic()
                    confidence = self.confidence_estimator.evaluate(
                        result, frame_valid=self.camera.last_capture_valid,
                        frame_at=observation_at,
                        observation_token=getattr(self.camera, "frame_sequence", observation_at),
                    )
                    if getattr(self, "metrics", None) is not None:
                        self.metrics.record_stage(
                            "confidence",
                            (time.monotonic() - confidence_started) * 1000.0,
                        )
                    config_race.perception_confidence = confidence
                if getattr(self, "metrics", None) is not None:
                    self.metrics.record_perception(
                        (time.monotonic() - perception_started) * 1000.0,
                        bool(result.get("perception_valid", False)),
                    )

                sign_text = "None"
                finish_state = getattr(self, "race_finish", None)
                if finish_state is not None and self._race_timer_started:
                    finish_state.update(time.monotonic())
                # When timed finishing is configured, sign/marker perception
                # starts only after its timer elapses; STOP then remains active.
                sign_text, debug_frame = self._read_stop_sign_if_active(
                    frame, debug_frame
                )
                if self.stop_hold.active:
                    self.handle_debug_stream(
                        result,
                        frame,
                        result.get("steering_angle", getattr(config_race, "SERVO_CENTER", SERVO_CENTER)),
                        "STOP HOLD",
                        "STOP",
                    )
                    self._keep_stop_hold()
                    self._pace_control_loop()
                    continue

                firmware_status, firmware_status_fresh = (
                    self._read_physical_motion_status()
                )
                firmware_hardcode_active = False
                firmware_pulse_owned = False
                if not getattr(self.control, "without_arduino", False):
                    if not firmware_status_fresh:
                        self._reset_lane_loss_pulse_recovery(
                            "fresh Arduino motion-ownership telemetry unavailable"
                        )
                        self._maintain_perception_safety_stop()
                        if config_race.STREAM or config_race.DEBUG:
                            self.handle_debug_stream(
                                result, frame,
                                int(getattr(self.control, "last_angle", None)
                                    or getattr(config_race, "SERVO_CENTER", SERVO_CENTER)),
                                "Arduino motion status stale; STOP held", sign_text,
                            )
                        self._pace_control_loop()
                        continue
                    firmware_hardcode_active = (
                        firmware_status.get("doing_hardcode") is True
                    )
                    firmware_pulse_owned = bool(
                        firmware_status.get(
                            "pulse_motion_owned", firmware_hardcode_active
                        )
                    )
                    if firmware_pulse_owned:
                        # STOP-sign perception remains active, but lane-loss
                        # policy is suspended for all firmware-owned pulse
                        # activity, not only multi-step hardcode routes.
                        self._reset_lane_loss_pulse_recovery(
                            "firmware-owned pulse motion"
                        )
                        if not self._report_control_progress():
                            stop_for_actuator_failure(
                                self, config_race, "Firmware pulse control-progress watchdog"
                            )

                lane_missing = (
                    result.get("lane_type") == "none"
                    if firmware_pulse_owned
                    else self._hold_last_steering_if_lane_missing(result)
                )
                if firmware_pulse_owned:
                    lane_state = (
                        "HARD_CODE_MOTION"
                        if firmware_hardcode_active
                        else "FIRMWARE_PULSE_MOTION"
                    )
                    lane_speed_limit = abs(int(getattr(config_race, "SPEED", SPEED)))
                    result["steering_angle"] = int(
                        firmware_status.get(
                            "servo",
                            getattr(self.control, "last_angle", None)
                            or getattr(config_race, "SERVO_CENTER", SERVO_CENTER),
                        )
                    )
                else:
                    lane_speed_limit, lane_state = apply_physical_lane_policy(
                        self, config_race, result, getattr(config_race, "SPEED", SPEED)
                    )
                    if not lane_missing:
                        recovery = getattr(self, "_lane_loss_pulse_recovery", None)
                        if recovery is not None and (
                            recovery.state != "IDLE"
                            or bool(getattr(self, "_lane_loss_pulse_recovery_latched", False))
                        ):
                            self._reset_lane_loss_pulse_recovery(
                                "fresh lane geometry reacquired"
                            )
                if lane_state == "PULSE_RECOVERY" and getattr(self, "obstacle_planner", None) is not None:
                    # Adaptive obstacle planning is a separate actuator owner;
                    # do not mix it with the fixed-distance lane-loss fallback.
                    decision = self.obstacle_planner._safe(
                        "lane-loss pulse recovery is incompatible with adaptive obstacle ownership"
                    )
                    self._trace_adaptive_obstacle_override(
                        decision["reason"], source="lane_loss_pulse_recovery"
                    )
                    self._latch_adaptive_obstacle_safe_stop(decision["reason"])
                    if config_race.STREAM or config_race.DEBUG:
                        self.handle_debug_stream(
                            result, frame,
                            int(getattr(config_race, "SERVO_CENTER", SERVO_CENTER)),
                            "adaptive obstacle safety stop",
                            decision["reason"],
                        )
                    self._pace_control_loop()
                    continue

                finish_state = getattr(self, "race_finish", None)
                if lane_state == "PULSE_RECOVERY" and bool(
                    getattr(finish_state, "finishing", False)
                ):
                    self._maintain_perception_safety_stop()
                    if config_race.STREAM or config_race.DEBUG:
                        self.handle_debug_stream(
                            result, frame,
                            int(getattr(config_race, "SERVO_CENTER", SERVO_CENTER)),
                            "finish safety stop",
                            "Lane loss during the finish phase; pulse recovery is inhibited.",
                        )
                    self._pace_control_loop()
                    continue

                if lane_state == "SAFE_STOP":
                    if getattr(self, "obstacle_planner", None) is not None:
                        decision = self.obstacle_planner._safe("lane perception unavailable")
                        self._trace_adaptive_obstacle_override(
                            decision["reason"], source="lane_perception_unavailable"
                        )
                        self._latch_adaptive_obstacle_safe_stop(decision["reason"])
                    else:
                        # Keep the host motion gate latched and retry an
                        # unacknowledged firmware STOP at a bounded rate. Do
                        # not flood the serial worker once per camera frame.
                        self._maintain_perception_safety_stop()
                    if config_race.STREAM or config_race.DEBUG:
                        self.handle_debug_stream(
                            result,
                            frame,
                            result.get("steering_angle", getattr(config_race, "SERVO_CENTER", SERVO_CENTER)),
                            "perception unavailable",
                            "",
                        )
                    self._pace_control_loop()
                    continue

                if lane_state in {"HARD_CODE_MOTION", "FIRMWARE_PULSE_MOTION"}:
                    hardcode_angle = int(
                        result.get("steering_angle")
                        or getattr(config_race, "SERVO_CENTER", SERVO_CENTER)
                    )
                    if config_race.STREAM or config_race.DEBUG:
                        self.handle_debug_stream(
                            result, frame, hardcode_angle,
                            self._format_firmware_motion_status(firmware_status),
                            sign_text,
                        )
                    self._pace_control_loop()
                    continue

                if lane_state == "PULSE_RECOVERY":
                    recovery_result = self._advance_lane_loss_pulse_recovery(
                        firmware_status
                    )
                    recovery_angle = int(
                        recovery_result.get("steering_angle")
                        or getattr(config_race, "SERVO_CENTER", SERVO_CENTER)
                    )
                    result["steering_angle"] = recovery_angle
                    recovery_status = (
                        "LANE LOSS PULSE RECOVERY "
                        f"· {recovery_result.get('progress_pulses', 0)}/"
                        f"{recovery_result.get('target_pulses', 0)} pulses "
                        f"· PWM {recovery_result.get('speed_pwm', 0)}"
                        if recovery_result.get("state") == "ACTIVE"
                        else "LANE LOSS STOP · " + str(recovery_result.get("reason", "recovery stopped"))
                    )
                    if config_race.STREAM or config_race.DEBUG:
                        self.handle_debug_stream(
                            result, frame, recovery_angle,
                            recovery_status, sign_text,
                        )
                    self._pace_control_loop()
                    continue

                angle = result.get("steering_angle")
                status = "running"

                if config_race.DETECT_OBJECT:
                    self.handle_detect_object(frame)

                if config_race.AUTO_UPDATE_KP:
                    self.control.update_kp(result["kp"])

                # Renew immediately before any operation that can release the
                # MCU/host gate or emit steering/throttle commands.
                if not self._report_control_progress():
                    stop_for_actuator_failure(
                        self, config_race, "Control progress watchdog"
                    )
                    self._pace_control_loop()
                    continue

                # Normal lane-following may release a prior perception STOP;
                # pulse recovery deliberately must not clear a latched STOP.
                if not self._release_perception_safety_stop():
                    # Keep rendering the current valid lane result while the
                    # MCU still owns a physical STOP latch.
                    if config_race.STREAM or config_race.DEBUG:
                        self.handle_debug_stream(
                            result,
                            frame,
                            angle,
                            "MOTION INHIBITED — WAITING FOR FIRMWARE RESUME",
                            sign_text,
                        )
                    self._pace_control_loop()
                    continue

                latch_state = getattr(self, "_mcu_stop_latched", False)
                if latch_state is True or latch_state is None:
                    if not self._set_mcu_stop_latched(False):
                        self._set_mode_runtime_fault(
                            "motion_gate_release",
                            True,
                            "Controller motion-gate release failed after a fresh lane/control cycle; motion remains inhibited.",
                        )
                        self._pace_control_loop()
                        continue
                self._set_mode_runtime_fault(
                    "motion_gate_release",
                    False,
                    "A fresh lane/control cycle renewed the MCU lease and released the motion gate.",
                )

                control_started = time.monotonic()
                if not self.control.release_motion():
                    stop_for_actuator_failure(self, config_race, "Motion release")
                    self._pace_control_loop()
                    continue
                if getattr(self, "obstacle_planner", None) is not None:
                    # Adaptive planner supplies the sole actuator target.
                    pass
                elif config_race.USE_PID:
                    control_ok = self.control.set_angle_by_error(
                        result["error"],
                        result["lane_type"],
                    )
                    if not control_ok:
                        stop_for_actuator_failure(self, config_race, "Steering")
                        # Diagnostic streaming must keep publishing frames even when
                        # an actuator command is unavailable or rejected (for example,
                        # the intentional --without-arduino Windows runtime).
                        self.handle_debug_stream(
                            result, frame, angle, "control unavailable", sign_text
                        )
                        self._pace_control_loop()
                        continue
                else:
                    control_ok = self.control.set_angle(result["steering_angle"])
                    if not control_ok:
                        stop_for_actuator_failure(self, config_race, "Steering")
                        # Diagnostic streaming must keep publishing frames even when
                        # an actuator command is unavailable or rejected (for example,
                        # the intentional --without-arduino Windows runtime).
                        self.handle_debug_stream(
                            result, frame, angle, "control unavailable", sign_text
                        )
                        self._pace_control_loop()
                        continue

                finish_state = getattr(self, "race_finish", None)
                if finish_state is not None and not getattr(self, "_race_timer_started", False):
                    finish_state.start(time.monotonic())
                    self._race_timer_started = True
                target_speed = (
                    finish_state.finish_speed
                    if finish_state is not None and finish_state.finishing
                    else getattr(config_race, "SPEED", SPEED)
                )
                target_speed = max(-lane_speed_limit, min(lane_speed_limit, target_speed))
                if getattr(self, "confidence_limiter", None) is not None:
                    target_speed, reason = self.confidence_limiter.limit(target_speed, confidence)
                    config_race.speed_decision = {"target": target_speed, "reason": reason}
                if getattr(self, "obstacle_planner", None) is not None:
                    if (not self.control.connection.connected or
                            not getattr(self.control, "_adaptive_mode_ready", False) or
                            getattr(self.control, "_connection_reestablished", False)):
                        self.odometry.mark_discontinuity("serial disconnect/reboot during active planner")
                        decision = self.obstacle_planner._safe("serial reconnect requires fresh initialization and new route decision")
                        self._trace_adaptive_obstacle_override(
                            decision["reason"], source="serial_reconnect"
                        )
                        self._latch_adaptive_obstacle_safe_stop(decision["reason"])
                        config_race.obstacle_diagnostics = {"state": decision["state"], "reason": decision["reason"]}
                        self.control._connection_reestablished = False
                        self._pace_control_loop()
                        continue
                    self._run_adaptive_obstacle_cycle(result, target_speed, confidence)
                    self.handle_debug_stream(result, frame, angle, status, sign_text)
                    if getattr(self, "metrics", None) is not None:
                        self.metrics.record_control((time.monotonic() - control_started) * 1000.0)
                    self._pace_control_loop()
                    continue
                self.handle_debug_stream(result, frame, angle, status, sign_text)
                motor_applied = self.control.set_pwm(target_speed)
                handle_motor_command_result(self, config_race, motor_applied)
                if getattr(self, "metrics", None) is not None:
                    self.metrics.record_control(
                        (time.monotonic() - control_started) * 1000.0
                    )
                self._pace_control_loop()

        except KeyboardInterrupt:
            # A keyboard interrupt is an operator-requested shutdown, not a
            # runtime fault. Keep normal shutdown quiet and deterministic.
            logger.info("Keyboard interrupt received; shutting down Race loop cleanly")

        except Exception as e:
            # Windows/Python can raise InterruptedError from multiprocessing
            # Event.wait() when Ctrl+C is delivered to the parent process. The
            # signal handler sets SHUTDOWN_EVENT, so treat that specific
            # interrupted wait as an orderly shutdown rather than a robot fault.
            if isinstance(e, InterruptedError) and self._shutdown_requested():
                logger.info(
                    "Shutdown requested while waiting for a shared-memory camera frame; "
                    "exiting Race loop cleanly"
                )
            else:
                self.runtime_exception = e
                if self.health is not None:
                    from utils.health import FaultSeverity
                    self.health.set_fault(
                        "robot_loop",
                        True,
                        severity=FaultSeverity.CRITICAL,
                        message=f"{type(e).__name__}: {e}",
                    )
                logger.exception("Unhandled robot loop exception")
        finally:
            # A fatal loop error must stop hardware control but keep the
            # dashboard alive so the health endpoint can report the fault.
            self.close(keep_dashboard=self.runtime_exception is not None)
            logger.info("exited")

    @_measure_stage("object")
    def handle_detect_object(self, frame):
        object_frame = crop_image(frame, 
                                    config_race.OBJ_TOP_ROI, 
                                    config_race.OBJ_BOTTOM_ROI, 
                                    config_race.OBJ_LEFT_ROI, 
                                    config_race.OBJ_RIGHT_ROI
        )
        try:
            detection_result = self._detect_object(object_frame)
            if detection_result is None:
                return
            detected = detection_result[1]
        except PerceptionFrameRejected as exc:
            logger.warning(
                "Object observation was discarded for this frame: %s", exc
            )
            return
        logger.debug("Object detector result: %s", detected)

    @_measure_stage("sign_consume")
    def handle_read_sign_or_tag(self, frame, debug_frame, force_check=False, phase_only=None):
        # A latched STOP keeps using the detector that originally found it,
        # even if the dashboard's marker-mode toggle changes during the hold.
        self.last_sign_observation_fresh = False
        self.last_sign_observation_at = None

        hold_active = getattr(getattr(self, "stop_hold", None), "active", False)
        hold_detector = getattr(self, "stop_hold_detector_kind", None)
        if force_check and hold_active:
            use_apriltag = hold_detector == "apriltag"
            use_sign = hold_detector == "sign"
        else:
            use_apriltag = bool(config_race.WITH_APRILTAG)
            use_sign = bool(config_race.WITH_SIGN)

        if phase_only == "start":
            use_sign = True
            use_apriltag = False

        if not (use_sign or use_apriltag):
            return None, False, debug_frame, None

        sign_tag_frame = crop_image(
            frame,
            config_race.ST_TOP_ROI,
            config_race.ST_BOTTOM_ROI,
            config_race.ST_LEFT_ROI,
            config_race.ST_RIGHT_ROI,
        )

        stop_seen = False
        coordinate = None
        tag_id = None
        detector_kind = None

        if use_apriltag:
            apriltag_started = time.monotonic()
            try:
                # The detector input is ST-ROI-cropped. Its debug canvas must be
                # cropped identically, otherwise its local marker coordinates
                # are drawn onto unrelated locations in the full camera frame.
                tag_debug_frame, tag_debug_bounds = crop_debug_frame_roi(
                    debug_frame,
                    frame,
                    config_race,
                    prefix="ST",
                )
                detected_tags, tag_debug_frame, largest_tag, _local_coordinate = (
                    self._detect_apriltag(sign_tag_frame, tag_debug_frame)
                )
                debug_frame = merge_debug_frame_roi(
                    debug_frame,
                    tag_debug_frame,
                    tag_debug_bounds,
                )
                source_left, source_top, _source_right, _source_bottom = roi_bounds(
                    frame.shape,
                    config_race,
                    prefix="ST",
                )
                translate_apriltag_detections(
                    detected_tags,
                    offset_x=source_left,
                    offset_y=source_top,
                )
                coordinate = (
                    largest_tag["coordinate"]
                    if largest_tag is not None else None
                )
            except PerceptionFrameRejected as exc:
                self._last_auxiliary_perception_error = exc
                self._last_apriltag_provenance = None
                return None, False, debug_frame, None
            self._clear_auxiliary_perception_fault()
            if getattr(self, "metrics", None) is not None:
                self.metrics.record_stage(
                    "apriltag",
                    (time.monotonic() - apriltag_started) * 1000.0,
                )
            # AprilTag detection is synchronous, so every captured frame is a
            # fresh presence/absence observation while STOP hold is active.
            self.last_sign_observation_fresh = True
            self.last_sign_observation_at = time.monotonic()

            if largest_tag is not None:
                tag_id = int(largest_tag["id"])
                # This is explicitly a last-seen field for Stream telemetry.
                # Update it for every current-frame marker, not only when one
                # arbitrary corner passes a crop-local Y threshold.
                self.last_tag = tag_id
                if tag_id == STOP:
                    stop_seen = True
                    detector_kind = "apriltag"

            self._trace_auxiliary_decision_consumed(
                "apriltag",
                getattr(self, "_last_apriltag_provenance", None),
                decision="tag_detected" if largest_tag is not None else "no_tag",
                details={
                    "tag_id": tag_id if isinstance(tag_id, int) and not isinstance(tag_id, bool) else None,
                    "stop_seen": bool(stop_seen),
                },
            )

        elif use_sign:
            if self.sign_detector is None:
                self._ensure_sign_detector()

            # This preference changes only SVM debug drawing. It never removes
            # rejected candidates from observations or changes STOP acceptance.
            sign_worker = getattr(self, "_sign_worker", None)
            debug_overlay_setter = getattr(
                sign_worker, "set_debug_overlay_options", None
            )
            if callable(debug_overlay_setter):
                ui_settings = getattr(config_race, "stream_ui_settings", {})
                frame_overlay = (
                    ui_settings.get("frame_overlay", {})
                    if isinstance(ui_settings, dict) else {}
                )
                debug_overlay_setter(
                    hide_rejected=frame_overlay.get("hide_reject_error", False) is True
                )

            multiprocess_signs = bool(
                getattr(config_race, "MULTIPROCESS_SIGN_DETECTOR", False)
            )
            # Keep cadence semantics identical for thread and process workers.
            # Process latest-frame replacement is backpressure, not a second-
            # based schedule and must not silently override this frame setting.
            if force_check:
                should_submit = True
            else:
                self.read_sign_counter += 1
                should_submit = (
                    self.read_sign_counter >= config_race.READ_SIGN_THRESHOLD
                )

            if should_submit:
                self.read_sign_counter = 0
                submit_options = {}
                detector_method = str(
                    getattr(config_race, "SIGN_DETECTOR_METHOD", "yolo")
                ).lower()
                if detector_method == "svm":
                    submit_options["svm_rejection_threshold"] = float(
                        getattr(config_race, "SVM_REJECTION_THRESHOLD", 1.0)
                    )
                else:
                    yolo_threshold = float(
                        getattr(config_race, "YOLO_CONFIDENCE_THRESHOLD", 0.2)
                    )
                    if phase_only in {"start", "monitor"}:
                        yolo_threshold = max(
                            yolo_threshold,
                            float(getattr(config_race, "RACE_STOP_CONFIDENCE_THRESHOLD", 0.2)),
                        )
                    submit_options["confidence_threshold"] = yolo_threshold
                if phase_only in {"start", "monitor"}:
                    submit_options["target_sign_types"] = (STOP_SIGN_CLASS_ID,)
                submit_frame = sign_tag_frame if multiprocess_signs else sign_tag_frame.copy()
                # Worker coordinates are relative to the ST ROI. Draw structured
                # detections on the current full-frame image after inference.
                submit_debug = None
                submit_started = time.monotonic()
                submit_options["frame_captured_at"] = getattr(
                    getattr(self, "camera", None), "last_capture_at", None
                )
                if getattr(self, "_perception_middleware", None) is not None:
                    submit_options["source_frame_key"] = self._current_camera_frame_key()
                self.sign_detector.submit(
                    submit_frame, submit_debug, **submit_options,
                )
                if getattr(self, "metrics", None) is not None:
                    self.metrics.record_stage(
                        "sign_submit", (time.monotonic() - submit_started) * 1000.0
                    )

            # Submission is throttled, but a completed result is consumed on
            # every loop iteration so READ_SIGN_THRESHOLD cannot delay STOP.
            # STOP monitoring must consume completed results even when
            # inference took longer than the normal age limit. StopSignHold
            # rejects clear frames captured before the hold began.
            result_max_age = (
                None
                if force_check and phase_only == "monitor"
                else getattr(config_race, "SIGN_RESULT_MAX_AGE", 0.75)
            )
            latest_sign = self.sign_detector.latest(max_age_s=result_max_age)
            if latest_sign is not None:
                ui_settings = getattr(config_race, "stream_ui_settings", {})
                frame_overlay = (
                    ui_settings.get("frame_overlay", {})
                    if isinstance(ui_settings, dict) else {}
                )
                draw_sign_result_overlay(
                    debug_frame,
                    frame,
                    latest_sign[1],
                    config_race,
                    hide_rejected=frame_overlay.get("hide_reject_error", False) is True,
                )
            if (
                latest_sign is not None
                and latest_sign[0] > self.last_sign_result_id
            ):
                self.last_sign_result_id = latest_sign[0]
                if getattr(self, "metrics", None) is not None and len(latest_sign) >= 4:
                    frame_captured_at = (
                        latest_sign[4]
                        if len(latest_sign) >= 5 and latest_sign[4] is not None
                        else latest_sign[2]
                    )
                    self.metrics.record_stage(
                        "sign_latency",
                        max(0.0, (latest_sign[3] - frame_captured_at) * 1000.0),
                    )
                    self.metrics.record_stage(
                        "sign_input_age",
                        max(0.0, (time.monotonic() - frame_captured_at) * 1000.0),
                    )
                sign_result = latest_sign[1]
                confidence = sign_result.get("confidence")
                detector_method = str(
                    getattr(config_race, "SIGN_DETECTOR_METHOD", "yolo")
                ).lower()
                if detector_method == "svm":
                    # SVM has no probability score. Its calibrated open-set
                    # envelope already decides whether this class is known.
                    try:
                        svm_sign_type = int(sign_result.get("sign_type", -1))
                    except (TypeError, ValueError, OverflowError):
                        svm_sign_type = -1
                    confidence_ok = bool(
                        sign_result.get("rejection_enabled") is True
                        and svm_sign_type > 0
                    )
                else:
                    threshold = max(
                        float(getattr(config_race, "YOLO_CONFIDENCE_THRESHOLD", 0.2)),
                        float(getattr(config_race, "RACE_STOP_CONFIDENCE_THRESHOLD", 0.2)),
                    )
                    confidence_ok = (
                        isinstance(confidence, (int, float))
                        and math.isfinite(float(confidence))
                        and float(confidence) >= threshold
                    )
                temporal_pending_stop = bool(
                    sign_result.get("temporal_pending_stop", False)
                )
                detection_accepted = accepts_sign_detection(
                    sign_result,
                    enabled=getattr(config_race, "SIGN_AREA_FILTER_ENABLED", False),
                    targets=getattr(config_race, "SIGN_AREA_FILTER_TARGETS", []),
                    minimum_area_px2=getattr(config_race, "SIGN_AREA_MIN_PX2", 0),
                ) and not temporal_pending_stop
                stop_candidate = (
                    normalize_sign_name(sign_result.get("text", "")) == "STOP"
                )
                filtered_stop_candidate = temporal_pending_stop or (
                    stop_candidate and (
                        not detection_accepted
                        or (
                            phase_only in {"start", "monitor"}
                            and not confidence_ok
                        )
                    )
                )
                if not filtered_stop_candidate and (
                    detection_accepted or (hold_active and phase_only != "start")
                ):
                    # A STOP candidate rejected by either the area filter or the
                    # phase confidence threshold is not proof that STOP is absent.
                    # Do not let an uncertain STOP count toward start-gate clearance
                    # or release an already active safety hold.
                    self.last_sign_observation_fresh = True
                    self.last_sign_observation_at = (
                        latest_sign[4]
                        if len(latest_sign) >= 5 and latest_sign[4] is not None
                        else latest_sign[2]
                    )

                if detection_accepted:
                    coordinate = translate_sign_coordinate(
                        sign_result.get("coordinate"),
                        frame.shape,
                        config_race,
                    )
                    sign_label = normalize_sign_name(sign_result.get("text", ""))
                    if phase_only in {"start", "monitor"}:
                        stop_seen = (
                            sign_label == "STOP"
                            and confidence_ok
                        )
                        if stop_seen:
                            tag_id = STOP
                            detector_kind = "sign"
                            self.last_tag = STOP
                        sign_label = ""
                    if phase_only not in {"start", "monitor"} and sign_label == "TURN LEFT":
                        tag_id = TURN_LEFT
                    elif phase_only not in {"start", "monitor"} and sign_label == "TURN RIGHT":
                        tag_id = TURN_RIGHT
                    elif phase_only not in {"start", "monitor"} and sign_label == "STRAIGHT":
                        tag_id = STRAIGHT
                    elif phase_only not in {"start", "monitor"} and sign_label == "STOP":
                        tag_id = STOP
                        stop_seen = True
                        detector_kind = "sign"

                    if tag_id is not None:
                        self.last_tag = tag_id

                self._trace_sign_decision_consumed(
                    latest_sign[0],
                    sign_result,
                    accepted=detection_accepted,
                    uncertain_stop_candidate=filtered_stop_candidate,
                    stop_seen=stop_seen,
                    tag_id=tag_id,
                    phase=phase_only,
                    confidence_ok=confidence_ok,
                )

        if phase_only in {None, "monitor"}:
            self._observe_stop_result(stop_seen, detector_kind=detector_kind)
        return tag_id, stop_seen, debug_frame, coordinate


    @_measure_stage("debug_stream")
    def close(self, keep_dashboard=False):
        self._stop_actuators_before_teardown()
        try:
            self._shutdown_perception_middleware()
        except Exception:
            logger.exception("Cleanup failed: perception middleware")

        if self.health is not None and not keep_dashboard:
            from utils.health import HealthState
            self.health.set_lifecycle(HealthState.SHUTTING_DOWN)

        cleanup = [
            ("camera release", self.camera.release),
            ("serial close", self.control.connection.close),
        ]
        for name, action in cleanup:
            try:
                outcome = action()
                if name == "stop" and outcome is not True:
                    logger.critical(
                        "Shutdown STOP was not acknowledged by firmware; "
                        "closing resources with the controller still inhibited."
                    )
            except Exception:
                logger.exception("Cleanup failed: %s", name)

        try:
            self._close_sign_detector()
        except Exception:
            logger.exception("Cleanup failed: sign detector")

        try:
            self.output.close()
        except Exception:
            logger.exception("Cleanup failed: output manager")

        if config_race.DEBUG:
            try:
                cv2.destroyAllWindows()
            except Exception:
                logger.exception("Cleanup failed: OpenCV windows")

        if not keep_dashboard and self.flask_thread and self.flask_thread.is_alive():
            try:
                stop_stream(config_race)
            except Exception:
                logger.exception("Failed to stop Flask stream")
            self.flask_thread.join(timeout=1.0)

        try:
            if getattr(config_race, 'arduino_connection', None) is self.control.connection:
                delattr(config_race, "arduino_connection")
        except Exception:
            logger.exception("Cleanup failed: serial state detach")


def start():
    try:
        robot = Robot()
    except BaseException:
        logger.exception("Robot runtime initialization failed; releasing partially initialized resources")
        _cleanup_failed_runtime_construction(config_race)
        raise
    robot.flask_thread = None

    if config_race.STREAM:
        robot.flask_thread = threading.Thread(
            target=start_stream,
            args=(config_race,),
            daemon=True,
            name="flask-stream",
        )
        robot.flask_thread.start()

    robot.run()

    # Fatal runtime exceptions stop the actuators and release camera/serial
    # resources, but keep the HTTP dashboard available for diagnosis. Do not
    # restart the motion loop automatically; the operator must review the fault.
    if (
        robot.runtime_exception is not None
        and robot.flask_thread is not None
        and robot.flask_thread.is_alive()
    ):
        logger.error(
            "Robot loop failed; actuators are stopped. Dashboard remains available "
            "for diagnosis. Press Ctrl+C to exit."
        )
        shutdown_event = getattr(config_race, "SHUTDOWN_EVENT", None)
        try:
            while robot.flask_thread.is_alive():
                if shutdown_event is not None and shutdown_event.wait(0.5):
                    break
                if shutdown_event is None:
                    time.sleep(0.5)
        finally:
            if robot.flask_thread.is_alive():
                try:
                    stop_stream(config_race)
                except Exception:
                    logger.exception("Failed to stop diagnostic dashboard")
                robot.flask_thread.join(timeout=1.0)
