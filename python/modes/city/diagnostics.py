"""City sensing and display while the motion path is inhibited."""
import logging
import time

import modes.city.config_city as config_city
from modes.city.config_city import SERVO_CENTER
from stream import publish_camera_frame_fallback, publish_debug_frame, publish_vision_debug
from vision.frame_health import is_camera_frame_obscured
from controller.physical_lane_policy import (
    clear_camera_obscured_state, maintain_camera_obscured_state,
)

logger = logging.getLogger(__name__)


class CityDiagnosticsMixin:
    def _run_inhibited_diagnostic_cycle(self, update_sign=True):
        """Refresh sensing/Stream while motion is gated; issue no actuator commands."""
        frame, frame_resized = self._capture_camera_frame(with_resize=True)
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
        result = self._detect_lane_or_hold(frame_resized, debug_frame)
        if result is None:
            # Keep the camera/dashboard alive while perception is recovering,
            # but never paint old lane geometry or mark the fallback as valid.
            # The hardware and host STOP gates remain latched.
            angle = int(getattr(config_city, "SERVO_CENTER", 95))
            result = {
                "steering_angle": angle,
                "error": 0.0,
                "lane_type": "none",
                "perception_valid": False,
                "crosswalk": False,
                "debug": {"combined": frame_resized},
                "diagnostic_status": "lane_perception_unavailable",
            }
            publish_vision_debug(config_city, result)
            self.fps.update()
            if config_city.STREAM or config_city.DEBUG:
                self.handle_debug_stream(
                    result,
                    frame_resized,
                    angle,
                    False,
                    "LANE PERCEPTION UNAVAILABLE — STOP HELD",
                    "LANE DATA UNAVAILABLE",
                )
            return True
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





    def _handle_camera_obscured_frame(self, frame):
        """Hold motion and publish diagnostics while the camera view is obscured."""
        result, angle = maintain_camera_obscured_state(
            self, config_city, frame
        )
        if result is not None:
            self.handle_debug_stream(
                result, frame, angle, False,
                "camera obscured; holding motion", ""
            )

    def _clear_camera_obscured_state(self):
        clear_camera_obscured_state(self, logger)
