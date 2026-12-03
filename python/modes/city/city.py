import modes.city.config_city as config_city 

from utils.config_mode import set_city_mode
# set_city_mode()
from manager.output_manager import OutputManager
from vision.camera import Camera
from vision.city_vision_processing import VisionProcessor
from vision.blsf_lane import create_blsf_lane_detector
from visualization.lane_debug_overlay import render_lane_debug_overlay, normalize_display_frame, resolve_visual_steering_angle, roi_color_bgr
from visualization.frame_telemetry import build_frame_telemetry
from vision.apriltag import ApriltagDetector
from vision.object_detector import ObjectDetector
from vision.traffic_light import TrafficLightDetector, GreenConfirmationWindow
from traffic_sign_detector.svm_detector import TrafficSignDetector as SVMTrafficSignDetector
from traffic_sign_detector.yolo_detector import TrafficSignDetector as YOLOTrafficSignDetector
from traffic_sign_detector.async_detector import AsyncSignDetector
from traffic_sign_detector.process_detector import ProcessSignDetector
from traffic_sign_detector.area_filter import (
    accepts_sign_detection,
    normalize_sign_name,
)
from traffic_sign_detector.stop_hold import StopSignHold
from controller import RobotController
from controller.perception_confidence import PerceptionConfidenceEstimator, ConfidenceSpeedLimiter
from controller.physical_lane_policy import apply_physical_lane_policy, stop_for_actuator_failure
from modes.city.config_city import (
    SPEED, SERVO_CENTER,
    TURN_LEFT, TURN_RIGHT, STRAIGHT, STOP)
from stream import publish_camera_frame_fallback, publish_debug_frame, publish_vision_debug, start_stream, stop_stream
from vision.frame_health import is_camera_frame_obscured
import logging
import cv2
import numpy as np
import time
import threading
import queue
from functools import wraps
from utils.fps import FPS
from utils.processing_rate import ProcessingRateController, DEFAULT_TARGET_FPS
from utils.roi_manager import crop_image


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

# keep defaults (config_city can override)
OUTPUT_DIR = getattr(config_city, "OUTPUT_DIR", "output")
VIDEO_FPS = getattr(config_city, "VIDEO_FPS", 20)
VIDEO_CODEC = getattr(config_city, "VIDEO_CODEC", "mp4v")

if not hasattr(config_city, "debug_frames_list") or not isinstance(config_city.debug_frames_list, list):
    config_city.debug_frames_list = [None, None]

config_city.DEBUG = False


