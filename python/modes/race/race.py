import modes.race.config_race as config_race 

from utils.config_mode import set_race_mode
# set_race_mode()

from manager.output_manager import OutputManager
from vision.camera import Camera
from vision.race_vision_processing import VisionProcessor
from visualization.lane_debug_overlay import render_lane_debug_overlay, normalize_display_frame, resolve_visual_steering_angle, roi_color_bgr
from visualization.frame_telemetry import build_frame_telemetry
from vision.apriltag import ApriltagDetector
from vision.object_detector import ObjectDetector
from traffic_sign_detector.svm_detector import TrafficSignDetector as SVMTrafficSignDetector
from traffic_sign_detector.yolo_detector import TrafficSignDetector as YOLOTrafficSignDetector
from traffic_sign_detector.async_detector import AsyncSignDetector
from traffic_sign_detector.process_detector import ProcessSignDetector
from traffic_sign_detector.area_filter import (
    accepts_sign_detection,
    normalize_sign_name,
)
from traffic_sign_detector.stop_hold import StopSignHold
from traffic_sign_detector.race_start_gate import RaceStartGate, RaceFinishState
from train_sign_detector.labels import SIGN_LABELS
from controller import RobotController
from controller.odometry import EncoderOdometry
from controller.perception_confidence import PerceptionConfidenceEstimator, ConfidenceSpeedLimiter
from controller.physical_lane_policy import apply_physical_lane_policy, stop_for_actuator_failure
from controller.adaptive_obstacle import AdaptiveObstaclePlanner
from modes.race.config_race import (
    SPEED, SERVO_CENTER,
    TURN_LEFT, TURN_RIGHT, STRAIGHT, STOP)
from stream import publish_camera_frame_fallback, publish_debug_frame, publish_vision_debug, start_stream, stop_stream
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


