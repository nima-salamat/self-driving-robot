"""Race debug rendering and Stream output coordination."""
import logging
import time
from functools import wraps

import cv2
import modes.race.config_race as config_race
from visualization.frame_telemetry import build_frame_telemetry, draw_frame_telemetry
from visualization.lane_debug_overlay import (
    normalize_display_frame, render_lane_debug_overlay, resolve_visual_steering_angle,
)

logger = logging.getLogger(__name__)
VIDEO_FPS = getattr(config_race, "VIDEO_FPS", 20)
VIDEO_CODEC = getattr(config_race, "VIDEO_CODEC", "mp4v")


def _measure_stage(stage_name):
    def decorate(function):
        @wraps(function)
        def measured(self, *args, **kwargs):
            started = time.monotonic()
            try:
                return function(self, *args, **kwargs)
            finally:
                metrics = getattr(self, "metrics", None)
                if metrics is not None:
                    metrics.record_stage(stage_name, (time.monotonic() - started) * 1000.0)
        return measured
    return decorate


class RaceStreamingMixin:
    def handle_debug_stream(self, result, frame, angle, status, sign_text):
        if not (config_race.DEBUG or config_race.STREAM):
            return
        frame = normalize_display_frame(frame, config_race)
        controller = getattr(self, "control", None)
        fps_counter = getattr(self, "fps", None)
        camera = getattr(self, "camera", None)
        telemetry = {
            "applied_angle": getattr(controller, "last_angle", None),
            "processing_fps": getattr(fps_counter, "second_fps", None),
            "camera_fps": getattr(camera, "measured_frame_rate", None),
        }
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
        controller_angle = telemetry.get("applied_angle")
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
        debug = result.get("debug") or {}
        display_source = debug.get("combined")
        if display_source is None:
            display_source = frame
        if display_source is None:
            return

        texts = build_frame_telemetry(
            config_race,
            processing_fps=telemetry.get("processing_fps"),
            camera_fps=telemetry.get("camera_fps"),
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
        display_frame = draw_frame_telemetry(display_source, texts)

        if config_race.DEBUG:
            if display_frame is not None:
                cv2.imshow("combined", display_frame)
            if frame is not None:
                cv2.imshow("frame", frame)

        if config_race.STREAM:
            if display_frame is None:
                return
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
