import math
import threading
import time
from collections import deque


DEFAULT_WINDOW_SIZE = 240


class RuntimeMetrics:
    """Low-overhead runtime measurements for the control process."""

    _TIMERS = (
        "loop", "camera", "camera_read", "camera_undistort", "camera_resize",
        "perception", "control", "serial",
        "lane", "lane_bev", "lane_debug_copy", "lane_roi_setup",
        "lane_preprocess", "lane_crosswalk", "lane_select", "lane_tracking",
        "confidence", "sign_submit", "sign_consume",
        "sign_latency", "sign_input_age",
        "object", "apriltag", "traffic_light", "debug_stream", "stream_encode",
        "camera_wait", "camera_handoff_copy", "camera_handoff_total",
        "camera_shared_publish_copy", "frame_age", "rate_wait",
        "middleware_publish", "middleware_aux_submit", "middleware_wait",
    )

    def __init__(self, window_size=DEFAULT_WINDOW_SIZE):
        self.window_size = max(10, int(window_size))
        self._lock = threading.RLock()
        self._started_at = time.monotonic()
        self._timings = {
            name: deque(maxlen=self.window_size)
            for name in self._TIMERS
        }
        self._counters = {
            "frames": 0,
            "loop_iterations": 0,
            "camera_failures": 0,
            "perception_failures": 0,
            "serial_failures": 0,
            "serial_commands": 0,
        }
        self._last = {
            "loop_started_at": None,
            "frame_at": None,
            "serial_command_at": None,
            "camera_at": None,
            "perception_at": None,
            "last_perception_valid": None,
        }

    def _record_timing(self, name, duration_ms):
        if name not in self._timings:
            return
        duration_ms = max(0.0, float(duration_ms))
        with self._lock:
            self._timings[name].append(duration_ms)

    def record_loop(self, duration_ms):
        """Record one outer control-loop iteration, not a processed camera frame."""
        with self._lock:
            self._counters["loop_iterations"] += 1
            self._last["loop_started_at"] = time.monotonic()
        self._record_timing("loop", duration_ms)

    def record_camera(self, duration_ms, valid):
        with self._lock:
            self._last["camera_at"] = time.monotonic()
            if not valid:
                self._counters["camera_failures"] += 1
        self._record_timing("camera", duration_ms)

    def record_perception(self, duration_ms, valid):
        with self._lock:
            now = time.monotonic()
            self._counters["frames"] += 1
            self._last["frame_at"] = now
            self._last["perception_at"] = now
            self._last["last_perception_valid"] = bool(valid)
            if not valid:
                self._counters["perception_failures"] += 1
        self._record_timing("perception", duration_ms)

    def record_control(self, duration_ms):
        self._record_timing("control", duration_ms)

    def record_stage(self, name, duration_ms):
        """Record a named pipeline stage without changing the core counters."""
        self._record_timing(str(name), duration_ms)

    def record_serial(self, duration_ms, success):
        with self._lock:
            self._last["serial_command_at"] = time.monotonic()
            self._counters["serial_commands"] += 1
            if not success:
                self._counters["serial_failures"] += 1
        self._record_timing("serial", duration_ms)

    @staticmethod
    def _statistics(values):
        """Summarize a rolling sample with nearest-rank percentiles."""
        if not values:
            return {
                "count": 0,
                "mean_ms": 0.0,
                "min_ms": 0.0,
                "max_ms": 0.0,
                "p50_ms": 0.0,
                "p95_ms": 0.0,
                "p99_ms": 0.0,
            }

        ordered = sorted(values)
        count = len(ordered)

        def percentile(percent):
            index = min(count - 1, max(0, math.ceil(count * percent) - 1))
            return ordered[index]

        return {
            "count": count,
            "mean_ms": sum(ordered) / count,
            "min_ms": ordered[0],
            "max_ms": ordered[-1],
            "p50_ms": percentile(0.50),
            "p95_ms": percentile(0.95),
            "p99_ms": percentile(0.99),
        }

    def snapshot(self):
        now = time.monotonic()
        with self._lock:
            timing = {
                name: self._statistics(list(values))
                for name, values in self._timings.items()
            }
            counters = dict(self._counters)
            last = dict(self._last)

        last_frame_age_ms = None
        if last["frame_at"] is not None:
            last_frame_age_ms = max(0.0, (now - last["frame_at"]) * 1000.0)

        last_perception_age_ms = None
        if last["perception_at"] is not None:
            last_perception_age_ms = max(
                0.0, (now - last["perception_at"]) * 1000.0
            )

        last_serial_age_ms = None
        if last["serial_command_at"] is not None:
            last_serial_age_ms = max(0.0, (now - last["serial_command_at"]) * 1000.0)

        elapsed = max(0.0, now - self._started_at)
        avg_fps = counters["frames"] / elapsed if elapsed > 0 else 0.0

        return {
            "uptime_s": elapsed,
            "avg_fps": avg_fps,
            "counters": counters,
            "timing": timing,
            "last_frame_age_ms": last_frame_age_ms,
            "last_serial_command_age_ms": last_serial_age_ms,
            "last_perception_age_ms": last_perception_age_ms,
            "last_perception_valid": last["last_perception_valid"],
        }
