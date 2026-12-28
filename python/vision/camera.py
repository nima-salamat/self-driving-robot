from time import sleep
import logging
import os
import time
from collections import deque

import cv2
from calibration.asset_store import DEFAULT_CALIBRATION_REFERENCE, calibration_path_from_reference
from calibration.calibrator import CameraCalibration

try:
    from picamera2 import Picamera2
except ImportError:
    Picamera2 = None

logger = logging.getLogger(__name__)

class Camera:

    def __init__(self, config, width=None, height=None,
                 resize_width=None, resize_height=None,
                 mode=None):

        self.config = config
        setattr(self.config, "camera", self)
        
        self.width = width or getattr(self.config, 'CAM_WIDTH', 640)
        self.height = height or getattr(self.config, 'CAM_HEIGHT', 480)
        self.resize_width = resize_width or getattr(self.config, 'resize_width', 640)
        self.resize_height = resize_height or getattr(self.config, 'resize_height', 480)
        self.mode = mode or getattr(self.config, 'CAMERA_MODE', 'opencv')
        self.usbcam_addr = getattr(self.config, 'USBCAM_ADDR', 0)
        self.allow_picam_fallback = bool(
            getattr(self.config, 'CAMERA_FALLBACK_TO_OPENCV', False)
        )

        self.pi_mode = False
        self.camera_initialized = False
        self.last_capture_valid = False
        self.last_capture_at = None
        self.consecutive_failures = 0
        self.requested_frame_rate = None
        self.measured_frame_rate = None
        self.reported_frame_rate = None
        self.opencv_backend_name = None
        self.opencv_fourcc = None
        self._opencv_open_params_used = False
        self.camera_fourcc = str(getattr(self.config, "CAMERA_FOURCC", "") or "").strip().upper()
        self.camera_backend_preference = str(
            getattr(self.config, "CAMERA_OPENCV_BACKEND", "auto") or "auto"
        ).strip().lower()
        self._last_capture_stage_timings_ms = {}
        self._capture_timestamps = deque(maxlen=120)
        self.last_capture_duration_ms = None
        self.frame_sequence = 0
        self._shared_capture = None
        self.picam = None
        self.cap = None

        if bool(getattr(self.config, "MULTIPROCESS_CAMERA", False)):
            from vision.shared_memory_capture import SharedMemoryCapture

            self._shared_capture = SharedMemoryCapture(
                width=self.width,
                height=self.height,
                resize_width=self.resize_width,
                resize_height=self.resize_height,
                mode=self.mode,
                camera_index=self.usbcam_addr,
                camera_fallback=self.allow_picam_fallback,
                camera_fps=getattr(self.config, "CAMERA_FPS", None),
                camera_opencv_backend=self.camera_backend_preference,
                camera_fourcc=self.camera_fourcc,
                performance=bool(getattr(self.config, "PERFORMANCE", False)),
                apply_calibration=bool(
                    getattr(self.config, "APPLY_CAMERA_CALIBRATION", True)
                ),
                calibration_file=getattr(self.config, "CAMERA_CALIBRATION_FILE", DEFAULT_CALIBRATION_REFERENCE),
                runtime_mode=getattr(self.config, "MODE", None),
            )
            self.pi_mode = self._shared_capture.pi_mode
            self.picam = self._shared_capture if self.pi_mode else None
            self.camera_initialized = True
            self.requested_frame_rate = getattr(self.config, "CAMERA_FPS", None)
            self.opencv_backend_name = getattr(self._shared_capture, "opencv_backend_name", None)
            self.opencv_fourcc = getattr(self._shared_capture, "opencv_fourcc", None)
            self.reported_frame_rate = getattr(self._shared_capture, "reported_frame_rate", None)
            logger.info(
                "Using multiprocessing camera capture with a shared-memory latest-frame slot"
            )
            return

        calibration_reference = getattr(
            self.config, "CAMERA_CALIBRATION_FILE", DEFAULT_CALIBRATION_REFERENCE
        )
        calibration_path = calibration_path_from_reference(
            calibration_reference, require_exists=False
        )
        self.camera_calibration_file = str(calibration_path)
        self.camera_calibration = CameraCalibration(
            calibration_file=calibration_path,
            enabled=bool(getattr(self.config, "APPLY_CAMERA_CALIBRATION", True)),
        )

        if self.mode == "picam" and Picamera2 is not None:
            try:
                self.pi_mode = True
                self.picam = Picamera2()
                self.setup_camera()
                logger.info("Using Picamera2")
            except Exception:
                logger.exception("Failed to initialize Picamera2")
                self._cleanup_failed_initialization()
                if not self.allow_picam_fallback:
                    raise
                logger.warning("Falling back to OpenCV camera by explicit configuration")
                self.pi_mode = False
                self.cap = self._open_opencv_capture()
                try:
                    self.setup_camera()
                except Exception:
                    self._cleanup_failed_initialization()
                    raise
        else:
            self.pi_mode = False
            self.cap = self._open_opencv_capture()
            try:
                self.setup_camera()
            except Exception:
                self._cleanup_failed_initialization()
                raise
            logger.info("Using OpenCV VideoCapture")

    def _build_opencv_open_params(self):
        """Build integer VideoCapture parameters applied before backend negotiation."""
        requested_fps = float(getattr(self.config, "CAMERA_FPS", 30.0))
        requested_fourcc = self.camera_fourcc
        if requested_fourcc and len(requested_fourcc) != 4:
            raise ValueError("CAMERA_FOURCC must be empty or a four-character code")
        params = []
        if requested_fourcc:
            params.extend((cv2.CAP_PROP_FOURCC, int(cv2.VideoWriter_fourcc(*requested_fourcc))))
        params.extend((
            cv2.CAP_PROP_FRAME_WIDTH, int(self.width),
            cv2.CAP_PROP_FRAME_HEIGHT, int(self.height),
        ))
        if requested_fps > 0:
            params.extend((cv2.CAP_PROP_FPS, int(round(requested_fps))))
        return params

    def _open_opencv_capture(self):
        """Open a USB camera and request its mode during backend negotiation."""
        preference = self.camera_backend_preference
        backend_map = {
            "any": getattr(cv2, "CAP_ANY", 0),
            "dshow": getattr(cv2, "CAP_DSHOW", None),
            "msmf": getattr(cv2, "CAP_MSMF", None),
        }
        if preference == "auto":
            candidates = (
                [("DSHOW", backend_map["dshow"]), ("MSMF", backend_map["msmf"]),
                 ("ANY", backend_map["any"])]
                if os.name == "nt"
                else [("ANY", backend_map["any"])]
            )
        elif preference in backend_map and backend_map[preference] is not None:
            candidates = [(preference.upper(), backend_map[preference])]
        else:
            raise ValueError("CAMERA_OPENCV_BACKEND must be auto, any, dshow, or msmf")

        open_params = self._build_opencv_open_params()
        attempted = []
        for name, api in candidates:
            if api is None:
                continue
            attempted.append(name)
            capture = None
            opened_with_params = False
            try:
                capture = cv2.VideoCapture(self.usbcam_addr, api, open_params)
                opened_with_params = True
            except (TypeError, ValueError, cv2.error) as exc:
                logger.debug(
                    "OpenCV backend %s does not accept open-time camera parameters; "
                    "falling back to post-open property requests: %s", name, exc
                )
            if capture is None or not capture.isOpened():
                if capture is not None:
                    capture.release()
                capture = None
                opened_with_params = False
                try:
                    capture = cv2.VideoCapture(self.usbcam_addr, api)
                except (TypeError, ValueError, cv2.error) as exc:
                    logger.debug("Could not open USB camera with backend %s: %s", name, exc)
                    continue
            if capture.isOpened():
                self.opencv_backend_name = name
                self._opencv_open_params_used = opened_with_params
                if len(attempted) > 1:
                    logger.warning(
                        "USB camera backend fallback selected %s after %s failed",
                        name, attempted[0],
                    )
                return capture
            capture.release()
        self._opencv_open_params_used = False
        raise RuntimeError(
            "Could not open USB camera index "
            f"{self.usbcam_addr} with OpenCV backend(s): {', '.join(attempted) or 'none'}"
        )

    @staticmethod
    def _decode_fourcc(value):
        try:
            code = int(value)
        except (TypeError, ValueError, OverflowError):
            return "unknown"
        if code <= 0:
            return "unknown"
        decoded = "".join(chr((code >> (8 * index)) & 0xFF) for index in range(4))
        return decoded if all(c.isprintable() for c in decoded) else f"0x{code:08X}"

    def _start_capture_stage(self):
        if not bool(getattr(self.config, "PERFORMANCE", False)):
            return None
        return time.perf_counter()

    def _finish_capture_stage(self, name, started_at):
        if started_at is None:
            return
        duration_ms = max(0.0, (time.perf_counter() - started_at) * 1000.0)
        self._last_capture_stage_timings_ms[name] = duration_ms
        metrics = getattr(self.config, "runtime_metrics", None)
        if metrics is not None:
            metrics.record_stage(name, duration_ms)

    def set_camera_calibration_file(self, calibration_reference, enabled=True):
        """Validate and switch the live undistortion model without restarting capture."""
        calibration_path = calibration_path_from_reference(
            calibration_reference, require_exists=True
        )
        enabled = bool(enabled)
        candidate = CameraCalibration(
            calibration_file=calibration_path,
            enabled=enabled,
        )
        if enabled and (
            not candidate.enabled
            or candidate.camera_matrix is None
            or candidate.dist_coeffs is None
        ):
            raise ValueError(
                candidate.last_error or "selected camera calibration is not usable"
            )
        shared = getattr(self, "_shared_capture", None)
        if shared is not None:
            shared.set_calibration_file(calibration_reference, enabled)
        else:
            self.camera_calibration = candidate
        self.camera_calibration_file = str(calibration_path)
        return {
            "enabled": enabled,
            "filename": calibration_path.name,
            "quality_status": candidate.quality_status,
            "image_size": list(candidate.image_size) if candidate.image_size else None,
        }

    def _cleanup_failed_initialization(self):
        self.camera_initialized = False
        try:
            if self.pi_mode and getattr(self, "picam", None) is not None:
                self.picam.stop()
                self.picam.close()
        except Exception:
            logger.exception("Failed to clean up Picamera2 after initialization failure")
        try:
            cap = getattr(self, "cap", None)
            if cap is not None:
                cap.release()
        except Exception:
            logger.exception("Failed to clean up OpenCV camera after initialization failure")
        self.picam = None
        self.cap = None

    def setup_camera(self):
        if self.pi_mode:
            try:
                config_pi = self.picam.create_preview_configuration(
                    main={"size": (self.width, self.height), "format": "RGB888"},
                    queue=False,
                )
                self.picam.configure(config_pi)
                
                if getattr(self.config, "MODE", "") == "calibration":
                    # Calibration needs a well-exposed, high-contrast board across
                    # different positions. Keep runtime's fixed exposure policy
                    # unchanged and use automatic controls only for calibration.
                    self.picam.set_controls({
                        "AeEnable": bool(
                            getattr(
                                self.config,
                                "CALIBRATION_AUTO_EXPOSURE",
                                True,
                            )
                        ),
                        "AwbEnable": bool(
                            getattr(
                                self.config,
                                "CALIBRATION_AUTO_WB",
                                True,
                            )
                        ),
                    })
                else:
                    controls = {
                        "AeEnable": False,
                        "AwbEnable": False,
                        "ExposureTime": 10000,
                        "AnalogueGain": 6.0,
                    }
                    controls.update(getattr(self.config, "CAMERA_CONTROLS", {}) or {})
                    if controls.get("AeEnable") is True:
                        controls.pop("ExposureTime", None)
                        controls.pop("AnalogueGain", None)
                    self.picam.set_controls(controls)
                    self._dashboard_image_controls = controls
                
                self.picam.start()
                sleep(2)
                self.camera_initialized = True
                target_fps = getattr(
                    self.config,
                    "CAMERA_FPS",
                    60.0,
                )
                self.set_frame_rate(target_fps)
                
            except Exception as e:
                logger.error(f"Picamera2 setup failed: {e}")
                self.camera_initialized = False
                raise

        else:
            if self.mode == "picam" and Picamera2 is None and not self.allow_picam_fallback:
                raise RuntimeError(
                    "Picamera2 is unavailable for CAMERA_MODE='picam'; "
                    "enable CAMERA_FALLBACK_TO_OPENCV to allow webcam fallback"
                )

            # OpenCV camera setup
            if getattr(self, 'cap', None) is None or not self.cap.isOpened():
                self.cap = self._open_opencv_capture()
                
            if not self.cap.isOpened():
                logger.error("Failed to open webcam (index 0)")
                raise RuntimeError("No webcam detected.")
                
            requested_fps = float(getattr(self.config, "CAMERA_FPS", 30.0))
            requested_fourcc = self.camera_fourcc
            if requested_fourcc and len(requested_fourcc) != 4:
                raise ValueError("CAMERA_FOURCC must be empty or a four-character code")
            open_params_used = bool(getattr(self, "_opencv_open_params_used", False))
            fourcc_accepted = None
            if requested_fourcc:
                if open_params_used:
                    fourcc_accepted = "open-params"
                else:
                    try:
                        fourcc_accepted = bool(self.cap.set(
                            cv2.CAP_PROP_FOURCC,
                            cv2.VideoWriter_fourcc(*requested_fourcc),
                        ))
                    except Exception:
                        logger.warning(
                            "OpenCV backend could not request camera FOURCC %s",
                            requested_fourcc, exc_info=True,
                        )
                        fourcc_accepted = False
            if open_params_used:
                width_accepted = "open-params"
                height_accepted = "open-params"
                fps_accepted = "open-params"
            else:
                width_accepted = bool(self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width))
                height_accepted = bool(self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height))
                fps_accepted = bool(self.cap.set(cv2.CAP_PROP_FPS, requested_fps))
            buffer_accepted = bool(self.cap.set(cv2.CAP_PROP_BUFFERSIZE, 1))
            self.requested_frame_rate = requested_fps
            for _ in range(5):
                ret, frame = self.cap.read()
                if ret and frame is not None:
                    self.camera_initialized = True
                    break
                sleep(0.1)
            if not self.camera_initialized:
                logger.error("Webcam test capture failed")
                raise RuntimeError("Webcam not functioning properly")
            def reported_property(property_id):
                try:
                    value = float(self.cap.get(property_id))
                    return value if value > 0 else None
                except Exception:
                    return None
            try:
                backend_name = self.cap.getBackendName()
            except Exception:
                backend_name = self.opencv_backend_name or "unknown"
            reported_width = reported_property(cv2.CAP_PROP_FRAME_WIDTH)
            reported_height = reported_property(cv2.CAP_PROP_FRAME_HEIGHT)
            reported_fps = reported_property(cv2.CAP_PROP_FPS)
            reported_fourcc = reported_property(cv2.CAP_PROP_FOURCC)
            reported_buffer = reported_property(cv2.CAP_PROP_BUFFERSIZE)
            self.opencv_backend_name = str(backend_name or self.opencv_backend_name or "unknown")
            self.reported_frame_rate = reported_fps
            fourcc_name = self._decode_fourcc(reported_fourcc)
            self.opencv_fourcc = fourcc_name
            request_path = "open-params" if open_params_used else "post-open-set"
            if requested_fourcc and fourcc_name != requested_fourcc:
                logger.warning(
                    "Camera backend %s did not negotiate requested FOURCC %s "
                    "(request_path=%s, request_status=%s, reported=%s); continuing with driver format",
                    self.opencv_backend_name, requested_fourcc,
                    request_path, fourcc_accepted, fourcc_name,
                )
            logger.info(
                "OpenCV camera configuration: backend=%s index=%s requested=%sx%s@%.2ffps "
                "fourcc=%s request_path=%s request_status(fourcc=%s,width=%s,height=%s,fps=%s,buffer=%s) "
                "reported=%sx%s@%sfps fourcc=%s buffer=%s",
                self.opencv_backend_name, self.usbcam_addr,
                self.width, self.height, requested_fps,
                requested_fourcc or "driver-default", request_path,
                fourcc_accepted if fourcc_accepted is not None else "n/a",
                width_accepted, height_accepted, fps_accepted, buffer_accepted,
                int(reported_width) if reported_width is not None else "unknown",
                int(reported_height) if reported_height is not None else "unknown",
                f"{reported_fps:.2f}" if reported_fps is not None else "unknown",
                fourcc_name,
                int(reported_buffer) if reported_buffer is not None else "unknown",
            )
    
    def get_frame_rate_limits(self):
        if getattr(self, "_shared_capture", None) is not None:
            return self._shared_capture.get_frame_rate_limits()
        if not self.pi_mode:
            return None
        controls = getattr(self.picam, "camera_controls", {})
        limits = controls.get("FrameDurationLimits")
        if limits is None or len(limits) < 2:
            return None
        min_duration = float(limits[0])
        max_duration = float(limits[1])
        if min_duration <= 0 or max_duration <= 0:
            return None
        return (
            1_000_000.0 / max_duration,
            1_000_000.0 / min_duration,
        )

    def set_frame_rate(self, fps):
        """Request a target camera capture rate in frames per second."""
        fps = float(fps)
        if fps <= 0:
            raise ValueError("fps must be greater than zero")

        if getattr(self, "_shared_capture", None) is not None:
            actual = self._shared_capture.set_frame_rate(fps)
            self.requested_frame_rate = actual
            if getattr(self, "config", None) is not None:
                setattr(self.config, "CAMERA_FPS", actual)
            self._capture_timestamps.clear()
            self.measured_frame_rate = None
            return

        if self.pi_mode:
            limits = self.get_frame_rate_limits()
            fps_was_clamped = False
            if limits is not None:
                min_fps, max_fps = limits
                if fps > max_fps:
                    logger.warning(
                        "Requested Picamera2 FPS %.2f exceeds the configured "
                        "camera-mode maximum of %.2f FPS; clamping to %.2f FPS.",
                        fps,
                        max_fps,
                        max_fps,
                    )
                    fps = max_fps
                    fps_was_clamped = True
                elif fps < min_fps:
                    raise ValueError(
                        f"requested Picamera2 FPS {fps:.2f} is below the "
                        f"configured camera-mode minimum of {min_fps:.2f} FPS "
                        f"(supported range: {min_fps:.2f}-{max_fps:.2f} FPS)"
                    )

            frame_duration_us = int(round(1_000_000.0 / fps))
            try:
                self.picam.set_controls({
                    "FrameDurationLimits": (
                        frame_duration_us,
                        frame_duration_us,
                    )
                })
            except Exception:
                logger.exception(
                    "Failed to set Picamera2 FrameDurationLimits to %.2f FPS",
                    fps,
                )
                raise
            self.requested_frame_rate = fps
            if fps_was_clamped and getattr(self, "config", None) is not None:
                # Keep the active config aligned with what the camera can apply.
                setattr(self.config, "CAMERA_FPS", fps)
            self._capture_timestamps.clear()
            self.measured_frame_rate = None
            return

        if not self.cap.isOpened():
            raise RuntimeError("OpenCV camera is not open")

        requested = self.cap.set(
            cv2.CAP_PROP_FPS,
            fps,
        )
        if not requested:
            logger.warning(
                "OpenCV backend did not accept requested camera FPS %.2f",
                fps,
            )
        self.requested_frame_rate = fps
        self._capture_timestamps.clear()
        self.measured_frame_rate = None

    def get_frame_rate(self):
        if self.measured_frame_rate is not None:
            return self.measured_frame_rate
        if self.pi_mode:
            return None
        try:
            value = float(
                self.cap.get(cv2.CAP_PROP_FPS)
            )
            return value if value > 0 else None
        except Exception:
            return None

    def capture_frame(self, with_resize=True):
        if getattr(self, "_shared_capture", None) is not None:
            handoff_started = time.monotonic()
            frame, frame_resized, state = self._shared_capture.capture_frame(
                with_resize=with_resize
            )
            handoff_duration_ms = (time.monotonic() - handoff_started) * 1000.0
            self.last_capture_valid = bool(state.get("valid") and frame is not None)
            self.last_capture_at = state.get("capture_at")
            self.last_capture_duration_ms = float(state.get("duration_ms") or 0.0)
            self.measured_frame_rate = state.get("fps")
            self._last_capture_stage_timings_ms = dict(state.get("stage_timings_ms") or {})
            self.consecutive_failures = int(state.get("failures") or 0)
            self.frame_sequence = int(state.get("sequence") or 0)
            self.dropped_camera_frames = int(
                getattr(self._shared_capture, "frames_skipped", 0)
            )
            self.pi_mode = bool(state.get("pi_mode", self.pi_mode))
            metrics = getattr(self.config, "runtime_metrics", None)
            if metrics is not None:
                # camera is time spent inside the capture worker (capture,
                # undistort and resize); camera_wait is the parent-side wait
                # and shared-memory copy cost. frame_age shows staleness at use.
                metrics.record_camera(
                    self.last_capture_duration_ms, self.last_capture_valid
                )
                metrics.record_stage("camera_wait", float(state.get("handoff_wait_ms", 0.0) or 0.0))
                metrics.record_stage("camera_handoff_copy", float(state.get("handoff_copy_ms", 0.0) or 0.0))
                metrics.record_stage("camera_handoff_total", handoff_duration_ms)
                metrics.record_stage("camera_shared_publish_copy", float(state.get("shared_publish_copy_ms", 0.0) or 0.0))
                if bool(getattr(self.config, "PERFORMANCE", False)):
                    for stage_name, duration_ms in self._last_capture_stage_timings_ms.items():
                        metrics.record_stage(stage_name, duration_ms)
                if self.last_capture_at is not None:
                    metrics.record_stage(
                        "frame_age",
                        max(0.0, (time.monotonic() - self.last_capture_at) * 1000.0),
                    )
            if not self.last_capture_valid:
                return None, None
            return frame, frame_resized

        started = time.monotonic()
        frame = None
        frame_resized = None
        capture_at = None
        self._last_capture_stage_timings_ms = {}

        def finish(result_frame, result_resized, valid):
            completed_at = time.monotonic()
            self.last_capture_at = capture_at if valid and capture_at is not None else completed_at
            self.last_capture_duration_ms = max(
                0.0, (completed_at - started) * 1000.0
            )
            self.frame_sequence = int(getattr(self, "frame_sequence", 0)) + 1
            self.last_capture_valid = bool(valid)
            metrics = getattr(self.config, "runtime_metrics", None)
            if metrics is not None:
                metrics.record_camera(self.last_capture_duration_ms, valid)
            return result_frame, result_resized

        if not self.camera_initialized:
            logger.error("Camera not initialized")
            return finish(frame, frame_resized, False)

        try:
            read_started = self._start_capture_stage()
            try:
                if self.pi_mode:
                    frame = self.picam.capture_array()
                    ret = frame is not None
                else:
                    ret, frame = self.cap.read()
            finally:
                self._finish_capture_stage("camera_read", read_started)

            capture_at = time.monotonic()
            if self.pi_mode:
                if frame is None or frame.size == 0:
                    logger.warning("Picamera2 returned empty frame")
                    self.consecutive_failures += 1
                    return finish(frame, frame_resized, False)
            else:
                if not ret or frame is None:
                    logger.warning("OpenCV camera returned no frame")
                    self.consecutive_failures += 1
                    return finish(frame, frame_resized, False)

            undistort_started = self._start_capture_stage()
            frame = self.camera_calibration.undistort(frame)
            self._finish_capture_stage("camera_undistort", undistort_started)

            if with_resize:
                resize_started = self._start_capture_stage()
                if frame.shape[:2] != (self.resize_height, self.resize_width):
                    frame_resized = cv2.resize(
                        frame,
                        (self.resize_width, self.resize_height),
                        interpolation=cv2.INTER_AREA
                    )
                else:
                    frame_resized = frame
                self._finish_capture_stage("camera_resize", resize_started)

            self.consecutive_failures = 0
            self._capture_timestamps.append(capture_at)
            if len(self._capture_timestamps) >= 2:
                span = self._capture_timestamps[-1] - self._capture_timestamps[0]
                if span > 0:
                    self.measured_frame_rate = (
                        (len(self._capture_timestamps) - 1) / span
                    )
            return finish(frame, frame_resized, True)

        except Exception:
            self.consecutive_failures += 1
            logger.exception("Error capturing frame")
            return finish(frame, frame_resized, False)

    def release(self):
        self.camera_initialized = False
        self.last_capture_valid = False
        if getattr(self, "_shared_capture", None) is not None:
            capture = self._shared_capture
            self._shared_capture = None
            self.picam = None
            capture.close()
            return
        if self.pi_mode:
            try:
                self.picam.stop()
                self.picam.close()
            except Exception as e:
                logger.error(f"Error releasing Picamera2: {e}")
        else:
            try:
                self.cap.release()
            except Exception as e:
                logger.error(f"Error releasing OpenCV camera: {e}")