class Robot:
    def __init__(self):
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
        
        if getattr(config_race, "ENCODER_MAP_ENABLED", False) or getattr(config_race, "ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED", False):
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
                raise RuntimeError("Selected firmware did not acknowledge encoder telemetry ODOM1")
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
                self.control.configure_lane_sequences(cmd_avoid_left, cmd_return_right,
                                                      persist=True, command_delay_s=0.4)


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
        if self.sign_detector is not None:
            return
        if bool(getattr(config_race, "MULTIPROCESS_SIGN_DETECTOR", False)):
            camera = getattr(self, "camera", None)
            frame_width = int(getattr(camera, "width", getattr(config_race, "CAM_WIDTH", 640)))
            frame_height = int(getattr(camera, "height", getattr(config_race, "CAM_HEIGHT", 480)))
            self.sign_detector = ProcessSignDetector(
                config_race.SIGN_DETECTOR_METHOD,
                intra_op_num_threads=getattr(
                    config_race, "MULTIPROCESS_SIGN_INTRA_OP_THREADS", 2
                ),
                max_frame_bytes=max(1, frame_width * frame_height * 3),
            )
        else:
            detector = (
                SVMTrafficSignDetector()
                if config_race.SIGN_DETECTOR_METHOD == "svm"
                else YOLOTrafficSignDetector()
            )
            self.sign_detector = AsyncSignDetector(detector)
        setattr(config_race, "sign_detector", self.sign_detector)

    def apply_marker_mode(self, mode):
        mode = str(mode).lower()
        with self._marker_lock:
            if mode == "sign":
                self._ensure_sign_detector()
            elif mode not in {"apriltag", "none"}:
                raise ValueError(f"unsupported marker mode: {mode}")
            config_race.WITH_SIGN = mode == "sign"
            config_race.WITH_APRILTAG = mode == "apriltag"
            if hasattr(config_race, "USE_SIGN"):
                config_race.USE_SIGN = config_race.WITH_SIGN

    def _sleep_interruptible(self, seconds):
        event = getattr(config_race, "SHUTDOWN_EVENT", None)
        seconds = max(0.0, float(seconds))
        if event is None:
            time.sleep(seconds)
            return False
        return bool(event.wait(seconds))

    def _pace_control_loop(self):
        period = max(0.001, float(getattr(config_race, "CONTROL_PERIOD", 0.01)))
        self._next_control_time += period
        delay = self._next_control_time - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        else:
            self._next_control_time = time.monotonic()

    @_measure_stage("rate_wait")
    def _wait_for_processing_slot(self):
        if not getattr(self, "processing_rate", None):
            self.processing_rate = ProcessingRateController(
                getattr(config_race, "TARGET_PROCESSING_FPS", DEFAULT_TARGET_FPS)
            )
            config_race.processing_rate_controller = self.processing_rate
        return self.processing_rate.wait_for_slot(
            getattr(config_race, "SHUTDOWN_EVENT", None)
        )

    def _set_mode_runtime_fault(self, name, active, message):
        """Log safety-fault transitions once and mirror them to the runtime health panel."""
        active = bool(active)
        state_attr = "_mode_runtime_fault_" + str(name)
        was_active = bool(getattr(self, state_attr, False))
        if active == was_active:
            return
        setattr(self, state_attr, active)
        health = getattr(self, "health", None)
        if active:
            logger.error("%s", message)
            if health is not None:
                from utils.health import FaultSeverity
                health.set_fault(
                    name, True, severity=FaultSeverity.CRITICAL, message=message
                )
        else:
            if health is not None:
                health.set_fault(name, False)
            logger.info("%s", message)

    def _latch_adaptive_obstacle_safe_stop(self, reason):
        """Latch planner uncertainty until the operator explicitly resumes."""
        reason = str(reason or "adaptive obstacle planner could not prove a safe path")
        config_race.RUN_LVL = "STOP"
        self._mcu_stop_latched = True
        self._set_mode_runtime_fault(
            "adaptive_obstacle_safe_stop",
            True,
            "Adaptive obstacle planner entered SAFE_STOP; operator acknowledgement is required. "
            + reason,
        )
        inhibit = getattr(self.control, "set_motion_inhibited", None)
        gate_ok = False
        if callable(inhibit):
            try:
                gate_ok = bool(inhibit(True, reason="adaptive_obstacle_safe_stop"))
            except Exception:
                logger.exception("Could not latch the adaptive-obstacle controller gate")
        try:
            stop_confirmed = bool(self.control.stop(reason=reason))
        except Exception:
            logger.exception("Adaptive-obstacle STOP command raised an exception")
            stop_confirmed = False
        if not gate_ok or not stop_confirmed:
            stop_for_actuator_failure(
                self, config_race, "Adaptive-obstacle SAFE_STOP"
            )
            return False
        return True

    def _run_inhibited_diagnostic_cycle(self, update_sign=True):
        """Refresh sensing/Stream while motion is gated; issue no actuator commands."""
        frame, frame_resized = self.camera.capture_frame(with_resize=True)
        self.camera.last_frame = frame
        if (
            not getattr(self.camera, "last_capture_valid", False)
            or frame is None
            or frame_resized is None
        ):
            return False
        if is_camera_frame_obscured(frame):
            self._handle_camera_obscured_frame(frame_resized)
            return True

        self._clear_camera_obscured_state()
        publish_camera_frame_fallback(config_race, frame)
        debug_frame = frame_resized.copy() if (config_race.STREAM or config_race.DEBUG) else None
        perception_started = time.monotonic()
        lane_started = time.monotonic()
        result = self.vision.detect(frame_resized, debug_frame)
        publish_vision_debug(config_race, result)
        self.fps.update()
        if getattr(self, "metrics", None) is not None:
            self.metrics.record_stage(
                "lane", (time.monotonic() - lane_started) * 1000.0
            )

        if getattr(self, "confidence_estimator", None) is not None:
            confidence_started = time.monotonic()
            confidence = self.confidence_estimator.evaluate(
                result,
                frame_valid=self.camera.last_capture_valid,
                frame_at=self.camera.last_capture_at,
                observation_token=getattr(
                    self.camera, "frame_sequence", self.camera.last_capture_at
                ),
            )
            if getattr(self, "metrics", None) is not None:
                self.metrics.record_stage(
                    "confidence", (time.monotonic() - confidence_started) * 1000.0
                )
            config_race.perception_confidence = confidence

        if getattr(self, "metrics", None) is not None:
            self.metrics.record_perception(
                (time.monotonic() - perception_started) * 1000.0,
                bool(result.get("perception_valid", False)),
            )

        sign_text = "None"
        if update_sign:
            sign_text, debug_frame = self._read_stop_sign_if_active(frame, debug_frame)
        stopped_for_sign = bool(
            getattr(self, "stop_hold", None) and self.stop_hold.active
        )
        if stopped_for_sign:
            self._keep_stop_hold()

        if config_race.STREAM or config_race.DEBUG:
            angle = result.get(
                "steering_angle",
                int(getattr(config_race, "SERVO_CENTER", SERVO_CENTER)),
            )
            self.handle_debug_stream(
                result,
                frame_resized,
                angle,
                "STOP HOLD" if stopped_for_sign else "motion inhibited — waiting for controller release",
                "STOP" if stopped_for_sign else sign_text,
            )
        return True

    def update_debug_frames(self, frame):
        publish_debug_frame(config_race, frame)

    def _observe_stop_result(self, stop_seen, detector_kind=None):
        """Update the mode-owned STOP state from a fresh detector observation."""
        if not hasattr(self, "stop_hold"):
            self.stop_hold = StopSignHold()

        if stop_seen:
            self.stop_last_seen = time.time()
            if detector_kind is not None:
                self.stop_hold_detector_kind = detector_kind

        was_active = self.stop_hold.active
        self.stop_hold.observe(
            stop_present=bool(stop_seen),
            fresh=bool(getattr(self, "last_sign_observation_fresh", False)),
            observation_time=getattr(self, "last_sign_observation_at", None),
            now=time.monotonic(),
        )

        if self.stop_hold.active and not was_active:
            self._last_stop_command_at = None
            self._last_stop_release_attempt_at = None
            self._set_mcu_stop_latched(
                True,
                force=True,
                send_command=True,
            )
        return self.stop_hold.active

    def _set_mcu_stop_latched(self, latched, force=False, send_command=True):
        """Gate Python motion and periodically transmit the ordinary STOP command."""
        latched = bool(latched)
        control = getattr(self, "control", None)
        if control is None:
            self._mcu_stop_latched = latched
            return True

        without_arduino = getattr(control, "without_arduino", False) is True
        connection = getattr(control, "connection", None)
        connected = without_arduino or bool(
            getattr(connection, "connected", False)
        )
        previous_connected = getattr(self, "_stop_connection_state", None)
        self._stop_connection_state = connected
        reconnected = connected and previous_connected is False
        now = time.monotonic()
        refresh_interval = max(
            0.05,
            float(
                getattr(
                    config_race, "STOP_COMMAND_REFRESH_INTERVAL", 0.25
                )
            ),
        )

        inhibit = getattr(control, "set_motion_inhibited", None)
        if latched:
            if callable(inhibit):
                try:
                    if not inhibit(True, reason="traffic_stop"):
                        return False
                except Exception:
                    logger.exception("Failed to enable the Python traffic STOP gate")
                    return False
            elif not without_arduino:
                logger.error("Controller does not support motion inhibition")
                return False

            was_latched = bool(getattr(self, "_mcu_stop_latched", False))
            self._mcu_stop_latched = True
            if without_arduino:
                return True
            if not send_command:
                return True

            due = (
                force
                or not was_latched
                or reconnected
                or self._last_stop_command_at is None
                or now - self._last_stop_command_at >= refresh_interval
            )
            if not due:
                return True

            # Throttle retries while disconnected, then force an immediate stop
            # after the connection returns.
            self._last_stop_command_at = now
            if not connected or not callable(getattr(control, "stop", None)):
                return False
            try:
                return bool(control.stop(reason="traffic_stop"))
            except Exception:
                logger.exception("Failed to transmit traffic STOP")
                return False

        if not getattr(self, "_mcu_stop_latched", False):
            return True
        if not without_arduino:
            if not connected:
                return False
            last_attempt = getattr(self, "_last_stop_release_attempt_at", None)
            if (
                not reconnected
                and last_attempt is not None
                and now - last_attempt < refresh_interval
            ):
                return False
            self._last_stop_release_attempt_at = now

        if callable(inhibit):
            try:
                success = bool(
                    inhibit(False, reason="traffic_sign_cleared")
                )
            except Exception:
                logger.exception("Failed to release the Python traffic STOP gate")
                success = False
        else:
            success = bool(without_arduino)

        if success:
            self._mcu_stop_latched = False
            self._last_stop_command_at = None
            self._last_stop_release_attempt_at = None
        return success

    def _keep_stop_hold(self):
        """Keep Python motion inhibited and refresh the ordinary MCU stop."""
        success = self._set_mcu_stop_latched(
            True,
            send_command=getattr(
                config_race, "SEND_TRAFFIC_STOP_COMMAND", False
            ),
        )
        return bool(success)

    def _release_stop_hold_if_ready(self):
        """Release after STOP has remained absent for the configured interval."""
        if not self.stop_hold.can_release(time.monotonic()):
            return False
        if not self._set_mcu_stop_latched(False):
            return False
        if not self.stop_hold.release(time.monotonic()):
            return False
        self.stop_hold_detector_kind = None
        return True

    def _handle_camera_obscured_frame(self, frame):
        """Hold motion and keep publishing frames while the camera view is nearly black."""
        first_frame = not bool(getattr(self, "_camera_obscured", False))
        self._camera_obscured = True
        if first_frame:
            logger.warning("Camera view is nearly black; holding motion until the image recovers")
            try:
                self._camera_obscured_stop_confirmed = bool(
                    self.control.stop(reason="camera_obscured")
                )
            except Exception:
                self._camera_obscured_stop_confirmed = False
                logger.exception("Could not stop motion after camera occlusion")
        elif not bool(getattr(self, "_camera_obscured_stop_confirmed", False)):
            try:
                self._camera_obscured_stop_confirmed = bool(self.control.stop())
            except Exception:
                logger.exception("Retrying the camera-occlusion stop command failed")

        if not bool(getattr(self, "_camera_obscured_stop_confirmed", False)):
            stop_for_actuator_failure(
                self, config_race, "Camera-occlusion safety STOP"
            )

        if config_race.STREAM or config_race.DEBUG:
            center = int(getattr(config_race, "SERVO_CENTER", SERVO_CENTER))
            angle = getattr(self.control, "last_angle", None)
            if angle is None:
                angle = center
            result = {
                "steering_angle": int(angle),
                "error": 0,
                "lane_type": "camera_obscured",
                "perception_valid": False,
                "crosswalk": False,
                "debug": {"combined": frame},
            }
            self.handle_debug_stream(result, frame, angle, "camera obscured; holding motion", "")

    def _clear_camera_obscured_state(self):
        if bool(getattr(self, "_camera_obscured", False)):
            self._camera_obscured = False
            self._camera_obscured_stop_confirmed = False
            logger.info("Camera image recovered from near-black state")

    def _run_stop_hold_cycle(self):
        """Check STOP on every camera frame while keeping Debug/Stream alive."""
        frame, frame_resized = self.camera.capture_frame(with_resize=True)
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


   
    def _shutdown_requested(self):
        event = getattr(config_race, "SHUTDOWN_EVENT", None)
        return bool(event is not None and event.is_set())

    def _set_race_inhibited(self, inhibited, reason):
        inhibit = getattr(self.control, "set_motion_inhibited", None)
        if not callable(inhibit):
            logger.error("Race start/finish requires controller motion inhibition")
            return False
        try:
            inhibited = bool(inhibited)
            without_arduino = bool(getattr(self.control, "without_arduino", False))
            has_connection_contract = hasattr(self.control, "connection")
            connection = getattr(self.control, "connection", None)
            # A real RobotController always exposes its serial connection. A
            # connectionless control adapter may still provide an authoritative
            # stop() result, but cannot claim a serial generation.
            connectionless_adapter = not has_connection_contract
            connected = (
                without_arduino
                or connectionless_adapter
                or bool(getattr(connection, "connected", False))
            )
            generation = getattr(connection, "connection_generation", None)

            # A STOP ACK is valid only for the connection generation on which
            # it was received. Reconnects invalidate the previous confirmation.
            if not inhibited:
                stop_confirmed = bool(getattr(self, "_race_stop_acknowledged", False))
                confirmed_generation = getattr(self, "_race_stop_connection_generation", None)
                generation_matches = (
                    connectionless_adapter and confirmed_generation is None
                ) or (
                    has_connection_contract and connected and confirmed_generation == generation
                )
                if not without_arduino and (
                    not stop_confirmed or not generation_matches
                ):
                    return False

            already_inhibited = bool(getattr(self.control, "motion_inhibited", False))
            prior_reason = getattr(self.control, "motion_inhibit_reason", None)
            if not inhibit(inhibited, reason=reason):
                return False

            if inhibited:
                stop_confirmed = bool(getattr(self, "_race_stop_acknowledged", False))
                confirmed_generation = getattr(self, "_race_stop_connection_generation", None)
                generation_matches = (
                    without_arduino
                    or (connectionless_adapter and confirmed_generation is None)
                    or (has_connection_contract and connected and confirmed_generation == generation)
                )
                stop_is_current = (
                    stop_confirmed
                    and generation_matches
                    and getattr(self, "_race_stop_reason", None) == reason
                )
                if not stop_is_current or not already_inhibited or prior_reason != reason:
                    if without_arduino:
                        stop_confirmed = True
                    elif connected:
                        stop_confirmed = bool(self.control.stop(reason=reason))
                    else:
                        stop_confirmed = False
                    self._race_stop_acknowledged = stop_confirmed
                    self._race_stop_connection_generation = generation if stop_confirmed else None
                    self._race_stop_reason = reason if stop_confirmed else None
                return bool(stop_confirmed)

            self._race_stop_acknowledged = False
            self._race_stop_connection_generation = None
            self._race_stop_reason = None
            return True
        except Exception:
            logger.exception("Failed to apply Race motion inhibition (%s)", reason)
            return False

    def _run_race_start_gate_cycle(self):
        stop_confirmed = self._set_race_inhibited(True, "race_start_gate")
        gate = self.race_start_gate

        # A gate may have reached its timing condition while an asynchronous
        # inference is still active. Keep motion inhibited until queued work is
        # discarded and any already-started inference has finished.
        if gate.released:
            if not stop_confirmed:
                self._set_mode_runtime_fault(
                    "motion_gate_release",
                    True,
                    "Race start-gate STOP is not confirmed by the current firmware connection; motion remains inhibited.",
                )
                if self._wait_for_processing_slot():
                    self._run_inhibited_diagnostic_cycle(update_sign=False)
                self._pace_control_loop()
                return
            detector = getattr(self, "sign_detector", None)
            if detector is not None:
                detector.pause()
                if not detector.wait_until_idle(timeout=0.02):
                    if self._wait_for_processing_slot():
                        self._run_inhibited_diagnostic_cycle(update_sign=False)
                    return
            if self._set_race_inhibited(False, "race_start_gate_cleared"):
                self._race_start_gate_motion_released = True
                self._set_mode_runtime_fault(
                    "motion_gate_release",
                    False,
                    "Race start gate released; diagnostic-only mode ended.",
                )
                self._pace_control_loop()
                return
            self._set_mode_runtime_fault(
                "motion_gate_release",
                True,
                "Race start-gate release failed; motion remains inhibited while sensing diagnostics continue.",
            )
            if self._wait_for_processing_slot():
                self._run_inhibited_diagnostic_cycle(update_sign=False)
            self._pace_control_loop()
            return

        frame, frame_resized = self.camera.capture_frame(with_resize=True)
        valid_frame = bool(
            getattr(self.camera, "last_capture_valid", False)
            and frame is not None and frame_resized is not None
        )
        stop_seen = False
        if valid_frame and is_camera_frame_obscured(frame):
            if bool(getattr(config_race, "STREAM", False)):
                publish_debug_frame(config_race, frame_resized)
            observation_id = getattr(self, "last_sign_result_id", None)
            observation_at = getattr(self, "last_sign_observation_at", None)
            gate.observe(
                result_id=observation_id,
                stop_present=False,
                observation_at=observation_at,
                now=time.monotonic(),
                valid=False,
            )
            self._pace_control_loop()
            return
        if valid_frame:
            _, stop_seen, _, _ = self.handle_read_sign_or_tag(
                frame, None, force_check=True, phase_only="start"
            )
        observation_id = getattr(self, "last_sign_result_id", None)
        observation_at = getattr(self, "last_sign_observation_at", None)
        gate.observe(
            result_id=observation_id,
            stop_present=stop_seen,
            observation_at=observation_at,
            now=time.monotonic(),
            valid=bool(valid_frame and self.last_sign_observation_fresh),
        )
        if gate.released:
            detector = getattr(self, "sign_detector", None)
            if detector is not None:
                detector.pause()
                if not detector.wait_until_idle(timeout=0.02):
                    self._pace_control_loop()
                    return
            if self._set_race_inhibited(False, "race_start_gate_cleared"):
                self._race_start_gate_motion_released = True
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
            if self.health is not None:
                from utils.health import HealthState
                self.health.set_lifecycle(HealthState.RUNNING)

            if getattr(self, "race_start_gate", None) is not None:
                self._set_race_inhibited(True, "race_start_gate")

            while not self._shutdown_requested():
                self.fps.loop_update()
                self.fps.maybe_log_performance()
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
                        frame, frame_resized = self.camera.capture_frame(with_resize=True)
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

                # Do not enter normal steering/speed branches until the Python
                # controller gate has released successfully.
                latch_state = getattr(self, "_mcu_stop_latched", False)
                if latch_state is True or latch_state is None:
                    if not self._set_mcu_stop_latched(False):
                        self._set_mode_runtime_fault(
                            "motion_gate_release",
                            True,
                            "Controller motion-gate release failed; motion remains inhibited while sensing diagnostics continue.",
                        )
                        if not self._wait_for_processing_slot():
                            break
                        self._run_inhibited_diagnostic_cycle(update_sign=True)
                        continue
                self._set_mode_runtime_fault(
                    "motion_gate_release",
                    False,
                    "Controller motion gate released; diagnostic-only mode ended.",
                )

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
            
                frame, frame_resized = self.camera.capture_frame(with_resize=True)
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
                result = self.vision.detect(frame_resized, debug_frame)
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

                if self.odometry is not None:
                    # Encoder mapping is independent of adaptive obstacle mode.
                    # Consume extended records from the overlapping telemetry tail;
                    # EncoderOdometry deduplicates by monotonic receive timestamp.
                    for sample in self.control.encoder_telemetry(limit=8):
                        if sample.get("extended"):
                            self.odometry.ingest(
                                sample, received_at=sample["received_at"]
                            )

                lane_missing = self._hold_last_steering_if_lane_missing(result)
                lane_speed_limit, lane_state = apply_physical_lane_policy(
                    self, config_race, result, getattr(config_race, "SPEED", SPEED)
                )
                if lane_state == "SAFE_STOP":
                    if getattr(self, "obstacle_planner", None) is not None:
                        decision = self.obstacle_planner._safe("lane perception unavailable")
                        self._latch_adaptive_obstacle_safe_stop(decision["reason"])
                    elif not self.control.stop(reason="perception_safety_stop"):
                        stop_for_actuator_failure(
                            self, config_race, "Perception safety STOP"
                        )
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

                angle = result.get("steering_angle")
                
                status = "running"

                if config_race.DETECT_OBJECT:
                    self.handle_detect_object(frame)

                if config_race.AUTO_UPDATE_KP:
                    self.control.update_kp(result["kp"])
                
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
                if not self.control.set_speed(target_speed):
                    stop_for_actuator_failure(self, config_race, "Motor")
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
        detected = self.object_detector.detect(object_frame)[1]
        logger.debug("Object detector result: %s", detected)

    def _lane_fraction_under_camera(self, lane_segments_px, frame_shape):
        """Estimate where the camera/vehicle center lies inside visible lane pixels."""
        if frame_shape is None:
            return None
        height, width = frame_shape[:2]
        # Race Hough segments are extracted inside the bottom 20% ROI.
        lookahead_y = min(height - 1, max(1, int(height * 0.90)))
        bounds = self.object_detector.lane_bounds_at_y(
            lane_segments_px, frame_shape, lookahead_y
        )
        if bounds is None:
            return None
        left_bound, right_bound = bounds
        span = right_bound - left_bound
        if span <= 1:
            return None
        fraction = ((width / 2.0) - left_bound) / span
        return fraction if math.isfinite(fraction) else None

    def _path_servo_for_fraction(
        self, lane_segments_px, frame_shape, target_fraction, lookahead_cm
    ):
        """Use calibrated bicycle geometry to steer toward a lane-relative target."""
        if self.odometry is None or not self.odometry.calibrated or frame_shape is None:
            return None
        current_fraction = self._lane_fraction_under_camera(lane_segments_px, frame_shape)
        if current_fraction is None or not 0.0 < float(target_fraction) < 1.0:
            return None
        wheelbase = self.odometry.wheelbase_cm
        road_min = self.odometry.road_angle_min_deg
        road_max = self.odometry.road_angle_max_deg
        if (
            wheelbase is None or wheelbase <= 0
            or road_min is None or road_max is None
            or not float(road_min) < 0 < float(road_max)
        ):
            return None
        lane_width_cm = float(config_race.OBSTACLE_LANE_WIDTH_CM)
        lateral_cm = (float(target_fraction) - current_fraction) * lane_width_cm
        lookahead = max(
            float(config_race.OBSTACLE_STOP_DISTANCE_CM) + self.obstacle_planner.clearance_cm,
            float(lookahead_cm),
            float(wheelbase) * 2.0,
        )
        wheel_angle_deg = math.degrees(math.atan2(
            2.0 * float(wheelbase) * lateral_cm,
            lookahead * lookahead + lateral_cm * lateral_cm,
        ))
        wheel_angle_deg = max(float(road_min), min(float(road_max), wheel_angle_deg))
        ratio = (wheel_angle_deg - float(road_min)) / (float(road_max) - float(road_min))
        servo = self.control.min_servo_angle + ratio * (
            self.control.max_servo_angle - self.control.min_servo_angle
        )
        return int(round(max(
            self.control.min_servo_angle,
            min(self.control.max_servo_angle, servo),
        )))

    def _run_adaptive_obstacle_cycle(self, result, configured_speed, confidence):
        """Collect distinct camera/sensor evidence and apply one planner-owned target."""
        # ACK/status lines can interleave with ODOM1; select the newest parsed
        # extended record rather than treating a non-status line as bad sonar data.
        records = [
            sample for sample in self.control.encoder_telemetry(limit=20)
            if sample.get("extended")
        ]
        record = records[-1] if records else {}
        connection = self.control.connection
        front = record.get("right_ultrasonic_dist") if record.get("front_valid") else None
        front_age = record.get("front_age_ms", 1_000_000) / 1000.0
        if record.get("received_at") is not None:
            front_age += max(0.0, time.monotonic() - record["received_at"])

        frame = getattr(self.camera, "last_frame", None)
        now = time.monotonic()
        frame_captured_at = getattr(self.camera, "last_capture_at", None)
        camera_fresh = bool(
            getattr(self.camera, "last_capture_valid", False)
            and isinstance(frame_captured_at, (int, float))
            and not isinstance(frame_captured_at, bool)
            and math.isfinite(float(frame_captured_at))
            and 0.0 <= now - float(frame_captured_at) <= 0.25
        )
        lane_segments = list(result.get("lane_segments_px") or [])
        if frame is None:
            source_width = source_height = 1.0
        else:
            source_width = float(result.get("frame_width_px") or frame.shape[1])
            source_height = float(result.get("frame_height_px") or frame.shape[0])
            scale_x = frame.shape[1] / max(1.0, source_width)
            scale_y = frame.shape[0] / max(1.0, source_height)
            lane_segments = [
                [float(x1) * scale_x, float(y1) * scale_y,
                 float(x2) * scale_x, float(y2) * scale_y]
                for x1, y1, x2, y2 in lane_segments
            ]

        observed_boundaries = result.get("observed_lane_boundaries", 0)
        observed_pair = (
            isinstance(observed_boundaries, int)
            and not isinstance(observed_boundaries, bool)
            and observed_boundaries >= 2
        )
        lane_bounds_ok = bool(
            frame is not None and result.get("lane_type") == "both"
            and result.get("perception_valid") and observed_pair
            and self.object_detector.lane_bounds_at_y(
                lane_segments, frame.shape,
                max(1, int(frame.shape[0] * 0.90)),
            ) is not None
        )
        current_fraction = (
            self._lane_fraction_under_camera(lane_segments, frame.shape)
            if frame is not None and lane_bounds_ok else None
        )
        obstacle = None
        lane_relation = None
        relation = None
        passage_options = {}

        if frame is not None and camera_fresh:
            cropped = crop_image(
                frame, config_race.OBJ_TOP_ROI, config_race.OBJ_BOTTOM_ROI,
                config_race.OBJ_LEFT_ROI, config_race.OBJ_RIGHT_ROI,
            )
            _detected_by_global_area, _percent, mask = self.object_detector.detect(cropped)
            obstacle = self.object_detector.localize(cropped, mask)
            if obstacle is not None:
                # localize() returns ROI-local pixels. Translate to raw-frame pixels.
                obstacle["bbox_px"][0] += int(config_race.OBJ_LEFT_ROI * frame.shape[1])
                obstacle["bbox_px"][1] += int(config_race.OBJ_TOP_ROI * frame.shape[0])
                obstacle["centroid_px"][0] += int(config_race.OBJ_LEFT_ROI * frame.shape[1])
                obstacle["centroid_px"][1] += int(config_race.OBJ_TOP_ROI * frame.shape[0])
                lane_relation = self.object_detector.relates_to_lane(
                    obstacle, lane_segments, frame.shape
                )
                component_ratio = float(obstacle.get("area_px", 0.0)) / max(
                    1.0, float(frame.shape[0] * frame.shape[1])
                )
                object_confirmable = bool(
                    obstacle.get("valid") and component_ratio >= 0.002
                    and float(obstacle.get("quality", 0.0)) >= 0.10
                )
                if (
                    object_confirmable and lane_relation.get("valid")
                    and lane_relation.get("relation") == "inside_lane"
                ):
                    fraction = float(lane_relation["image_fraction_across_lane"])
                    relation = "left" if fraction < 0.40 else (
                        "right" if fraction > 0.60 else "center"
                    )
                    passage_options = self.object_detector.passage_options(
                        obstacle, lane_segments, frame.shape,
                        config_race.OBSTACLE_LANE_WIDTH_CM,
                        config_race.OBSTACLE_ROBOT_WIDTH_CM,
                        config_race.OBSTACLE_CLEARANCE_CM,
                    )
                elif lane_relation.get("valid") and lane_relation.get("relation") == "outside_lane":
                    relation = "outside_path"

        lane_servo = result.get("steering_angle", self.control.servo_center)
        snapshot = self.odometry.snapshot() if self.odometry is not None else {"valid": False}
        path_servo = {}
        lookahead_cm = (
            float(front) if isinstance(front, (int, float)) and front > 0
            else float(config_race.OBSTACLE_TRIGGER_DISTANCE_CM)
        )
        for side, option in passage_options.items():
            angle = self._path_servo_for_fraction(
                lane_segments, frame.shape, float(option["target_fraction"]), lookahead_cm
            ) if frame is not None else None
            if angle is not None:
                path_servo[side] = angle

        target_fraction = self.obstacle_planner.target_fraction
        selected_side = self.obstacle_planner.selected_side
        if target_fraction is not None and lane_bounds_ok and frame is not None:
            angle = self._path_servo_for_fraction(
                lane_segments, frame.shape, target_fraction, lookahead_cm
            )
            if selected_side and angle is not None:
                path_servo[selected_side] = angle
        if lane_bounds_ok and frame is not None:
            return_angle = self._path_servo_for_fraction(
                lane_segments, frame.shape, 0.5, lookahead_cm
            )
            if return_angle is not None:
                path_servo["return"] = return_angle

        pass_path_acquired = bool(
            current_fraction is not None and target_fraction is not None
            and abs(current_fraction - target_fraction) <= 0.10
        )
        original_lane_reacquired = bool(
            current_fraction is not None and abs(current_fraction - 0.5) <= 0.10
        )
        obstacle_detected_in_lane = bool(
            obstacle and obstacle.get("valid") and frame is not None
            and float(obstacle.get("area_px", 0.0)) / max(
                1.0, float(frame.shape[0] * frame.shape[1])
            ) >= 0.002
            and lane_relation and lane_relation.get("valid")
            and lane_relation.get("relation") == "inside_lane"
        )
        observation = {
            "front_right_cm": front,
            "front_age_s": front_age,
            "front_sample_sequence": record.get("front_sequence"),
            "orange_obstacle_detected": obstacle_detected_in_lane,
            "obstacle_lane_relation": relation,
            "camera_fresh": camera_fresh,
            "camera_geometry_valid": lane_bounds_ok,
            "frame_token": (
                getattr(self.camera, "frame_sequence", None)
                if camera_fresh else None
            ),
            "passage_options": passage_options,
            "path_servo": path_servo,
            "steering_calibrated": bool(self.odometry is not None and self.odometry.calibrated),
            "odometry_valid": bool(snapshot.get("valid")),
            "odometry_discontinuity": not bool(snapshot.get("valid")),
            "travel_cm": snapshot.get("travel_cm"),
            "pass_path_acquired": pass_path_acquired,
            "original_lane_reacquired": original_lane_reacquired,
            "lane_servo": lane_servo,
            "servo_center": self.control.servo_center,
            "configured_speed": configured_speed,
            "slow_speed": min(abs(configured_speed), 70),
            "connection_lost": not connection.connected,
        }
        decision = self.obstacle_planner.update(observation)
        config_race.obstacle_diagnostics = {
            "state": decision["state"],
            "reason": decision["reason"],
            "selected_side": decision.get("selected_side"),
            "target_fraction": decision.get("target_fraction"),
            "orange_component": obstacle,
            "front_sensor_cm": front,
            "front_sample_age_s": front_age,
            "camera_lane_relation": lane_relation,
            "passage_options": passage_options,
            "current_lane_fraction": current_fraction,
            "rear_left_sensor_used_for_forward_clearance": False,
            "odometry": snapshot,
            "confidence": confidence,
        }

        if decision["state"] == "SAFE_STOP":
            self._latch_adaptive_obstacle_safe_stop(decision["reason"])
            return
        steering = max(
            self.control.min_servo_angle,
            min(self.control.max_servo_angle, decision["steering"]),
        )
        if not self.control.set_angle(steering):
            decision = self.obstacle_planner._safe("steering target was not acknowledged")
            stop_for_actuator_failure(self, config_race, "Steering")
            config_race.obstacle_diagnostics.update(
                {"state": decision["state"], "reason": decision["reason"]}
            )
            return
        if not self.control.set_speed(decision["speed"]):
            stop_for_actuator_failure(self, config_race, "Motor")
            decision = self.obstacle_planner._safe("motor target was not acknowledged")
            config_race.obstacle_diagnostics.update(
                {"state": decision["state"], "reason": decision["reason"]}
            )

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
            _, debug_frame, largest_tag, coordinate = self.apriltag_detector.detect(
                sign_tag_frame,
                debug_frame,
            )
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
                tag_id = largest_tag["id"]
                if tag_id == STOP:
                    # STOP must not be hidden by the old y-coordinate gate.
                    stop_seen = True
                    detector_kind = "apriltag"
                    self.last_tag = tag_id
                elif largest_tag["corners"][1][1] > 180:
                    self.last_tag = tag_id

        elif use_sign:
            if self.sign_detector is None:
                self._ensure_sign_detector()

            multiprocess_signs = bool(
                getattr(config_race, "MULTIPROCESS_SIGN_DETECTOR", False)
            )
            should_submit = bool(force_check or multiprocess_signs)
            if force_check or multiprocess_signs:
                # The process worker replaces a queued frame with the newest
                # one, so this mode does not need READ_SIGN_THRESHOLD throttling.
                self.read_sign_counter = 0
            else:
                self.read_sign_counter += 1
                should_submit = (
                    self.read_sign_counter >= config_race.READ_SIGN_THRESHOLD
                )

            if should_submit:
                self.read_sign_counter = 0
                submit_options = {}
                if phase_only in {"start", "monitor"}:
                    submit_options["confidence_threshold"] = float(
                        getattr(config_race, "RACE_STOP_CONFIDENCE_THRESHOLD", 0.2)
                    )
                    submit_options["target_sign_types"] = (STOP_SIGN_CLASS_ID,)
                submit_frame = sign_tag_frame if multiprocess_signs else sign_tag_frame.copy()
                submit_debug = (
                    None if multiprocess_signs
                    else debug_frame.copy() if debug_frame is not None else None
                )
                submit_started = time.monotonic()
                submit_options["frame_captured_at"] = getattr(
                    getattr(self, "camera", None), "last_capture_at", None
                )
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
                debug_frame = sign_result.get("debug_frame", debug_frame)
                confidence = sign_result.get("confidence")
                threshold = float(getattr(
                    config_race, "RACE_STOP_CONFIDENCE_THRESHOLD", 0.2
                ))
                confidence_ok = (
                    isinstance(confidence, (int, float))
                    and math.isfinite(float(confidence))
                    and float(confidence) >= threshold
                )
                detection_accepted = accepts_sign_detection(
                    sign_result,
                    enabled=getattr(config_race, "SIGN_AREA_FILTER_ENABLED", False),
                    targets=getattr(config_race, "SIGN_AREA_FILTER_TARGETS", []),
                    minimum_area_px2=getattr(config_race, "SIGN_AREA_MIN_PX2", 0),
                )
                filtered_stop_candidate = (
                    normalize_sign_name(sign_result.get("text", "")) == "STOP"
                    and not detection_accepted
                )
                if not filtered_stop_candidate and (
                    detection_accepted or (hold_active and phase_only != "start")
                ):
                    # A rejected STOP candidate is not proof that STOP is absent.
                    # Do not let a tiny/filtered STOP count toward hold clearance.
                    self.last_sign_observation_fresh = True
                    self.last_sign_observation_at = (
                        latest_sign[4]
                        if len(latest_sign) >= 5 and latest_sign[4] is not None
                        else latest_sign[2]
                    )

                if detection_accepted:
                    coordinate = sign_result.get("coordinate")
                    if getattr(self.sign_detector, "multiprocess", False):
                        _draw_process_sign_overlay(
                            debug_frame, frame, coordinate, sign_result.get("text", ""),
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

        if phase_only in {None, "monitor"}:
            self._observe_stop_result(stop_seen, detector_kind=detector_kind)
        return tag_id, stop_seen, debug_frame, coordinate


    @_measure_stage("debug_stream")
    def handle_debug_stream(self, result, frame, angle, status, sign_text):
        if not (config_race.DEBUG or config_race.STREAM):
            return
        frame = normalize_display_frame(frame, config_race)
        debug = result.get("debug")
        if not isinstance(debug, dict):
            debug = {}
            result["debug"] = debug
        if config_race.STREAM:
            diagnostics = []
            confidence = getattr(config_race, "perception_confidence", None)
            if confidence:
                diagnostics.append(f"Confidence:{confidence['score']:.2f} {confidence['name']}")
            obstacle = getattr(config_race, "obstacle_diagnostics", None)
            if obstacle:
                diagnostics.append(f"Obstacle:{obstacle['state']} {obstacle['reason']}")
            debug["runtime_diagnostics"] = diagnostics
        source_frame = debug.get("combined")
        if source_frame is None:
            source_frame = frame
        else:
            source_frame = normalize_display_frame(source_frame, config_race)
        controller_angle = getattr(getattr(self, "control", None), "last_angle", None)
        visual_angle = resolve_visual_steering_angle(
            config_race, controller_angle, angle
        )
        if source_frame is not None:
            try:
                rendered = render_lane_debug_overlay(
                    source_frame, debug.get("draw_data"), config_race, visual_angle
                )
                debug["combined"] = rendered if rendered is not None else source_frame
                if getattr(self, "_lane_overlay_error_active", False):
                    self._lane_overlay_error_active = False
                    logger.info("Race lane debug overlay recovered")
            except Exception:
                debug["combined"] = source_frame
                if not getattr(self, "_lane_overlay_error_active", False):
                    logger.exception(
                        "Race lane debug overlay failed; continuing with the clean camera frame"
                    )
                self._lane_overlay_error_active = True
        if config_race.DEBUG:
            debug = result.get("debug") or {}
            if debug.get("combined") is not None:
                cv2.imshow("combined", debug["combined"])
            if frame is not None:
                cv2.imshow("frame", frame)
            
        if config_race.STREAM:
            
            debug = result.get("debug") or {}
            source_frame = debug.get("combined")
            if source_frame is None:
                source_frame = frame
            if source_frame is None:
                return
            display_frame = source_frame.copy()
            selected_angle = visual_angle
            angle_text = (
                f"{selected_angle:.1f}"
                if isinstance(selected_angle, (int, float, np.number))
                else "N/A"
            )
            vision_angle_text = (
                f"{angle:.1f}"
                if isinstance(angle, (int, float, np.number))
                else "N/A"
            )
            real_angle = controller_angle
            real_angle_text = (
                f"{real_angle:.1f}"
                if isinstance(real_angle, (int, float, np.number))
                else "N/A"
            )
            angle_details = (
                f"Angle:{angle_text}, RealAngle:{real_angle_text}"
                if bool(getattr(config_race, "OLD_METHOD", False))
                else f"Angle:{angle_text}, VisionAngle:{vision_angle_text}"
            )
            texts = build_frame_telemetry(
                config_race,
                instant_fps=getattr(self.fps, "instant_fps", None),
                real_fps=getattr(self.fps, "second_fps", None),
                status=status,
                applied_angle=controller_angle,
                vision_angle=angle,
                crosswalk=result.get("crosswalk"),
                sign=sign_text,
                last_tag=getattr(self, "last_tag", None),
                error=result.get("error"),
                lane_type=result.get("lane_type"),
                speed=getattr(getattr(self, "control", None), "current_speed", None),
                confidence=getattr(config_race, "perception_confidence", None),
                obstacle=getattr(config_race, "obstacle_diagnostics", None),
            )

            font = cv2.FONT_HERSHEY_SIMPLEX
            scale = 0.3
            thickness = 1
            line_height = 15 
            org_x = 10
            org_y_start = 20 

            for i, text in enumerate(texts):
                y_pos = org_y_start + (i * line_height)
                
                (text_width, text_height), baseline = cv2.getTextSize(text, font, scale, thickness)
                pad = 4
                x1, y1 = org_x - pad, y_pos - text_height - pad
                x2, y2 = org_x + text_width + pad, y_pos + baseline + pad
                
                roi = display_frame[max(0, y1):y2, max(0, x1):x2]
                if roi.size > 0:
                    roi_blur = cv2.GaussianBlur(roi, (15, 15), 0)
                    roi_white = cv2.addWeighted(roi_blur, 0.3, 255*np.ones_like(roi_blur, dtype=np.uint8), 0.7, 0)
                    display_frame[max(0, y1):y2, max(0, x1):x2] = roi_white

                cv2.putText(display_frame, text, (org_x, y_pos), font, scale, (0, 0, 0), thickness)

            self.update_debug_frames(display_frame)

            if getattr(config_race, "TAKE_PICTURE", False):
                try:
                    self.output.save_image(display_frame)
                except Exception as e:
                    logger.error(f"save_image failed: {e}")
                config_race.TAKE_PICTURE = False

            if getattr(config_race, "RECORD_VIDEO", False):
                if not self.output.is_recording():
                    try:
                        self.output.start_recording(display_frame.shape, fps=VIDEO_FPS, codec=VIDEO_CODEC)
                    except Exception as e:
                        logger.error(f"start_recording failed: {e}")
                self.output.write_frame(display_frame)
            else:
                if self.output.is_recording():
                    try:
                        self.output.stop_recording()
                    except Exception as e:
                        logger.error(f"stop_recording failed: {e}")

    def close(self, keep_dashboard=False):
        if self.health is not None and not keep_dashboard:
            from utils.health import HealthState
            self.health.set_lifecycle(HealthState.SHUTTING_DOWN)

        cleanup = [
            # Firmware STOP also commands the calibrated servo center. A second
            # servo command after STOP is intentionally rejected by the motion
            # release latch, so do not queue a misleading no-op here.
            ("stop", self.control.stop),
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

        if self.sign_detector is not None:
            try:
                self.sign_detector.close()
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
