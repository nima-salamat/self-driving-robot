"""City debug rendering and Stream output coordination."""
import logging
import os
import queue
import threading
import time
from functools import wraps

import cv2
import modes.city.config_city as config_city
from visualization.frame_telemetry import build_frame_telemetry, draw_frame_telemetry
from visualization.lane_debug_overlay import (
    normalize_display_frame, render_lane_debug_overlay, resolve_visual_steering_angle,
)

logger = logging.getLogger(__name__)
VIDEO_FPS = getattr(config_city, "VIDEO_FPS", 20)
VIDEO_CODEC = getattr(config_city, "VIDEO_CODEC", "mp4v")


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


class CityStreamingMixin:
    @staticmethod
    def _attach_auxiliary_debug_frame(result, debug_frame):
        """Forward annotated auxiliary-detector frames to the Stream renderer.

        Sign and AprilTag workers draw into the debug_frame passed to their
        asynchronous request. Their returned image used to be kept only in the
        local mode-loop variable, while _render_debug_stream reads
        result["debug"]["combined"]. Preserve draw_data so lane geometry is
        redrawn over this image by the normal presentation layer.
        """
        if not isinstance(result, dict) or debug_frame is None:
            return False
        if getattr(debug_frame, "size", 1) == 0:
            return False
        debug = result.get("debug")
        if not isinstance(debug, dict):
            debug = {}
            result["debug"] = debug
        debug["combined"] = debug_frame
        return True

    @staticmethod
    def _stream_viewer_is_active(now=None):
        """Return whether a dashboard client has requested a frame recently."""
        last_request = getattr(
            config_city, "stream_last_viewer_request_at", None
        )
        if last_request is None:
            return False
        try:
            last_request = float(last_request)
            idle_timeout = float(
                getattr(config_city, "STREAM_VIEWER_IDLE_TIMEOUT_S", 2.5)
            )
        except (TypeError, ValueError, OverflowError):
            return False
        if not (idle_timeout > 0):
            idle_timeout = 2.5
        now = time.monotonic() if now is None else float(now)
        age = now - last_request
        return 0.0 <= age <= idle_timeout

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
        preview_only = bool(
            config_city.STREAM
            and not config_city.DEBUG
            and not recording_active
            and not capture_requested
        )
        # The renderer used to work continuously whenever --stream was enabled,
        # even with no browser connected. A recent frame request is the demand
        # signal; a closed/backgrounded dashboard therefore costs no render CPU.
        if preview_only and not self._stream_viewer_is_active():
            return

        controller = getattr(self, "control", None)
        fps_counter = getattr(self, "fps", None)
        camera = getattr(self, "camera", None)
        telemetry_snapshot = {
            "applied_angle": getattr(controller, "last_angle", None),
            "processing_fps": getattr(fps_counter, "second_fps", None),
            "camera_fps": getattr(camera, "measured_frame_rate", None),
        }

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
                preview_fps = float(getattr(config_city, "STREAM_PREVIEW_FPS", 2.0))
            except (TypeError, ValueError, OverflowError):
                preview_fps = 2.0
            if not 1.0 <= preview_fps <= 8.3:
                preview_fps = 2.0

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
                angle, crosswalk, status, sign_text, telemetry_snapshot,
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

        if preview_only:
            # Preview rendering must never fall back into the real-time control
            # thread. A broken/missing renderer is a dashboard fault, not a
            # reason to stall camera acquisition or motor control.
            if not getattr(self, "_stream_renderer_unavailable_logged", False):
                logger.error(
                    "Asynchronous City Stream renderer is unavailable; "
                    "skipping preview rendering to protect the control loop."
                )
                self._stream_renderer_unavailable_logged = True
            return

        # On the transition to recording or a requested snapshot, finish any
        # queued preview first so the synchronous recording path stays ordered.
        if worker is not None and worker.is_alive() and render_queue is not None:
            render_queue.join()
        self._render_debug_stream(
            result, frame, angle, crosswalk, status, sign_text,
            telemetry=telemetry_snapshot,
        )

    def _stream_render_loop(self):
        # The preview is optional background work. On POSIX, give it a lower
        # scheduling priority so camera/lane/control threads win CPU time.
        try:
            os.nice(10)
        except (AttributeError, OSError):
            pass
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
    def _render_debug_stream(
        self, result, frame, angle, crosswalk, status, sign_text, telemetry=None
    ):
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
        if not isinstance(telemetry, dict):
            controller = getattr(self, "control", None)
            fps_counter = getattr(self, "fps", None)
            camera = getattr(self, "camera", None)
            telemetry = {
                "applied_angle": getattr(controller, "last_angle", None),
                "processing_fps": getattr(fps_counter, "second_fps", None),
                "camera_fps": getattr(camera, "measured_frame_rate", None),
            }
        controller_angle = telemetry.get("applied_angle")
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
        debug = result.get("debug") or {}
        display_source = debug.get("combined")
        if display_source is None:
            display_source = frame
        if display_source is None:
            return

        texts = build_frame_telemetry(
            config_city,
            processing_fps=telemetry.get("processing_fps"),
            camera_fps=telemetry.get("camera_fps"),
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
        display_frame = draw_frame_telemetry(display_source, texts)

        if config_city.DEBUG:
            if display_frame is not None:
                cv2.imshow("combined", display_frame)
            if frame is not None:
                cv2.imshow("frame", frame)

        if config_city.STREAM:
            if display_frame is None:
                return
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
