import modes.city.config_city as config_city 

from utils.config_mode import set_city_mode
# set_city_mode()
from manager.output_manager import OutputManager
from modes.physical_runtime import PhysicalModeRuntimeMixin
from modes.city.behaviors.crosswalk import CrosswalkBehaviorMixin
from modes.city.diagnostics import CityDiagnosticsMixin
from modes.city.streaming import CityStreamingMixin
from vision.camera import Camera
from vision.city_vision_processing import VisionProcessor
from vision.blsf_lane import create_blsf_lane_detector
from visualization.lane_debug_overlay import roi_color_bgr
from vision.apriltag import (
    ApriltagDetector,
    crop_debug_frame_roi,
    merge_debug_frame_roi,
    roi_bounds,
    translate_apriltag_detections,
)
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
from traffic_sign_detector.overlay import (
    draw_sign_result_overlay,
    translate_sign_coordinate,
)
from traffic_sign_detector.stop_hold import StopSignHold
from middleware.pipeline import PerceptionFrameRejected
from controller import RobotController
from controller.perception_confidence import PerceptionConfidenceEstimator, ConfidenceSpeedLimiter
from controller.physical_lane_policy import (
    apply_physical_lane_policy,
    handle_motor_command_result,
    stop_for_actuator_failure,
)
from modes.city.config_city import (
    SPEED, SERVO_CENTER,
    TURN_LEFT, TURN_RIGHT, STRAIGHT, STOP)
from stream import publish_camera_frame_fallback, publish_vision_debug, start_stream, stop_stream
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


