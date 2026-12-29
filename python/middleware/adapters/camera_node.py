"""Lifecycle-managed publisher node for the existing camera capture pipeline.

This node wraps an already configured camera object or a zero-argument factory.
It does not duplicate Picamera2/OpenCV setup. Capture runs on one dedicated
I/O thread; subscribers and all other middleware callbacks remain executor
owned. Frame payloads are copied by CameraFramePublisher by default so the
legacy shared-memory latest-frame slot cannot be overwritten under readers.
"""
from __future__ import annotations

import logging
import math
import threading
import time

from ..communication import SENSOR_LATEST
from ..core.clock import SystemClock
from ..core.node import LifecycleState, Node
from .camera import CameraFramePublisher

logger = logging.getLogger(__name__)


class CameraNode(Node):
    """Publish raw and resized frames while preserving the existing camera API.

    Pass the application's existing `Camera` instance to avoid changing its
    calibration, dimensions, FPS, controls or fallback behavior. Alternatively
    pass a zero-argument `camera_factory` to let configure/cleanup own it.
    """

    def __init__(
        self,
        name,
        bus,
        *,
        camera=None,
        camera_factory=None,
        raw_topic="~/image_raw",
        resized_topic="~/image_resized",
        qos=None,
        frame_id="camera_optical_frame",
        encoding=None,
        copy_payload=True,
        on_buffer_released=None,
        owns_camera=None,
        join_timeout_s=5.0,
        namespace="/",
        remappings=None,
    ):
        super().__init__(name, bus, namespace=namespace, remappings=remappings)
        if camera is not None and camera_factory is not None:
            raise ValueError("provide camera or camera_factory, not both")
        if camera is None and camera_factory is None:
            raise ValueError("an existing camera or camera_factory is required")
        if camera_factory is not None and not callable(camera_factory):
            raise TypeError("camera_factory must be callable")
        if (
            isinstance(join_timeout_s, bool)
            or not isinstance(join_timeout_s, (int, float))
            or not math.isfinite(join_timeout_s)
            or join_timeout_s <= 0
        ):
            raise ValueError("join_timeout_s must be a finite positive number")
        if owns_camera is None:
            owns_camera = camera_factory is not None
        if not isinstance(owns_camera, bool):
            raise TypeError("owns_camera must be bool")
        if camera_factory is not None and not owns_camera:
            raise ValueError("camera_factory resources must be owned by CameraNode")

        self.camera = camera
        self.camera_factory = camera_factory
        self.owns_camera = owns_camera
        self.join_timeout_s = float(join_timeout_s)
        self._publisher_options = {
            "raw_topic": raw_topic,
            "resized_topic": resized_topic,
            "qos": qos if qos is not None else SENSOR_LATEST,
            "frame_id": frame_id,
            "encoding": encoding,
            "copy_payload": copy_payload,
            "on_buffer_released": on_buffer_released,
        }
        self.frame_publisher = None
        self._last_camera_sequence = None
        self._capture_stop = threading.Event()
        self._capture_lock = threading.Lock()
        self._capture_thread = None
        self.frames_published = 0
        self.frames_skipped = 0
        self.capture_errors = 0
        self.last_error = None
        self._last_error_log_at = 0.0

    def on_configure(self):
        if self.camera is None:
            self.camera = self.camera_factory()
        if self.camera is None or not callable(getattr(self.camera, "capture_frame", None)):
            raise TypeError("camera must provide capture_frame(with_resize=True)")
        if hasattr(self.camera, "camera_initialized") and not self.camera.camera_initialized:
            raise RuntimeError("camera is not initialized")
        # Endpoints are created during configure so cleanup -> configure can
        # rebuild them after Node has deterministically released old resources.
        self._last_camera_sequence = None
        self.frame_publisher = CameraFramePublisher(self, **self._publisher_options)

    def on_activate(self):
        if self.camera is None:
            raise RuntimeError("camera is not configured")
        if self._capture_thread is not None and self._capture_thread.is_alive():
            raise RuntimeError("camera capture thread is already running")
        self._capture_stop.clear()
        self._capture_thread = threading.Thread(
            target=self._capture_loop,
            name=f"{self.name}-camera-capture",
            daemon=True,
        )
        self._capture_thread.start()

    def on_deactivate(self):
        self._stop_capture_thread()

    def on_cleanup(self):
        self._stop_capture_thread()
        if self.owns_camera:
            self._release_camera()
        self.frame_publisher = None

    def on_shutdown(self):
        self._stop_capture_thread()
        if self.owns_camera:
            self._release_camera()

    def on_error(self, error):
        self.last_error = f"{type(error).__name__}: {error}"
        logger.error("CameraNode %s entered error state: %s", self.name, self.last_error)

    def _capture_loop(self):
        # Node.activate() enables publishers after on_activate() returns.
        while not self._capture_stop.is_set():
            if (
                self.state == LifecycleState.ACTIVE
                and self.frame_publisher.raw_publisher.enabled
            ):
                break
            self._capture_stop.wait(0.001)

        while not self._capture_stop.is_set():
            try:
                receipt = self.capture_once()
                if receipt is None:
                    self._capture_stop.wait(0.005)
            except Exception as exc:
                self.capture_errors += 1
                if self.metrics is not None:
                    self.metrics.try_increment("camera.capture_errors")
                self.last_error = f"{type(exc).__name__}: {exc}"
                now = time.monotonic()
                if now - self._last_error_log_at >= 1.0:
                    logger.exception("CameraNode %s failed to publish a frame", self.name)
                    self._last_error_log_at = now
                self._capture_stop.wait(0.02)

    def capture_once(self):
        """Capture and publish one frame pair; useful for deterministic tests."""
        with self._capture_lock:
            if self.camera is None:
                raise RuntimeError("camera is not configured")
            if self.state != LifecycleState.ACTIVE or self._capture_stop.is_set():
                raise RuntimeError("camera node is not accepting capture work")
            if self.frame_publisher is None:
                raise RuntimeError("camera publishers are not configured")
            if not self.frame_publisher.raw_publisher.enabled:
                raise RuntimeError("camera publishers are not active")
            raw, resized = self.camera.capture_frame(with_resize=True)
            if hasattr(self.camera, "last_capture_valid") and not self.camera.last_capture_valid:
                self.frames_skipped += 1
                if self.metrics is not None:
                    self.metrics.try_increment("camera.frames_skipped")
                return None
            if raw is None:
                self.frames_skipped += 1
                if self.metrics is not None:
                    self.metrics.try_increment("camera.frames_skipped")
                return None
            source_sequence = getattr(self.camera, "frame_sequence", None)
            if source_sequence is not None:
                if source_sequence == self._last_camera_sequence:
                    self.frames_skipped += 1
                    return None
                self._last_camera_sequence = source_sequence
            timestamp_ns = self.bus.clock.now_ns()
            capture_at = getattr(self.camera, "last_capture_at", None)
            if (
                isinstance(self.bus.clock, SystemClock)
                and isinstance(capture_at, (int, float))
                and not isinstance(capture_at, bool)
                and math.isfinite(capture_at)
                and capture_at > 0
            ):
                timestamp_ns = int(capture_at * 1_000_000_000)
            receipt = self.frame_publisher.publish_capture(
                raw, resized, timestamp_ns=timestamp_ns
            )
            self.frames_published += 1
            self.last_error = None
            # A heartbeat means a fresh frame was actually published, not just
            # that the capture thread is spinning through failed reads.
            if self.context is not None:
                self.heartbeat()
            return receipt

    def _stop_capture_thread(self):
        self._capture_stop.set()
        thread = self._capture_thread
        if thread is not None and thread.is_alive():
            thread.join(self.join_timeout_s)
            if thread.is_alive():
                raise RuntimeError(
                    f"camera capture thread did not stop within {self.join_timeout_s:.2f}s; "
                    "the camera is deliberately not released while capture may still be running"
                )
        self._capture_thread = None

    def _release_camera(self):
        # Wait for an explicitly requested capture_once() to finish before
        # releasing the device, even when no background capture thread exists.
        if not self._capture_lock.acquire(timeout=self.join_timeout_s):
            raise RuntimeError(
                f"camera capture call did not finish within {self.join_timeout_s:.2f}s; "
                "the camera is deliberately not released while capture may still be running"
            )
        try:
            camera = self.camera
            if camera is not None:
                release = getattr(camera, "release", None)
                if callable(release):
                    release()
                self.camera = None
        finally:
            self._capture_lock.release()

    def diagnostics(self):
        thread = self._capture_thread
        return {
            "active": self.state.value == "active",
            "camera_initialized": bool(
                getattr(self.camera, "camera_initialized", self.camera is not None)
            ) if self.camera is not None else False,
            "capture_thread_alive": bool(thread and thread.is_alive()),
            "publisher_configured": self.frame_publisher is not None,
            "frames_published": self.frames_published,
            "frames_skipped": self.frames_skipped,
            "capture_errors": self.capture_errors,
            "last_error": self.last_error,
        }