class Robot:
    def __init__(self):
        self.metrics = getattr(config_city, "runtime_metrics", None)
        self.health = getattr(config_city, "health_monitor", None)
        self.camera = Camera(config=config_city)
        self.control = RobotController(config=config_city)
        config_city.arduino_connection = self.control.connection
        config_city.robot_controller = self.control
        if getattr(config_city, "ENCODER_MAP_ENABLED", False):
            from controller.odometry import EncoderOdometry
            self.odometry = EncoderOdometry(
                config_city.ENCODER_PULSE_DISTANCE_CM,
                wheelbase_cm=config_city.ENCODER_WHEELBASE_CM,
                servo_center=self.control.servo_center,
                servo_min=self.control.min_servo_angle,
                servo_max=self.control.max_servo_angle,
                road_angle_min_deg=config_city.ENCODER_ROAD_ANGLE_MIN_DEG,
                road_angle_max_deg=config_city.ENCODER_ROAD_ANGLE_MAX_DEG,
            )
            if not self.control.request_encoder_telemetry():
                raise RuntimeError("Selected firmware did not acknowledge encoder telemetry ODOM1")
            self.control._encoder_telemetry_ready = True
            config_city.encoder_odometry = self.odometry
        else:
            self.odometry = None
        self.flask_thread = None
        self.runtime_exception = None
        self._next_control_time = time.monotonic()
        self.processing_rate = ProcessingRateController(
            getattr(config_city, "TARGET_PROCESSING_FPS", DEFAULT_TARGET_FPS)
        )
        config_city.processing_rate_controller = self.processing_rate
        if getattr(config_city, "CONFIDENCE_AWARE_ENABLED", False):
            self.confidence_estimator = PerceptionConfidenceEstimator()
            self.confidence_limiter = ConfidenceSpeedLimiter(
                config_city.CONFIDENCE_SLOW_THRESHOLD,
                config_city.CONFIDENCE_STOP_THRESHOLD,
            )
        else:
            self.confidence_estimator = self.confidence_limiter = None

        # SET-based lane configuration is independent of the optional handshake.
        if not getattr(config_city, "WITHOUT_ARDUINO", False):
            self.control.configure_lane_sequences(
                config_city.OBSTACLE_LANE_LEFT_SEQUENCE,
                config_city.OBSTACLE_LANE_RIGHT_SEQUENCE,
                persist=False,
                command_delay_s=0.4,
            )

        lane_detector = getattr(config_city, "CITY_LANE_DETECTOR", "default")

        if lane_detector == "blsf-beta":
            # BETA: experimental classical BLSF lane detector.
            # Existing City lane detection remains the default.
            self.vision = create_blsf_lane_detector(config_city)
        elif lane_detector == "default":
            self.vision = VisionProcessor()
        else:
            raise ValueError(
                "Unsupported CITY_LANE_DETECTOR: "
                f"{lane_detector!r}. Expected 'default' or 'blsf-beta'."
            )

        config_city.vision_processor = self.vision
        logger.info("City lane detector selected: %s", lane_detector)
        self.apriltag_detector = ApriltagDetector(config=config_city)
        self.crosswalk_time_start = 0
        self.crosswalk_last_seen = 0
        self._crosswalk_last_stop_command_at = None
        self._crosswalk_stop_pending = False
        self._crosswalk_hardcode_sent = False
        self._crosswalk_hardcode_sent_at = None
        self._crosswalk_hardcode_observed_active = False
        self._crosswalk_hardcode_failed = False
        self._crosswalk_hardcode_failure_reason = None
        self._crosswalk_hardcode_route_tag = None
        self._crosswalk_hardcode_route_name = None
        self._crosswalk_last_telemetry_at = 0.0
        self.traffic_light_detector = None
        self.traffic_light_window = None
        self._traffic_light_status = ""
        self._traffic_light_last_state = None
        if getattr(config_city, "TRAFFIC_LIGHTS_ENABLED", False):
            self.traffic_light_detector = TrafficLightDetector(config_city)
            self.traffic_light_window = GreenConfirmationWindow(getattr(config_city,"TL_CONFIRMATION_WINDOW",10),getattr(config_city,"TL_CONFIRMATION_GREEN_REQUIRED",8))
        self.last_tag = None
        self.stop_last_seen = None
        self.read_sign_counter = 0
        self.last_sign_result_id = 0
        self.stop_hold = StopSignHold()
        self.stop_hold_detector_kind = None
        self.last_sign_observation_fresh = False
        self.last_sign_observation_at = None
        self._last_stop_command_at = None
        self._last_stop_release_attempt_at = None
        # This records Python's controller gate, not a confirmed MCU latch.
        self._mcu_stop_latched = False
        self._stop_connection_state = None
        self._marker_lock = threading.RLock()
        self.sign_detector = None
        if config_city.WITH_SIGN:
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
        setattr(config_city, "sign_detector", self.sign_detector)
        config_city.apply_marker_mode = self.apply_marker_mode
        # OutputManager instance 
        self.output = OutputManager(config_module=config_city, output_dir=OUTPUT_DIR)
        self.fps = FPS(config=config_city)
        self.object_detector = ObjectDetector()

        if self.health is not None:
            from utils.health import HealthState
            self.health.set_lifecycle(HealthState.READY)

        # Stream rendering must never hold up the perception/control loop.
        # A one-item queue intentionally drops stale previews in favor of the
        # newest frame while the dashboard renderer catches up.
        self._stream_render_queue = queue.Queue(maxsize=1)
        self._stream_render_stop = threading.Event()
        self._stream_render_thread = None
        self._stream_render_next_at = 0.0
        if config_city.STREAM and not config_city.DEBUG:
            self._stream_render_thread = threading.Thread(
                target=self._stream_render_loop,
                name="city-stream-render",
                daemon=True,
            )
            self._stream_render_thread.start()

        config_city.runtime_robot = self

    def _ensure_sign_detector(self):
        if self.sign_detector is not None:
            return
        if bool(getattr(config_city, "MULTIPROCESS_SIGN_DETECTOR", False)):
            camera = getattr(self, "camera", None)
            frame_width = int(getattr(camera, "width", getattr(config_city, "CAM_WIDTH", 640)))
            frame_height = int(getattr(camera, "height", getattr(config_city, "CAM_HEIGHT", 480)))
            self.sign_detector = ProcessSignDetector(
                config_city.SIGN_DETECTOR_METHOD,
                intra_op_num_threads=getattr(
                    config_city, "MULTIPROCESS_SIGN_INTRA_OP_THREADS", 2
                ),
                max_frame_bytes=max(1, frame_width * frame_height * 3),
            )
        else:
            detector = (
                SVMTrafficSignDetector()
                if config_city.SIGN_DETECTOR_METHOD == "svm"
                else YOLOTrafficSignDetector()
            )
            self.sign_detector = AsyncSignDetector(detector)
        setattr(config_city, "sign_detector", self.sign_detector)

    def apply_marker_mode(self, mode):
        mode = str(mode).lower()
        with self._marker_lock:
            if mode == "sign":
                self._ensure_sign_detector()
            elif mode not in {"apriltag", "none"}:
                raise ValueError(f"unsupported marker mode: {mode}")
            config_city.WITH_SIGN = mode == "sign"
            config_city.WITH_APRILTAG = mode == "apriltag"
            if hasattr(config_city, "USE_SIGN"):
                config_city.USE_SIGN = config_city.WITH_SIGN

    def _sleep_interruptible(self, seconds):
        event = getattr(config_city, "SHUTDOWN_EVENT", None)
        seconds = max(0.0, float(seconds))
        if event is None:
            time.sleep(seconds)
            return False
        return bool(event.wait(seconds))

    def _pace_control_loop(self):
        period = max(0.001, float(getattr(config_city, "CONTROL_PERIOD", 0.01)))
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
                getattr(config_city, "TARGET_PROCESSING_FPS", DEFAULT_TARGET_FPS)
            )
            config_city.processing_rate_controller = self.processing_rate
        return self.processing_rate.wait_for_slot(
            getattr(config_city, "SHUTDOWN_EVENT", None)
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
        publish_camera_frame_fallback(config_city, frame)
        debug_frame = frame_resized.copy() if (config_city.STREAM or config_city.DEBUG) else None
        perception_started = time.monotonic()
        lane_started = time.monotonic()
        result = self.vision.detect(frame_resized, debug_frame)
        publish_vision_debug(config_city, result)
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
            config_city.perception_confidence = confidence

        if getattr(self, "metrics", None) is not None:
            self.metrics.record_perception(
                (time.monotonic() - perception_started) * 1000.0,
                bool(result.get("perception_valid", False)),
            )

        sign_text = ""
        if update_sign and (config_city.WITH_SIGN or config_city.WITH_APRILTAG):
            sign_text, _, debug_frame, _ = self.handle_read_sign_or_tag(
                frame, debug_frame
            )
        stopped_for_sign = bool(
            getattr(self, "stop_hold", None) and self.stop_hold.active
        )
        if stopped_for_sign:
            self._keep_stop_hold()

        if config_city.STREAM or config_city.DEBUG:
            angle = result.get(
                "steering_angle",
                int(getattr(config_city, "SERVO_CENTER", SERVO_CENTER)),
            )
            self.handle_debug_stream(
                result,
                frame_resized,
                angle,
                result.get("crosswalk", False),
                "STOP HOLD" if stopped_for_sign else "motion inhibited — waiting for controller release",
                "STOP" if stopped_for_sign else sign_text,
            )
        return True

    def update_debug_frames(self, frame):
        publish_debug_frame(config_city, frame)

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
                getattr(config_city, "STOP_COMMAND_REFRESH_INTERVAL", 0.25)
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
                config_city, "SEND_TRAFFIC_STOP_COMMAND", False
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
                self, config_city, "Camera-occlusion safety STOP"
            )

        if config_city.STREAM or config_city.DEBUG:
            center = int(getattr(config_city, "SERVO_CENTER", SERVO_CENTER))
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
            self.handle_debug_stream(result, frame, angle, False, "camera obscured; holding motion", "")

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
        publish_camera_frame_fallback(config_city, frame)
        debug_frame = frame.copy() if (config_city.STREAM or config_city.DEBUG) else None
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

        if config_city.STREAM or config_city.DEBUG:
            status = "STOP HOLD" if still_holding else "STOP CLEARED - resuming next frame"
            result = {
                "steering_angle": int(getattr(config_city, "SERVO_CENTER", SERVO_CENTER)),
                "error": 0,
                "lane_type": "stop_hold" if still_holding else "stop_cleared",
                "perception_valid": True,
                "crosswalk": False,
                "debug": {"combined": debug_frame if debug_frame is not None else frame_resized},
            }
            self.handle_debug_stream(
                result,
                frame_resized,
                int(getattr(config_city, "SERVO_CENTER", SERVO_CENTER)),
                False,
                status,
                "STOP" if still_holding else "STOP CLEARED",
            )

        self._pace_control_loop()


    def _begin_crosswalk_stop(self):
        """Start the pedestrian hold only after Arduino accepted STOP."""
        if getattr(self, "crosswalk_time_start", 0):
            self._crosswalk_stop_pending = False
            return True
        self._crosswalk_stop_pending = True
        if not self.control.stop():
            return False

        now = time.monotonic()
        self._crosswalk_stop_pending = False
        self.crosswalk_time_start = now
        self.crosswalk_last_seen = now
        self._crosswalk_last_stop_command_at = now
        self._crosswalk_hardcode_sent = False
        self._crosswalk_hardcode_sent_at = None
        self._crosswalk_hardcode_observed_active = False
        self._crosswalk_hardcode_failed = False
        self._crosswalk_hardcode_failure_reason = None
        self._crosswalk_hardcode_route_tag = None
        self._crosswalk_hardcode_route_name = None
        self._crosswalk_last_telemetry_at = now
        self.control.record_event(
            "crosswalk_stop_started",
            {
                "planned_duration_s": float(getattr(config_city, "CROSSWALK_SLEEP", 3.0)),
                "last_tag": self.last_tag,
                "stop_confirmed_by_firmware_ack": True,
            },
        )
        logger.info(
            "City crosswalk detected; STOP command sent, holding for %.1f seconds",
            float(getattr(config_city, "CROSSWALK_SLEEP", 3.0)),
        )
        return True

    def _maintain_crosswalk_stop(self):
        """Refresh the stop command at a bounded rate while waiting or faulted."""
        now = time.monotonic()
        interval = max(
            0.05,
            float(getattr(config_city, "STOP_COMMAND_REFRESH_INTERVAL", 0.25)),
        )
        last_sent = getattr(self, "_crosswalk_last_stop_command_at", None)
        if last_sent is not None and now - last_sent < interval:
            return True
        if not self.control.stop():
            return False
        self._crosswalk_last_stop_command_at = now
        return True

    def _fail_crosswalk_hardcode(self, reason):
        """Latch a failed/unknown maneuver in STOP instead of resuming blindly."""
        reason = str(reason)
        already_failed = bool(getattr(self, "_crosswalk_hardcode_failed", False))
        self._crosswalk_hardcode_failed = True
        self._crosswalk_hardcode_failure_reason = reason
        if not already_failed:
            logger.error("City crosswalk hardcode failed; robot remains stopped: %s", reason)
            self.control.record_event(
                "crosswalk_maneuver_failed",
                {
                    "tag": getattr(self, "_crosswalk_hardcode_route_tag", None),
                    "route": getattr(self, "_crosswalk_hardcode_route_name", None),
                    "reason": reason,
                },
            )
        self._set_mode_runtime_fault(
            "crosswalk_hardcode",
            True,
            "Crosswalk maneuver completion could not be confirmed; robot remains in STOP. "
            + reason,
        )

    @staticmethod
    def _crosswalk_route_for_tag(tag):
        if tag == TURN_LEFT:
            return (
                "left",
                config_city.CITY_CROSSWALK_TURN_LEFT_SEQUENCE,
                "crosswalk_turn_left",
            )
        if tag == TURN_RIGHT:
            return (
                "right",
                config_city.CITY_CROSSWALK_TURN_RIGHT_SEQUENCE,
                "crosswalk_turn_right",
            )
        return (
            "straight",
            config_city.CITY_CROSSWALK_STRAIGHT_SEQUENCE,
            "crosswalk_straight" if tag == STRAIGHT else "crosswalk_straight_fallback",
        )

    def _finish_crosswalk_hardcode(self, now):
        """Confirm a final stop, then release the crosswalk state to lane control."""
        if not self.control.stop():
            self._crosswalk_last_stop_command_at = None
            self._fail_crosswalk_hardcode(
                "Arduino completed the pulse sequence but the final STOP was not acknowledged."
            )
            return False

        route_tag = getattr(self, "_crosswalk_hardcode_route_tag", None)
        route_name = getattr(self, "_crosswalk_hardcode_route_name", "unknown")
        self.control.record_event(
            "crosswalk_maneuver_completed",
            {"tag": route_tag, "route": route_name},
        )
        logger.info(
            "City crosswalk hardcode completed: route=%s tag=%s",
            route_name,
            route_tag,
        )
        self.crosswalk_time_start = 0
        self.crosswalk_last_seen = now
        self._crosswalk_last_stop_command_at = now
        self._crosswalk_hardcode_sent = False
        self._crosswalk_hardcode_sent_at = None
        self._crosswalk_hardcode_observed_active = False
        self._crosswalk_hardcode_failed = False
        self._crosswalk_hardcode_failure_reason = None
        self._crosswalk_hardcode_route_tag = None
        self._crosswalk_hardcode_route_name = None
        self._crosswalk_last_telemetry_at = now
        self._set_mode_runtime_fault(
            "crosswalk_hardcode",
            False,
            "Crosswalk hardcode completion confirmed; returning to lane following.",
        )
        return True

    def _poll_crosswalk_hardcode(self, now):
        """Observe the MCU pulse-busy bit; never infer completion from elapsed time."""
        if getattr(self, "_crosswalk_hardcode_failed", False):
            return False

        sent_at = getattr(self, "_crosswalk_hardcode_sent_at", None)
        connection = getattr(self.control, "connection", None)
        if (not getattr(connection, "connected", False) or
                getattr(connection, "connection_generation", None) !=
                getattr(self, "_crosswalk_connection_generation", None)):
            self._fail_crosswalk_hardcode("Serial connection changed during the pulse sequence.")
            return False
        telemetry_records = getattr(connection, "telemetry_records", None)
        if sent_at is None or not callable(telemetry_records):
            self._fail_crosswalk_hardcode(
                "Arduino status telemetry is unavailable, so pulse completion is unknown."
            )
            return False

        try:
            records = telemetry_records(limit=100)
        except Exception as exc:
            self._fail_crosswalk_hardcode(
                f"Could not read Arduino status telemetry ({type(exc).__name__}: {exc})."
            )
            return False

        last_at = float(getattr(self, "_crosswalk_last_telemetry_at", sent_at))
        saw_active = bool(getattr(self, "_crosswalk_hardcode_observed_active", False))
        completed = False
        for record in records:
            if not isinstance(record, dict):
                continue
            received_at = record.get("received_at")
            if received_at is None:
                continue
            try:
                received_at = float(received_at)
            except (TypeError, ValueError, OverflowError):
                continue
            if received_at <= max(last_at, sent_at):
                continue
            line = str(record.get("line", ""))
            if line in {"HOST_WATCHDOG_STOP", "PULSE_STARTUP_FAULT", "PULSE_PROGRESS_FAULT",
                        "FRONT_SENSOR_INVALID_STOP", "ADAPTIVE EMERGENCY STOP",
                        "ADAPTIVE FRONT SENSOR INVALID STOP"}:
                self._fail_crosswalk_hardcode("Firmware reported " + line)
                return False
            status = self.control.parse_status_line(line)
            if status is None:
                continue
            last_at = max(last_at, received_at)
            if status.get("doing_hardcode"):
                saw_active = True
            elif saw_active:
                completed = True
                break

        self._crosswalk_last_telemetry_at = last_at
        self._crosswalk_hardcode_observed_active = saw_active
        if completed:
            return self._finish_crosswalk_hardcode(now)

        elapsed = max(0.0, now - sent_at)
        start_timeout = max(
            0.5,
            float(getattr(config_city, "CROSSWALK_HARDCODE_START_TIMEOUT", 3.0)),
        )
        total_timeout = max(
            start_timeout + 1.0,
            float(getattr(config_city, "CROSSWALK_HARDCODE_TIMEOUT", 90.0)),
        )
        if not saw_active and elapsed >= start_timeout:
            self._fail_crosswalk_hardcode(
                "Firmware did not report an active pulse sequence after the command was sent."
            )
        elif elapsed >= total_timeout:
            self._fail_crosswalk_hardcode(
                f"Firmware did not report pulse completion within {total_timeout:.0f} seconds."
            )
        return False

    def check_crosswalk(self, frame=None):
        """Hold for the configured dwell, run the last-seen direction chain, then confirm MCU completion."""
        now = time.monotonic()
        if not getattr(self, "crosswalk_time_start", 0):
            return False

        if getattr(self, "_crosswalk_hardcode_sent", False):
            return self._poll_crosswalk_hardcode(now)
        if getattr(self, "_crosswalk_hardcode_failed", False):
            return False

        elapsed = max(0.0, now - self.crosswalk_time_start)
        duration = max(0.0, float(getattr(config_city, "CROSSWALK_SLEEP", 3.0)))
        enabled = bool(getattr(config_city, "TRAFFIC_LIGHTS_ENABLED", False))
        permitted = False
        if enabled:
            wait = bool(getattr(config_city, "TRAFFIC_LIGHT_WAIT_BEFORE_CHECK", False))
            if wait and elapsed < duration:
                self._traffic_light_status = f"Waiting before check ({elapsed:.1f}/{duration:.1f}s)"
            elif frame is None or not getattr(self.camera, "last_capture_valid", False):
                self._traffic_light_status = "UNKNOWN camera frame; holding"
            else:
                traffic_started = time.monotonic()
                try:
                    color, _ = self.traffic_light_detector.detect(frame)
                except Exception:
                    logger.exception("Traffic-light detector failed; holding")
                    color = None
                finally:
                    if getattr(self, "metrics", None) is not None:
                        self.metrics.record_stage(
                            "traffic_light",
                            (time.monotonic() - traffic_started) * 1000.0,
                        )
                token = getattr(self.camera, "last_capture_at", None)
                if token is None:
                    token = id(frame)
                permitted = self.traffic_light_window.observe(color, token)
                if color == "RED":
                    self._traffic_light_status = "RED detected; holding"
                elif color != "GREEN":
                    self._traffic_light_status = "UNKNOWN/ambiguous; holding"
                elif permitted:
                    self._traffic_light_status = "GREEN confirmed; crossing permitted"
                else:
                    self._traffic_light_status = (
                        f"GREEN confirmation: {self.traffic_light_window.green_count}/"
                        f"{self.traffic_light_window.window_size}"
                    )
            if self._traffic_light_status != self._traffic_light_last_state:
                logger.info("City traffic-light gate: %s", self._traffic_light_status)
                self._traffic_light_last_state = self._traffic_light_status
            if (
                permitted
                and self._traffic_light_status == "GREEN confirmed; crossing permitted"
            ):
                self.control.record_event(
                    "traffic_light_green_confirmed",
                    {
                        "green_count": self.traffic_light_window.green_count,
                        "window_size": self.traffic_light_window.window_size,
                    },
                )

        # A green light grants permission but never bypasses the configured dwell.
        can_cross = elapsed >= duration and (permitted if enabled else True)
        if not can_cross or self._shutdown_requested():
            return False

        # Freeze the most recently observed direction before sending the chain.
        route_tag = self.last_tag
        route_name, sequence, event_name = self._crosswalk_route_for_tag(route_tag)
        if enabled and self.traffic_light_window is not None:
            self.control.record_event(
                "traffic_light_crossing_released",
                {"tag": route_tag},
            )
            self.traffic_light_window.reset()

        if route_tag == TURN_RIGHT:
            self.control.signal_right()
        elif route_tag == TURN_LEFT:
            self.control.signal_left()

        self._crosswalk_hardcode_route_tag = route_tag
        self._crosswalk_hardcode_route_name = route_name
        self.control.record_event(
            "crosswalk_maneuver_started",
            {"tag": route_tag, "route": route_name, "hold_elapsed_s": round(elapsed, 3)},
        )
        self._crosswalk_connection_generation = getattr(self.control.connection, "connection_generation", None)
        if not self.control.release_motion():
            self._fail_crosswalk_hardcode("Firmware did not confirm motion release.")
            return False
        if not self.control.forward_pulse(
            sequence,
            event=event_name,
            metadata={"tag": route_tag, "route": route_name, "source": "crosswalk"},
        ):
            self._fail_crosswalk_hardcode(
                f"Arduino rejected the {route_name} crosswalk pulse-chain write."
            )
            return False

        sent_at = time.monotonic()
        self._crosswalk_hardcode_sent = True
        self._crosswalk_hardcode_sent_at = sent_at
        self._crosswalk_hardcode_observed_active = False
        self._crosswalk_last_telemetry_at = sent_at
        logger.info(
            "City crosswalk dwell complete (%.1fs); sent frozen %s route from latest tag %s",
            elapsed,
            route_name,
            route_tag,
        )
        return False

    def _shutdown_requested(self):
        event = getattr(config_city, "SHUTDOWN_EVENT", None)
        return bool(event is not None and event.is_set())

    def _log_lane_detection_state(self, lane_missing, held_angle=None):
        """Log lane loss/recovery without writing a message for every camera frame."""
        lane_missing = bool(lane_missing)
        now = time.monotonic()
        previous = getattr(self, "_lane_missing_state", None)
        last_log_at = getattr(self, "_last_lane_state_log_at", None)
        elapsed = (
            float("inf")
            if last_log_at is None
            else max(0.0, now - last_log_at)
        )

        # Report the first loss immediately, then rate-limit state changes and
        # emit a low-frequency reminder only while lane detection stays lost.
        if lane_missing:
            should_log = (
                last_log_at is None
                or (previous is not True and elapsed >= 1.0)
                or (previous is True and elapsed >= 5.0)
            )
            if should_log:
                logger.debug(
                    "City lane markings not detected; holding steering angle %s",
                    held_angle,
                )
        else:
            should_log = previous is True and elapsed >= 1.0
            if should_log:
                logger.debug("City lane markings detected again")

        if should_log:
            self._last_lane_state_log_at = now
        self._lane_missing_state = lane_missing

    def run(self):
        logger.info("starting")
        self.fps.start()
        try:
            if self.health is not None:
                from utils.health import HealthState
                self.health.set_lifecycle(HealthState.RUNNING)

            while not self._shutdown_requested():
                self.fps.loop_update()
                self.fps.maybe_log_performance()
                if self.stop_hold.active:
                    # STOP-sign holds supersede traffic-light permission; discard
                    # any prior green history so it cannot release this crossing.
                    if self.traffic_light_window is not None:
                        self.traffic_light_window.reset()
                    self._run_stop_hold_cycle()
                    continue

                if config_city.RUN_LVL == "STOP":
                    # Operator-selected STOP uses the same mode-owned MCU latch.
                    self._set_mcu_stop_latched(True)

                    if config_city.STREAM or config_city.DEBUG:
                        frame, frame_resized = self.camera.capture_frame(with_resize=True)
                        if self.camera.last_capture_valid and frame_resized is not None:
                            # Match Vision output dimensions so frame text and guides keep a stable scale.
                            result = {
                                "steering_angle": int(getattr(config_city, "SERVO_CENTER", SERVO_CENTER)),
                                "error": 0,
                                "lane_type": "stopped",
                                "perception_valid": True,
                                "debug": {"combined": frame_resized},
                            }
                            publish_vision_debug(config_city, result)
                            self.handle_debug_stream(
                                result, frame_resized, int(getattr(config_city, "SERVO_CENTER", SERVO_CENTER)), False, "stopped", ""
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

                if config_city.SHOW_FPS:
                    self.fps.print_every_second(
                        self.fps.instant_fps,
                        "|",
                        self.fps.second_fps,
                        "|",
                        self.fps.avg_fps,
                    )

                if config_city.DEBUG:
                    cv2.waitKey(1)

                # Keep perception and its resulting steering/speed decision in
                # the same cycle. Stop-hold and operator-stop paths above are
                # deliberately serviced without this limiter.
                if not self._wait_for_processing_slot():
                    break
                angle=int(getattr(config_city, "SERVO_CENTER", SERVO_CENTER))
                crosswalk = False
                confidence = None
                
                if self.crosswalk_time_start == 0:
                    frame, frame_resized = self.camera.capture_frame(with_resize=True)
                    self.camera.last_frame = frame
                    if not self.camera.last_capture_valid or frame_resized is None:
                        if getattr(self, "_physical_lane_policy", None) is not None:
                            self._physical_lane_policy.reset()
                        if not self.control.stop(reason="camera_frame_invalid"):
                            stop_for_actuator_failure(
                                self, config_city, "Invalid-camera-frame STOP"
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
                    publish_camera_frame_fallback(config_city, frame)
                    if config_city.STREAM or config_city.DEBUG:
                        debug_frame = frame.copy()
                    else:
                        debug_frame = None
                    
                    perception_started = time.monotonic()
                    lane_started = time.monotonic()
                    result = self.vision.detect(frame_resized, debug_frame)
                    publish_vision_debug(config_city, result)
                    self.fps.update()
                    if getattr(self, "metrics", None) is not None:
                        self.metrics.record_stage(
                            "lane", (time.monotonic() - lane_started) * 1000.0
                        )
                    if getattr(self, "odometry", None) is not None:
                        # The telemetry API returns a rolling tail, so loops overlap.
                        # Only feed ODOM1 records; EncoderOdometry also rejects replayed
                        # and out-of-order receive timestamps.
                        for sample in self.control.encoder_telemetry(limit=8):
                            if sample.get("extended"):
                                self.odometry.ingest(
                                    sample, received_at=sample["received_at"]
                                )
                    confidence = None
                    if getattr(self, "confidence_estimator", None) is not None:
                        confidence_started = time.monotonic()
                        confidence = self.confidence_estimator.evaluate(
                            result,
                            frame_valid=self.camera.last_capture_valid,
                            frame_at=self.camera.last_capture_at,
                            observation_token=self.camera.last_capture_at,
                        )
                        if getattr(self, "metrics", None) is not None:
                            self.metrics.record_stage(
                                "confidence",
                                (time.monotonic() - confidence_started) * 1000.0,
                            )
                        config_city.perception_confidence = confidence
                    if getattr(self, "metrics", None) is not None:
                        self.metrics.record_perception(
                            (time.monotonic() - perception_started) * 1000.0,
                            bool(result.get("perception_valid", False)),
                        )

                    sign_text = ""
                    if config_city.WITH_SIGN or config_city.WITH_APRILTAG:
                        sign_text, _, debug_frame, _ = self.handle_read_sign_or_tag(
                            frame,
                            debug_frame,
                        )
                    if self.stop_hold.active:
                        self.handle_debug_stream(
                            result,
                            frame,
                            result.get("steering_angle", getattr(config_city, "SERVO_CENTER", SERVO_CENTER)),
                            result.get("crosswalk", False),
                            "STOP HOLD",
                            sign_text,
                        )
                        self._keep_stop_hold()
                        self._pace_control_loop()
                        continue

                    # A failed initial STOP is latched. A one-frame crosswalk
                    # flicker must never allow lane-following to resume.
                    if getattr(self, "_crosswalk_stop_pending", False):
                        if self._begin_crosswalk_stop():
                            self._set_mode_runtime_fault(
                                "crosswalk_stop_command", False,
                                "Crosswalk STOP command recovered; beginning the pedestrian hold.",
                            )
                        else:
                            self._set_mode_runtime_fault(
                                "crosswalk_stop_command", True,
                                "Crosswalk STOP is still unconfirmed; motion remains blocked.",
                            )
                        self.handle_debug_stream(
                            result, frame,
                            int(getattr(config_city, "SERVO_CENTER", SERVO_CENTER)),
                            result.get("crosswalk", False),
                            "CROSSWALK STOP PENDING",
                            sign_text,
                        )
                        self._pace_control_loop()
                        continue

                    lane_missing = result.get("lane_type") == "none"
                    lane_speed_limit, lane_state = apply_physical_lane_policy(
                        self, config_city, result, getattr(config_city, "SPEED", SPEED)
                    )
                    if lane_state == "SAFE_STOP":
                        if not self.control.stop(reason="perception_safety_stop"):
                            stop_for_actuator_failure(
                                self, config_city, "Perception safety STOP"
                            )
                        if config_city.STREAM or config_city.DEBUG:
                            self.handle_debug_stream(
                                result,
                                frame,
                                result.get("steering_angle", getattr(config_city, "SERVO_CENTER", SERVO_CENTER)),
                                result.get("crosswalk", False),
                                "perception unavailable",
                                "",
                            )
                        self._pace_control_loop()
                        continue

                    if lane_missing:
                        held_angle = self.control.last_angle
                        if held_angle is None:
                            held_angle = self.control.current_angle
                        if held_angle is None:
                            held_angle = int(getattr(config_city, "SERVO_CENTER", SERVO_CENTER))
                        result["steering_angle"] = int(held_angle)
                        self._log_lane_detection_state(True, held_angle)
                    else:
                        self._log_lane_detection_state(False)

                    angle = result.get("steering_angle")
                    crosswalk = result.get("crosswalk", False)

                    status = "STOP HOLD" if self.stop_hold.active else "running"
                    if self.stop_hold.active:
                        self.handle_debug_stream(
                            result,
                            frame,
                            angle,
                            crosswalk,
                            status,
                            sign_text,
                        )
                        self._keep_stop_hold()
                        self._pace_control_loop()
                        continue

                    if config_city.DETECT_OBJECT:
                        self.handle_detect_object(frame)
                    
                else:
                    hardcode_in_progress = bool(
                        getattr(self, "_crosswalk_hardcode_sent", False)
                        and not getattr(self, "_crosswalk_hardcode_failed", False)
                    )
                    if not hardcode_in_progress:
                        if not self._maintain_crosswalk_stop():
                            self._set_mode_runtime_fault(
                                "crosswalk_stop_command", True,
                                "Crosswalk STOP command failed; crossing remains blocked while sensing diagnostics continue.",
                            )
                            self._run_inhibited_diagnostic_cycle(update_sign=True)
                            self._pace_control_loop()
                            continue
                        self._set_mode_runtime_fault(
                            "crosswalk_stop_command", False,
                            "Crosswalk STOP command recovered; holding at the crossing.",
                        )
                    frame, frame_resized = self.camera.capture_frame(with_resize=True)
                    if not self.camera.last_capture_valid or frame_resized is None:
                        if hardcode_in_progress:
                            self._fail_crosswalk_hardcode(
                                "Camera frame became unavailable while the pulse chain was running."
                            )
                        if not self.control.stop(reason="crosswalk_camera_invalid"):
                            stop_for_actuator_failure(
                                self, config_city, "Crosswalk camera-loss STOP"
                            )
                        self._pace_control_loop()
                        continue
                    if is_camera_frame_obscured(frame):
                        if hardcode_in_progress:
                            self._fail_crosswalk_hardcode(
                                "Camera view became obscured while the pulse chain was running."
                            )
                            if not self.control.stop(reason="crosswalk_camera_obscured"):
                                stop_for_actuator_failure(
                                    self, config_city, "Crosswalk camera-obscuration STOP"
                                )
                        self._handle_camera_obscured_frame(frame_resized)
                        self._pace_control_loop()
                        continue
                    self._clear_camera_obscured_state()
                    publish_camera_frame_fallback(config_city, frame)
                    result = {
                        "steering_angle": int(getattr(config_city, "SERVO_CENTER", SERVO_CENTER)),
                        "error": 0,
                        "lane_type": "crosswalk",
                        "perception_valid": True,
                        "crosswalk": True,
                        "debug": {"combined": frame},
                    }
                    sign_text = ""
                    debug_frame = frame.copy() if (config_city.DEBUG or config_city.STREAM) else None

                    if config_city.DEBUG or config_city.STREAM:
                        perception_started = time.monotonic()
                        lane_started = time.monotonic()
                        result = self.vision.detect(frame_resized, debug_frame)
                        publish_vision_debug(config_city, result)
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
                                observation_token=self.camera.last_capture_at,
                            )
                            if getattr(self, "metrics", None) is not None:
                                self.metrics.record_stage(
                                    "confidence",
                                    (time.monotonic() - confidence_started) * 1000.0,
                                )
                            config_city.perception_confidence = confidence
                        if getattr(self, "metrics", None) is not None:
                            self.metrics.record_perception(
                                (time.monotonic() - perception_started) * 1000.0,
                                bool(result.get("perception_valid", False)),
                            )
                        angle = result.get("steering_angle")
                        crosswalk = result.get("crosswalk", False)

                    # Marker checks must run even when Debug and Stream are off;
                    # otherwise STOP could be missed during the crosswalk path.
                    sign_text, debug_frame = self._process_crosswalk_marker(
                        frame,
                        debug_frame,
                    )
                    if self.stop_hold.active:
                        if hardcode_in_progress:
                            self._fail_crosswalk_hardcode(
                                "A new STOP marker took priority while the crosswalk chain was running."
                            )
                            if not self.control.stop(reason="crosswalk_stop_marker_priority"):
                                stop_for_actuator_failure(
                                    self, config_city, "Crosswalk preemption STOP"
                                )
                        self._keep_stop_hold()
                        if config_city.DEBUG or config_city.STREAM:
                            self.handle_debug_stream(
                                result,
                                frame,
                                int(getattr(config_city, "SERVO_CENTER", SERVO_CENTER)),
                                False,
                                "STOP HOLD",
                                "STOP",
                            )
                        self._pace_control_loop()
                        continue

                    self.check_crosswalk(frame)
                    if config_city.DEBUG or config_city.STREAM:
                        self.handle_debug_stream(
                            result,
                            frame,
                            angle,
                            crosswalk,
                            "crosswalk",
                            self._format_crosswalk_status_text(
                                sign_text,
                                getattr(self, "_traffic_light_status", ""),
                            ),
                        )
                    self._pace_control_loop()
                    continue
                
                crosswalk_cooldown = (
                    self.crosswalk_last_seen <= 0
                    or time.monotonic() - self.crosswalk_last_seen
                    >= float(config_city.CROSSWALK_THRESH_SPEND)
                )
                if crosswalk and crosswalk_cooldown:
                    if self._begin_crosswalk_stop():
                        self._set_mode_runtime_fault(
                            "crosswalk_stop_command", False,
                            "Crosswalk STOP command accepted; beginning the pedestrian hold.",
                        )
                    else:
                        self._set_mode_runtime_fault(
                            "crosswalk_stop_command", True,
                            "Crosswalk detected but Arduino STOP failed; no maneuver will run until STOP succeeds.",
                        )
                    self._pace_control_loop()
                    continue
                
                if config_city.AUTO_UPDATE_KP:
                    self.control.update_kp(result["kp"])
                
                control_started = time.monotonic()
                if not self.control.release_motion():
                    stop_for_actuator_failure(self, config_city, "Motion release")
                    self._pace_control_loop()
                    continue
                if config_city.USE_PID:
                    control_ok = self.control.set_angle_by_error(
                        result["error"],
                        result["lane_type"],
                    )
                    if not control_ok:
                        stop_for_actuator_failure(self, config_city, "Steering")
                        # Keep the vision/debug page live when steering cannot be
                        # sent; diagnostic rendering must not depend on hardware ACKs.
                        self.handle_debug_stream(
                            result,
                            frame,
                            angle,
                            crosswalk,
                            "control unavailable",
                            sign_text,
                        )
                        self._pace_control_loop()
                        continue
                else:
                    control_ok = self.control.set_angle(result["steering_angle"])
                    if not control_ok:
                        stop_for_actuator_failure(self, config_city, "Steering")
                        # Keep the vision/debug page live when steering cannot be
                        # sent; diagnostic rendering must not depend on hardware ACKs.
                        self.handle_debug_stream(
                            result,
                            frame,
                            angle,
                            crosswalk,
                            "control unavailable",
                            sign_text,
                        )
                        self._pace_control_loop()
                        continue

                # Render only after the actuator accepted this cycle's steering command.
                self.handle_debug_stream(
                    result,
                    frame,
                    angle,
                    crosswalk,
                    status,
                    sign_text,
                )

                # Stream changes are reflected in the active mode config module.
                target_speed = getattr(config_city, "SPEED", SPEED)
                target_speed = max(-lane_speed_limit, min(lane_speed_limit, target_speed))
                if getattr(self, "confidence_limiter", None) is not None:
                    target_speed, reason = self.confidence_limiter.limit(target_speed, confidence)
                    config_city.speed_decision = {"target": target_speed, "reason": reason}
                if not self.control.set_speed(target_speed):
                    stop_for_actuator_failure(self, config_city, "Motor")
                if getattr(self, "metrics", None) is not None:
                    self.metrics.record_control(
                        (time.monotonic() - control_started) * 1000.0
                    )
                self._pace_control_loop()

        except KeyboardInterrupt:
            # Ctrl+C requests an orderly shutdown; it is not a runtime fault.
            logger.info("Keyboard interrupt received; shutting down City loop cleanly")

        except Exception as e:
            # A signal may interrupt multiprocessing Event.wait() while the
            # main shutdown handler has already set SHUTDOWN_EVENT.
            if isinstance(e, InterruptedError) and self._shutdown_requested():
                logger.info(
                    "Shutdown requested while waiting for a shared-memory camera frame; "
                    "exiting City loop cleanly"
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
                                    config_city.OBJ_TOP_ROI, 
                                    config_city.OBJ_BOTTOM_ROI, 
                                    config_city.OBJ_LEFT_ROI, 
                                    config_city.OBJ_RIGHT_ROI
        )
        detected = self.object_detector.detect(object_frame)[1]
        logger.debug("Object detector result: %s", detected)

    @staticmethod
    def _format_crosswalk_status_text(sign_text, traffic_light_status):
        """Format optional marker/light status values without assuming strings."""
        parts = []
        for value in (sign_text, traffic_light_status):
            if value is None:
                continue
            value_text = str(value).strip()
            if value_text:
                parts.append(value_text)
        return " | ".join(parts)

    def _process_crosswalk_marker(self, frame, debug_frame):
        """Use the normal marker pipeline while the robot is in crosswalk mode."""
        if config_city.WITH_APRILTAG or config_city.WITH_SIGN:
            # Keep ROI handling, async sign inference, and the detector's
            # four-item AprilTag result contract in one shared code path.
            sign_text, _, debug_frame, _ = self.handle_read_sign_or_tag(
                frame,
                debug_frame,
            )
            return sign_text, debug_frame

        return "", debug_frame

    @_measure_stage("sign_consume")
    def handle_read_sign_or_tag(self, frame, debug_frame, force_check=False):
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
            use_apriltag = bool(config_city.WITH_APRILTAG)
            use_sign = bool(config_city.WITH_SIGN)

        if not (use_sign or use_apriltag):
            return None, False, debug_frame, None

        sign_tag_frame = crop_image(
            frame,
            config_city.ST_TOP_ROI,
            config_city.ST_BOTTOM_ROI,
            config_city.ST_LEFT_ROI,
            config_city.ST_RIGHT_ROI,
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
                getattr(config_city, "MULTIPROCESS_SIGN_DETECTOR", False)
            )
            should_submit = bool(force_check or multiprocess_signs)
            if force_check or multiprocess_signs:
                # The process worker has a latest-frame slot of its own. Feed it
                # every control-loop frame instead of throttling on READ_SIGN_THRESHOLD.
                self.read_sign_counter = 0
            else:
                self.read_sign_counter += 1
                should_submit = (
                    self.read_sign_counter >= config_city.READ_SIGN_THRESHOLD
                )

            if should_submit:
                self.read_sign_counter = 0
                submit_frame = sign_tag_frame if multiprocess_signs else sign_tag_frame.copy()
                submit_debug = (
                    None if multiprocess_signs
                    else debug_frame.copy() if debug_frame is not None else None
                )
                submit_started = time.monotonic()
                submit_options = {
                    "frame_captured_at": getattr(getattr(self, "camera", None), "last_capture_at", None)
                }
                self.sign_detector.submit(
                    submit_frame, submit_debug, **submit_options
                )
                if getattr(self, "metrics", None) is not None:
                    self.metrics.record_stage(
                        "sign_submit", (time.monotonic() - submit_started) * 1000.0
                    )

            # Consume each completed result once even if inference took longer
            # than the configured age limit. Otherwise a slow detector can
            # discard both the STOP sighting and the later clear observation.
            # StopSignHold rejects clear frames captured before the hold began.
            latest_sign = self.sign_detector.latest()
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
                detection_accepted = accepts_sign_detection(
                    sign_result,
                    enabled=getattr(config_city, "SIGN_AREA_FILTER_ENABLED", False),
                    targets=getattr(config_city, "SIGN_AREA_FILTER_TARGETS", []),
                    minimum_area_px2=getattr(config_city, "SIGN_AREA_MIN_PX2", 0),
                )
                filtered_stop_candidate = (
                    normalize_sign_name(sign_result.get("text", "")) == "STOP"
                    and not detection_accepted
                )
                if (
                    not filtered_stop_candidate
                    and (detection_accepted or (hold_active and force_check))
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
                            config_city,
                        )

                    sign_label = normalize_sign_name(sign_result.get("text", ""))
                    if sign_label == "TURN LEFT":
                        tag_id = TURN_LEFT
                    elif sign_label == "TURN RIGHT":
                        tag_id = TURN_RIGHT
                    elif sign_label == "STRAIGHT":
                        tag_id = STRAIGHT
                    elif sign_label == "STOP":
                        tag_id = STOP
                        stop_seen = True
                        detector_kind = "sign"

                    if tag_id is not None:
                        self.last_tag = tag_id

        self._observe_stop_result(stop_seen, detector_kind=detector_kind)
        return tag_id, stop_seen, debug_frame, coordinate


    def handle_debug_stream(self, result, frame, angle, crosswalk, status, sign_text):
        if not (config_city.DEBUG or config_city.STREAM):
            return

        worker = getattr(self, "_stream_render_thread", None)
        render_queue = getattr(self, "_stream_render_queue", None)
        output = getattr(self, "output", None)
        recording_active = bool(getattr(config_city, "RECORD_VIDEO", False))
        if output is not None:
            try:
                recording_active = recording_active or bool(output.is_recording())
            except Exception:
                # Fall back to the synchronous path if recording state is unknown.
                recording_active = True
        capture_requested = bool(getattr(config_city, "TAKE_PICTURE", False))

        if (
            config_city.STREAM
            and not config_city.DEBUG
            and worker is not None
            and worker.is_alive()
            and render_queue is not None
            and not recording_active
            and not capture_requested
        ):
            try:
                preview_fps = float(getattr(config_city, "STREAM_PREVIEW_FPS", 12.0))
            except (TypeError, ValueError, OverflowError):
                preview_fps = 12.0
            if not 1.0 <= preview_fps <= 30.0:
                preview_fps = 12.0

            now = time.monotonic()
            if now < self._stream_render_next_at:
                return
            self._stream_render_next_at = now + (1.0 / preview_fps)

            debug = result.get("debug") if isinstance(result, dict) else None
            if not isinstance(debug, dict):
                debug = {}
            source_frame = debug.get("combined")
            if source_frame is None:
                source_frame = frame
            if source_frame is None:
                return

            # Copy once before handing ownership to the render thread. The
            # controller can immediately continue with the next camera frame.
            result_snapshot = {
                "error": result.get("error") if isinstance(result, dict) else None,
                "lane_type": result.get("lane_type") if isinstance(result, dict) else None,
                "debug": {
                    "combined": source_frame.copy(),
                    "draw_data": debug.get("draw_data"),
                },
            }
            payload = (
                result_snapshot, result_snapshot["debug"]["combined"],
                angle, crosswalk, status, sign_text,
            )
            try:
                render_queue.put_nowait(payload)
            except queue.Full:
                # Keep the queue bounded to one waiting frame. A stale
                # dashboard image is less useful than the newest preview.
                try:
                    render_queue.get_nowait()
                    render_queue.task_done()
                except queue.Empty:
                    pass
                try:
                    render_queue.put_nowait(payload)
                except queue.Full:
                    pass
            return

        # On the transition to recording or a requested snapshot, finish any
        # queued preview first so the synchronous recording path stays ordered.
        if worker is not None and worker.is_alive() and render_queue is not None:
            render_queue.join()
        self._render_debug_stream(result, frame, angle, crosswalk, status, sign_text)

    def _stream_render_loop(self):
        render_queue = self._stream_render_queue
        while not self._stream_render_stop.is_set() or not render_queue.empty():
            try:
                payload = render_queue.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                self._render_debug_stream(*payload)
            except Exception:
                logger.exception("Asynchronous City Stream rendering failed")
            finally:
                render_queue.task_done()

    @_measure_stage("debug_stream")
    def _render_debug_stream(self, result, frame, angle, crosswalk, status, sign_text):
        if not (config_city.DEBUG or config_city.STREAM):
            return
        frame = normalize_display_frame(frame, config_city)
        debug = result.get("debug")
        if not isinstance(debug, dict):
            debug = {}
            result["debug"] = debug
        source_frame = debug.get("combined")
        if source_frame is None:
            source_frame = frame
        else:
            source_frame = normalize_display_frame(source_frame, config_city)
        controller_angle = getattr(getattr(self, "control", None), "last_angle", None)
        visual_angle = resolve_visual_steering_angle(
            config_city, controller_angle, angle
        )
        if source_frame is not None:
            try:
                rendered = render_lane_debug_overlay(
                    source_frame, debug.get("draw_data"), config_city, visual_angle
                )
                debug["combined"] = rendered if rendered is not None else source_frame
                if getattr(self, "_lane_overlay_error_active", False):
                    self._lane_overlay_error_active = False
                    logger.info("City lane debug overlay recovered")
            except Exception:
                debug["combined"] = source_frame
                if not getattr(self, "_lane_overlay_error_active", False):
                    logger.exception(
                        "City lane debug overlay failed; continuing with the clean camera frame"
                    )
                self._lane_overlay_error_active = True
        if config_city.DEBUG:
            debug = result.get("debug") or {}
            if debug.get("combined") is not None:
                cv2.imshow("combined", debug["combined"])
            if frame is not None:
                cv2.imshow("frame", frame)
            
        if config_city.STREAM:
            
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
                if bool(getattr(config_city, "OLD_METHOD", False))
                else f"Angle:{angle_text}, VisionAngle:{vision_angle_text}"
            )
            texts = build_frame_telemetry(
                config_city,
                instant_fps=getattr(self.fps, "instant_fps", None),
                real_fps=getattr(self.fps, "second_fps", None),
                status=status,
                applied_angle=controller_angle,
                vision_angle=angle,
                crosswalk=crosswalk,
                sign=sign_text,
                last_tag=getattr(self, "last_tag", None),
                error=result.get("error"),
                lane_type=result.get("lane_type"),
                speed=getattr(getattr(self, "control", None), "current_speed", None),
                confidence=getattr(config_city, "perception_confidence", None),
                obstacle=getattr(config_city, "obstacle_diagnostics", None),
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

            if getattr(config_city, "TAKE_PICTURE", False):
                try:
                    self.output.save_image(display_frame)
                except Exception as e:
                    logger.error(f"save_image failed: {e}")
                config_city.TAKE_PICTURE = False

            if getattr(config_city, "RECORD_VIDEO", False):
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
        stream_stop = getattr(self, "_stream_render_stop", None)
        stream_worker = getattr(self, "_stream_render_thread", None)
        if stream_stop is not None:
            stream_stop.set()
        if (
            stream_worker is not None
            and stream_worker.is_alive()
            and stream_worker is not threading.current_thread()
        ):
            stream_worker.join(timeout=1.0)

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

        if config_city.DEBUG:
            try:
                cv2.destroyAllWindows()
            except Exception:
                logger.exception("Cleanup failed: OpenCV windows")

        if not keep_dashboard and self.flask_thread and self.flask_thread.is_alive():
            try:
                stop_stream(config_city)
            except Exception:
                logger.exception("Failed to stop Flask stream")
            self.flask_thread.join(timeout=1.0)

        try:
            if getattr(config_city, 'arduino_connection', None) is self.control.connection:
                delattr(config_city, "arduino_connection")
        except Exception:
            logger.exception("Cleanup failed: serial state detach")


def start():
    try:
        robot = Robot()
    except BaseException:
        logger.exception("Robot runtime initialization failed; releasing partially initialized resources")
        _cleanup_failed_runtime_construction(config_city)
        raise
    robot.flask_thread = None

    if config_city.STREAM:
        robot.flask_thread = threading.Thread(
            target=start_stream,
            args=(config_city,),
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
        shutdown_event = getattr(config_city, "SHUTDOWN_EVENT", None)
        try:
            while robot.flask_thread.is_alive():
                if shutdown_event is not None and shutdown_event.wait(0.5):
                    break
                if shutdown_event is None:
                    time.sleep(0.5)
        finally:
            if robot.flask_thread.is_alive():
                try:
                    stop_stream(config_city)
                except Exception:
                    logger.exception("Failed to stop diagnostic dashboard")
                robot.flask_thread.join(timeout=1.0)