class Robot(PhysicalModeRuntimeMixin, CrosswalkBehaviorMixin, CityDiagnosticsMixin, CityStreamingMixin):
    @property
    def runtime_config(self):
        return config_city

    @property
    def runtime_processing_rate_factory(self):
        return ProcessingRateController

    def __init__(self):
        self.metrics = getattr(config_city, "runtime_metrics", None)
        self.health = getattr(config_city, "health_monitor", None)
        self.camera = Camera(config=config_city)
        self.control = RobotController(config=config_city)
        config_city.arduino_connection = self.control.connection
        config_city.robot_controller = self.control
        if (
            getattr(config_city, "ENCODER_MAP_ENABLED", False)
            or getattr(config_city, "LANE_LOSS_PULSE_RECOVERY_ENABLED", False)
        ):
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
                raise RuntimeError("Selected firmware did not acknowledge encoder telemetry ODOM2")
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

        # Enable the firmware lane policy only after both configured sequences
        # have been accepted; otherwise the previous EEPROM route could run.
        if not getattr(config_city, "WITHOUT_ARDUINO", False):
            if not self.control.configure_lane_sequences(
                config_city.OBSTACLE_LANE_LEFT_SEQUENCE,
                config_city.OBSTACLE_LANE_RIGHT_SEQUENCE,
                persist=False,
                command_delay_s=0.4,
            ):
                raise RuntimeError(
                    "Arduino did not confirm the City lane sequences; "
                    "startup aborted to prevent using stale EEPROM configuration."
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
        self._sign_worker_lock = threading.RLock()
        self._sign_reconfigure_lock = threading.Lock()
        self.sign_detector = None
        self._sign_worker = None
        self._sign_worker_method = str(getattr(config_city, "SIGN_DETECTOR_METHOD", "yolo")).lower()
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

    def _get_sign_worker_lock(self):
        """Return the detector lock, including for lightweight test/runtime harnesses."""
        lock = getattr(self, "_sign_worker_lock", None)
        if lock is None:
            lock = threading.RLock()
            self._sign_worker_lock = lock
        return lock

    def _get_sign_reconfigure_lock(self):
        lock = getattr(self, "_sign_reconfigure_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._sign_reconfigure_lock = lock
        return lock

    def _build_sign_detector_worker(self, method):
        """Construct an isolated sign worker without disturbing the active one."""
        method = str(method).strip().lower()
        if method not in {"svm", "yolo"}:
            raise ValueError("SIGN_DETECTOR_METHOD must be 'svm' or 'yolo'")

        temporal_tracking = bool(
            getattr(config_city, "SVM_TEMPORAL_TRACKING_ENABLED", False)
        )
        if bool(getattr(config_city, "MULTIPROCESS_SIGN_DETECTOR", False)):
            camera = getattr(self, "camera", None)
            frame_width = int(
                getattr(camera, "width", getattr(config_city, "CAM_WIDTH", 640))
            )
            frame_height = int(
                getattr(camera, "height", getattr(config_city, "CAM_HEIGHT", 480))
            )
            return ProcessSignDetector(
                method,
                intra_op_num_threads=getattr(
                    config_city, "MULTIPROCESS_SIGN_INTRA_OP_THREADS", 1
                ),
                svm_temporal_tracking_enabled=temporal_tracking,
                max_frame_bytes=max(1, frame_width * frame_height * 3),
            )

        detector = (
            SVMTrafficSignDetector(
                temporal_tracking_enabled=temporal_tracking
            )
            if method == "svm"
            else YOLOTrafficSignDetector(
                intra_op_num_threads=getattr(
                    config_city, "YOLO_INTRA_OP_THREADS", 1
                )
            )
        )
        return AsyncSignDetector(detector)

    def _ensure_sign_detector(self):
        with self._get_sign_worker_lock():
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
                worker = self._build_sign_detector_worker(
                    getattr(config_city, "SIGN_DETECTOR_METHOD", "yolo")
                )
                self._sign_worker_method = str(
                    getattr(config_city, "SIGN_DETECTOR_METHOD", "yolo")
                ).lower()
                self._sign_worker = worker

            pipeline = getattr(self, "_perception_middleware", None)
            if pipeline is not None and not pipeline.closed:
                pipeline.attach_sign_worker(worker)
                self.sign_detector = pipeline.sign_client
            else:
                self.sign_detector = worker
            setattr(config_city, "sign_detector", self.sign_detector)

    def set_sign_detector_method(self, method):
        """Replace the live City sign worker while retaining its public API facade."""
        method = str(method).strip().lower()
        if method not in {"svm", "yolo"}:
            raise ValueError("SIGN_DETECTOR_METHOD must be 'svm' or 'yolo'")

        # Serialize operator requests, but keep the current detector available
        # while the replacement model/process is being initialized.
        with self._get_sign_reconfigure_lock():
            current_method = str(
                getattr(self, "_sign_worker_method", config_city.SIGN_DETECTOR_METHOD)
            ).lower()
            if method == current_method:
                config_city.SIGN_DETECTOR_METHOD = method
                return {
                    "method": method,
                    "changed": False,
                    "active": self._sign_worker is not None,
                }

            sign_enabled = bool(getattr(config_city, "WITH_SIGN", False))
            old_worker = getattr(self, "_sign_worker", None)
            new_worker = None
            # A worker may still own a latched STOP-hold observation even when
            # ordinary sign vision has been disabled. Replace any existing
            # worker so its implementation cannot drift from the saved method.
            if sign_enabled or old_worker is not None:
                # Model loading is intentionally outside _sign_worker_lock. The
                # running control loop continues using the old detector until
                # the new worker is completely ready.
                new_worker = self._build_sign_detector_worker(method)

            try:
                with self._get_sign_worker_lock():
                    if new_worker is not None:
                        pipeline = getattr(self, "_perception_middleware", None)
                        if pipeline is not None and not pipeline.closed:
                            client = pipeline.sign_client
                            client.cancel_pending(
                                "traffic-sign detector is being replaced"
                            )
                            try:
                                pipeline.attach_sign_worker(new_worker)
                            except Exception:
                                client.reopen()
                                raise
                            client.reopen()
                            self.sign_detector = client
                        else:
                            self.sign_detector = new_worker

                        self._sign_worker = new_worker
                        self.last_sign_result_id = 0
                        self.read_sign_counter = 0

                    self._sign_worker_method = method
                    config_city.SIGN_DETECTOR_METHOD = method
                    setattr(config_city, "sign_detector", self.sign_detector)
            except Exception:
                if new_worker is not None:
                    close = getattr(new_worker, "close", None)
                    if callable(close):
                        try:
                            close()
                        except Exception:
                            logger.exception(
                                "Failed to close an unused replacement sign detector"
                            )
                raise

            if new_worker is not None and old_worker is not None and old_worker is not new_worker:
                close = getattr(old_worker, "close", None)
                if callable(close):
                    try:
                        if close() is False:
                            logger.warning(
                                "Previous %s sign detector did not stop within its "
                                "shutdown deadline after switching to %s",
                                current_method, method,
                            )
                    except Exception:
                        logger.exception(
                            "Could not close the previous %s sign detector",
                            current_method,
                        )

            return {
                "method": method,
                "changed": True,
                "active": new_worker is not None,
            }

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
        publish_camera_frame_fallback(config_city, frame)
        debug_frame = frame.copy() if (config_city.STREAM or config_city.DEBUG) else None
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

    def _print_fps_if_enabled(self):
        """Print perception FPS in every mode state, including STOP/fault waits."""
        if not bool(getattr(config_city, "SHOW_FPS", False)):
            return
        fps = getattr(self, "fps", None)
        if fps is None:
            return
        fps.print_every_second(
            fps.instant_fps,
            "|",
            fps.second_fps,
            "|",
            fps.avg_fps,
        )

    def _hold_for_latched_firmware_fault(
        self, result, frame, angle, crosswalk, sign_text
    ):
        """Keep motion inhibited but preserve live diagnostics for MCU latches."""
        reader = getattr(
            getattr(self, "control", None), "firmware_safety_faults", None
        )
        if not callable(reader):
            return False
        try:
            faults = tuple(reader())
        except Exception:
            logger.exception(
                "Could not read firmware safety faults after motion release rejection"
            )
            return False
        if not faults:
            return False

        fault_message = (
            "Motion remains inhibited by latched Arduino safety faults: "
            + ", ".join(str(item) for item in faults[:8])
            + ". Inspect the hardware and use operator-confirmed recovery; "
            "automatic motion release is disabled."
        )
        self._set_mode_runtime_fault(
            "firmware_safety_latch", True, fault_message
        )
        self._maintain_perception_safety_stop()
        if config_city.STREAM or config_city.DEBUG:
            self.handle_debug_stream(
                result,
                frame,
                angle,
                crosswalk,
                "MOTION INHIBITED — FIRMWARE SAFETY FAULT",
                sign_text,
            )
        return True

    def run(self):
        logger.info("starting")
        self.fps.start()
        try:
            if getattr(self, "vision", None) is not None:
                self._start_perception_middleware(self.vision, "city")
            if self.health is not None:
                from utils.health import HealthState
                self.health.set_lifecycle(HealthState.RUNNING)

            while not self._shutdown_requested():
                self.fps.loop_update()
                # Keep the FPS counter visible in every runtime state,
                # including RUN_LVL=STOP, STOP-sign holds and fault diagnostics.
                # A safety latch must not hide the fact that perception FPS has
                # dropped to zero while the control loop is still alive.
                self._print_fps_if_enabled()
                self.fps.maybe_log_performance()
                if self._consume_middleware_runtime_fault():
                    # Stop before traffic-light, crosswalk, race-gate, or
                    # lane-loss branches can submit another motor command.
                    self._pace_control_loop()
                    continue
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
                        frame, frame_resized = self._capture_camera_frame(with_resize=True)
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

                # The MCU stop latch stays closed until a fresh lane/control
                # cycle renews the control-progress lease.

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
                    frame, frame_resized = self._capture_camera_frame(with_resize=True)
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
                    result = self._detect_lane_or_hold(frame_resized, debug_frame)
                    if result is None:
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
                            if config_city.STREAM or config_city.DEBUG:
                                self.handle_debug_stream(
                                    result, frame,
                                    int(getattr(self.control, "last_angle", None)
                                        or getattr(config_city, "SERVO_CENTER", SERVO_CENTER)),
                                    False, "Arduino motion status stale; STOP held", sign_text,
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
                            # The MCU owns the actuator path for the full pulse
                            # step or queued hardcode route, including gaps
                            # between steps. Keep STOP/crosswalk perception
                            # alive, but never run lane-loss policy concurrently.
                            self._reset_lane_loss_pulse_recovery(
                                "firmware-owned pulse motion"
                            )
                            if not self._report_control_progress():
                                stop_for_actuator_failure(
                                    self, config_city, "Firmware pulse control-progress watchdog"
                                )

                    lane_missing = result.get("lane_type") == "none"
                    if firmware_pulse_owned:
                        lane_state = (
                            "HARD_CODE_MOTION"
                            if firmware_hardcode_active
                            else "FIRMWARE_PULSE_MOTION"
                        )
                        lane_speed_limit = abs(int(getattr(config_city, "SPEED", SPEED)))
                        result["steering_angle"] = int(
                            firmware_status.get(
                                "servo",
                                getattr(self.control, "last_angle", None)
                                or getattr(config_city, "SERVO_CENTER", SERVO_CENTER),
                            )
                        )
                    else:
                        lane_speed_limit, lane_state = apply_physical_lane_policy(
                            self, config_city, result, getattr(config_city, "SPEED", SPEED)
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
                    publish_vision_debug(config_city, result)
                    self.fps.update()
                    if getattr(self, "metrics", None) is not None:
                        self.metrics.record_stage(
                            "lane", (time.monotonic() - lane_started) * 1000.0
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
                        self._attach_auxiliary_debug_frame(result, debug_frame)
                        if self._consume_auxiliary_perception_error():
                            self._pace_control_loop()
                            continue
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

                    if lane_state == "SAFE_STOP":
                        self._maintain_perception_safety_stop()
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

                    lane_policy_health = getattr(
                        config_city, "physical_lane_health", {}
                    )
                    lane_policy_valid = (
                        lane_policy_health.get("lane_policy_valid")
                        if isinstance(lane_policy_health, dict) else None
                    )
                    hold_last_steering = (
                        lane_missing
                        or lane_state == "TEST_DEGRADED"
                        or (
                            lane_state == "LANE_GUARD_DISABLED"
                            and lane_policy_valid is not True
                        )
                    )
                    if hold_last_steering and not firmware_pulse_owned:
                        held_angle = self.control.last_angle
                        if held_angle is None:
                            held_angle = self.control.current_angle
                        if held_angle is None:
                            held_angle = int(getattr(config_city, "SERVO_CENTER", SERVO_CENTER))
                        result["steering_angle"] = int(held_angle)
                        self._log_lane_detection_state(lane_missing, held_angle)
                    elif not firmware_hardcode_active:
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
                    frame, frame_resized = self._capture_camera_frame(with_resize=True)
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
                        detected_result = self._detect_lane_or_hold(
                            frame_resized, debug_frame
                        )
                        if detected_result is None:
                            result["perception_valid"] = False
                            publish_vision_debug(config_city, result)
                            self._pace_control_loop()
                            continue
                        result = detected_result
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
                    self._attach_auxiliary_debug_frame(result, debug_frame)
                    if self._consume_auxiliary_perception_error():
                        if hardcode_in_progress:
                            self._fail_crosswalk_hardcode(
                                "Required asynchronous marker observation was unavailable."
                            )
                        self._pace_control_loop()
                        continue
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

                    if not self._report_control_progress():
                        stop_for_actuator_failure(
                            self, config_city, "Control progress watchdog"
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

                if lane_state in {"HARD_CODE_MOTION", "FIRMWARE_PULSE_MOTION"}:
                    hardcode_angle = int(
                        result.get("steering_angle")
                        or getattr(config_city, "SERVO_CENTER", SERVO_CENTER)
                    )
                    if config_city.STREAM or config_city.DEBUG:
                        self.handle_debug_stream(
                            result, frame, hardcode_angle, False,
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
                        or getattr(config_city, "SERVO_CENTER", SERVO_CENTER)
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
                    if config_city.STREAM or config_city.DEBUG:
                        self.handle_debug_stream(
                            result, frame, recovery_angle, False,
                            recovery_status, sign_text,
                        )
                    self._pace_control_loop()
                    continue

                if config_city.AUTO_UPDATE_KP:
                    self.control.update_kp(result["kp"])

                # Renew immediately before any operation that can release the
                # MCU/host gate or emit steering/throttle commands.
                if not self._report_control_progress():
                    stop_for_actuator_failure(
                        self, config_city, "Control progress watchdog"
                    )
                    self._pace_control_loop()
                    continue

                if not self._release_perception_safety_stop():
                    # Lane perception is healthy, but firmware has not yet
                    # released its physical motion latch. Keep publishing the
                    # current valid lane overlay while the robot remains stopped.
                    if config_city.STREAM or config_city.DEBUG:
                        self.handle_debug_stream(
                            result,
                            frame,
                            angle,
                            crosswalk,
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
                control_started = time.monotonic()
                if not self.control.release_motion():
                    # A firmware latch may arrive after the earlier perception
                    # resume check. Preserve diagnostics/FPS while keeping both
                    # motion gates inhibited; do not turn a recoverable operator
                    # inspection state into a global software STOP.
                    if self._hold_for_latched_firmware_fault(
                        result, frame, angle, crosswalk, sign_text
                    ):
                        self._pace_control_loop()
                        continue

                    stop_for_actuator_failure(
                        self, config_city, "Motion release"
                    )
                    self._pace_control_loop()
                    continue

                self._set_mode_runtime_fault(
                    "motion_gate_release",
                    False,
                    "A fresh lane/control cycle renewed the MCU lease and released the motion gate.",
                )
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

                # The MCU's control-progress lease is only 500 ms. Steering,
                # optional Stream work and other per-frame processing can occur
                # after the earlier pre-release renewal, so renew once more at
                # the throttle boundary. Communication heartbeat alone does
                # not authorize motion.
                if not self._report_control_progress():
                    stop_for_actuator_failure(
                        self, config_city, "Pre-motor control-progress watchdog"
                    )
                    self._pace_control_loop()
                    continue

                motor_applied = self.control.set_pwm(target_speed)
                handle_motor_command_result(self, config_city, motor_applied)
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

    def _log_sign_detector_runtime_error(self, operation, error):
        """Rate-limit auxiliary sign-worker failures without stopping lane control."""
        now = time.monotonic()
        last_log = float(getattr(self, "_last_sign_detector_error_log_at", 0.0) or 0.0)
        if now - last_log < 2.0:
            return
        self._last_sign_detector_error_log_at = now
        status = {}
        reader = getattr(getattr(self, "sign_detector", None), "status", None)
        if callable(reader):
            try:
                status = reader()
            except Exception:
                status = {"status_error": "worker status unavailable"}
        logger.warning(
            "City sign detector %s failed; lane control remains active and no new "
            "sign decision will be inferred from this frame (%s: %s, worker=%s)",
            operation,
            type(error).__name__,
            error,
            status,
        )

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
            self.last_tag = None
            return None, False, debug_frame, None

        # AprilTag inference is synchronous: the Stream tag field represents
        # this frame only, not the most recently detected marker from an old frame.
        if use_apriltag:
            self.last_tag = None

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
            try:
                # The detector input is ST-ROI-cropped. Its debug canvas must be
                # cropped identically, otherwise its local marker coordinates
                # are drawn onto unrelated locations in the full camera frame.
                tag_debug_frame, tag_debug_bounds = crop_debug_frame_roi(
                    debug_frame,
                    frame,
                    config_city,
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
                    config_city,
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
                return "", False, debug_frame, None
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
            with self._get_sign_worker_lock():
                if self.sign_detector is None:
                    self._ensure_sign_detector()

                # This preference changes only SVM debug drawing. It never removes
                # rejected candidates from observations or changes STOP acceptance.
                sign_worker = getattr(self, "_sign_worker", None)
                debug_overlay_setter = getattr(
                    sign_worker, "set_debug_overlay_options", None
                )
                if callable(debug_overlay_setter):
                    ui_settings = getattr(config_city, "stream_ui_settings", {})
                    frame_overlay = (
                        ui_settings.get("frame_overlay", {})
                        if isinstance(ui_settings, dict) else {}
                    )
                    debug_overlay_setter(
                        hide_rejected=frame_overlay.get("hide_reject_error", False) is True
                    )

                multiprocess_signs = bool(
                    getattr(config_city, "MULTIPROCESS_SIGN_DETECTOR", False)
                )
                if multiprocess_signs:
                    # A process inference may take hundreds of milliseconds. Do
                    # not feed it every control-loop frame: the shared latest-frame
                    # slot can replace waiting work, but continuous submissions
                    # keep ONNX busy and compete with camera/lane processing.
                    self.read_sign_counter = 0
                    try:
                        minimum_interval = float(getattr(
                            config_city,
                            "MULTIPROCESS_SIGN_MIN_INTERVAL_S",
                            0.75,
                        ))
                    except (TypeError, ValueError, OverflowError):
                        minimum_interval = 0.75
                    if not np.isfinite(minimum_interval):
                        minimum_interval = 0.75
                    minimum_interval = max(0.25, min(minimum_interval, 5.0))
                    now = time.monotonic()
                    last_submit = getattr(
                        self, "_last_process_sign_submit_at", None
                    )
                    interval_elapsed = (
                        last_submit is None
                        or now - float(last_submit) >= minimum_interval
                    )
                    should_submit = bool(force_check or interval_elapsed)
                elif force_check:
                    should_submit = True
                else:
                    self.read_sign_counter += 1
                    should_submit = (
                        self.read_sign_counter >= config_city.READ_SIGN_THRESHOLD
                    )

                if should_submit:
                    self.read_sign_counter = 0
                    submit_frame = sign_tag_frame if multiprocess_signs else sign_tag_frame.copy()
                    # The worker sees an ST-ROI crop, not the full camera frame.
                    # Render its structured result on the current full-frame canvas
                    # after inference instead of sending a mismatched/stale canvas.
                    submit_debug = None
                    submit_started = time.monotonic()
                    if multiprocess_signs:
                        self._last_process_sign_submit_at = submit_started
                    submit_options = {
                        "frame_captured_at": getattr(getattr(self, "camera", None), "last_capture_at", None)
                    }
                    if getattr(self, "_perception_middleware", None) is not None:
                        submit_options["source_frame_key"] = self._current_camera_frame_key()
                    try:
                        self.sign_detector.submit(
                            submit_frame, submit_debug, **submit_options
                        )
                    except Exception as exc:
                        # Sign recognition is an auxiliary asynchronous detector.
                        # Its transport/worker failure must not tear down the City
                        # drive loop; it only invalidates a new sign observation.
                        self.last_sign_observation_fresh = False
                        self.last_sign_observation_at = None
                        self._log_sign_detector_runtime_error("submit", exc)
                    finally:
                        if getattr(self, "metrics", None) is not None:
                            self.metrics.record_stage(
                                "sign_submit", (time.monotonic() - submit_started) * 1000.0
                            )

                # Consume each completed result once even if inference took longer
                # than the configured age limit. Otherwise a slow detector can
                # discard both the STOP sighting and the later clear observation.
                # StopSignHold rejects clear frames captured before the hold began.
                result_max_age = (
                    None
                    if force_check and hold_active
                    else getattr(config_city, "SIGN_RESULT_MAX_AGE", 0.75)
                )
                try:
                    latest_sign = self.sign_detector.latest(max_age_s=result_max_age)
                except Exception as exc:
                    latest_sign = None
                    self.last_sign_observation_fresh = False
                    self.last_sign_observation_at = None
                    self._log_sign_detector_runtime_error("poll", exc)

                # Do not keep showing the previous class after the most recent
                # async inference has aged out. The tag is only current while
                # its source frame remains inside SIGN_RESULT_MAX_AGE.
                if latest_sign is None:
                    self.last_tag = None
                else:
                    # Reuse the latest structured detections on every displayed
                    # frame. Do not copy the worker's old image/debug canvas:
                    # inference is async and the worker input is ST-ROI-local.
                    ui_settings = getattr(config_city, "stream_ui_settings", {})
                    frame_overlay = (
                        ui_settings.get("frame_overlay", {})
                        if isinstance(ui_settings, dict) else {}
                    )
                    draw_sign_result_overlay(
                        debug_frame,
                        frame,
                        latest_sign[1],
                        config_city,
                        hide_rejected=frame_overlay.get("hide_reject_error", False) is True,
                    )

                if (
                    latest_sign is not None
                    and latest_sign[0] > self.last_sign_result_id
                ):
                    # A new inference replaces the previous frame's result,
                    # including when this frame contains no accepted sign.
                    self.last_tag = None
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
                    temporal_pending_stop = bool(
                        sign_result.get("temporal_pending_stop", False)
                    )
                    detection_accepted = accepts_sign_detection(
                        sign_result,
                        enabled=getattr(config_city, "SIGN_AREA_FILTER_ENABLED", False),
                        targets=getattr(config_city, "SIGN_AREA_FILTER_TARGETS", []),
                        minimum_area_px2=getattr(config_city, "SIGN_AREA_MIN_PX2", 0),
                    ) and not temporal_pending_stop
                    filtered_stop_candidate = temporal_pending_stop or (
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
                        coordinate = translate_sign_coordinate(
                            sign_result.get("coordinate"),
                            frame.shape,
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

                    self._trace_sign_decision_consumed(
                        latest_sign[0],
                        sign_result,
                        accepted=detection_accepted,
                        uncertain_stop_candidate=filtered_stop_candidate,
                        stop_seen=stop_seen,
                        tag_id=tag_id,
                    )

        self._observe_stop_result(stop_seen, detector_kind=detector_kind)
        return tag_id, stop_seen, debug_frame, coordinate


    def close(self, keep_dashboard=False):
        self._stop_actuators_before_teardown()
        try:
            self._shutdown_perception_middleware()
        except Exception:
            logger.exception("Cleanup failed: perception middleware")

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
