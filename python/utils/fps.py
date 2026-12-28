import logging
import time


logger = logging.getLogger(__name__)


class FPS:
    def __init__(self, config=None):
        self.config = config
        self.metrics = getattr(config, "runtime_metrics", None) if config is not None else None
        self._start_time = None
        self._num_frames = 0
        self.avg_fps = 0
        self.instant_fps = 0
        self.second_fps = 0
        self._last_frame_time = None
        self._last_period_time = None
        self._sec_start = None
        self._sec_frames = 0
        self._last_performance_log = None

    def start(self):
        """Start a clean measurement epoch; repeated runs must not inherit old samples."""
        now = time.monotonic()
        self._start_time = now
        self._num_frames = 0
        self.avg_fps = 0.0
        self.instant_fps = 0.0
        self.second_fps = 0.0
        self._last_frame_time = now
        self._last_period_time = None
        self._sec_start = now
        self._sec_frames = 0
        self._last_performance_log = None
        self._last_print = now
        return self

    def loop_update(self):
        """Record outer control-loop cadence without counting it as a vision frame."""
        now = time.monotonic()
        if self._last_period_time is not None and self.metrics is not None:
            self.metrics.record_loop((now - self._last_period_time) * 1000.0)
        self._last_period_time = now

        # A fast safety/STOP loop is not a fast perception pipeline. Clear live
        # processing-rate readings after a full second without a completed frame.
        if self._last_frame_time is not None and now - self._last_frame_time >= 1.0:
            self.instant_fps = 0.0
            self.second_fps = 0.0
            self._sec_frames = 0
            self._sec_start = now

    def update(self):
        """Record one completed perception cycle, not just one while-loop iteration."""
        now = time.monotonic()

        dt = now - self._last_frame_time
        if dt > 0:
            self.instant_fps = 1.0 / dt
        self._last_frame_time = now

        self._num_frames += 1
        elapsed = now - self._start_time
        if elapsed > 0:
            self.avg_fps = self._num_frames / elapsed

        self._sec_frames += 1
        sec_elapsed = now - self._sec_start
        if sec_elapsed >= 1.0:
            self.second_fps = self._sec_frames / sec_elapsed
            self._sec_frames = 0
            self._sec_start = now

    def maybe_log_performance(self):
        if self.metrics is None or not getattr(self.config, "PERFORMANCE", False):
            return

        now = time.monotonic()
        if (
            self._last_performance_log is not None
            and now - self._last_performance_log < 1.0
        ):
            return

        self._last_performance_log = now
        snapshot = self.metrics.snapshot()
        timing = snapshot["timing"]
        rate_controller = getattr(self.config, "processing_rate_controller", None)
        rate = rate_controller.snapshot() if rate_controller is not None else None
        vision_rate = (
            " target_fps=%.1f vision_fps=%.1f vision_wait_ms=%.2f"
            % (rate["target_fps"], rate["achieved_fps"], rate["last_wait_ms"])
            if rate is not None
            else ""
        )
        logger.info(
            "performance: fps=%.1f loop_mean=%.2fms "
            "loop_p50=%.2fms loop_p95=%.2fms loop_p99=%.2fms loop_max=%.2fms "
            "camera_p50=%.2fms camera_p95=%.2fms camera_p99=%.2fms "
            "perception_p50=%.2fms perception_p95=%.2fms perception_p99=%.2fms "
            "control_p50=%.2fms control_p95=%.2fms control_p99=%.2fms "
            "serial_p50=%.2fms serial_p95=%.2fms serial_p99=%.2fms%s",
            self.second_fps,
            timing["loop"]["mean_ms"],
            timing["loop"]["p50_ms"],
            timing["loop"]["p95_ms"],
            timing["loop"]["p99_ms"],
            timing["loop"]["max_ms"],
            timing["camera"]["p50_ms"],
            timing["camera"]["p95_ms"],
            timing["camera"]["p99_ms"],
            timing["perception"]["p50_ms"],
            timing["perception"]["p95_ms"],
            timing["perception"]["p99_ms"],
            timing["control"]["p50_ms"],
            timing["control"]["p95_ms"],
            timing["control"]["p99_ms"],
            timing["serial"]["p50_ms"],
            timing["serial"]["p95_ms"],
            timing["serial"]["p99_ms"],
            vision_rate,
        )

        # Keep stage distributions on separate lines so the periodic output is
        # useful on the Pi without producing one oversized log entry.
        stage_groups = (
            ("performance camera stages", (
                "camera_read", "camera_undistort", "camera_resize",
                "camera_shared_publish_copy", "camera_handoff_copy",
            )),
            ("performance vision stages", (
                "lane", "lane_bev", "lane_debug_copy", "lane_roi_setup",
                "lane_preprocess", "lane_crosswalk", "lane_select", "lane_tracking",
                "confidence", "object", "apriltag", "traffic_light",
            )),
            ("performance sign stages", (
                "sign_submit", "sign_consume", "sign_latency", "sign_input_age",
            )),
            ("performance runtime stages", (
                "camera_wait", "camera_handoff_total", "frame_age",
                "rate_wait", "middleware_publish", "middleware_aux_submit",
                "middleware_wait", "debug_stream", "stream_encode",
            )),
        )
        for label, stage_names in stage_groups:
            stage_items = [
                f"{name}_p50_ms={timing[name]['p50_ms']:.2f} "
                f"{name}_p95_ms={timing[name]['p95_ms']:.2f} "
                f"{name}_p99_ms={timing[name]['p99_ms']:.2f}"
                for name in stage_names
                if name in timing and timing[name]["count"] > 0
            ]
            if stage_items:
                logger.info("%s: %s", label, " ".join(stage_items))

        robot = getattr(self.config, "runtime_robot", None)
        camera = getattr(robot, "camera", None)
        camera_fps = getattr(camera, "measured_frame_rate", None)
        runtime_execution = getattr(
            self.config, "RUNTIME_EXECUTION_CONFIG", None
        )
        camera_backend = getattr(runtime_execution, "camera_backend", None)
        if camera_backend not in {"in-process", "process"}:
            camera_backend = (
                "process"
                if getattr(camera, "_shared_capture", None) is not None
                else "in-process"
            )
        camera_alive = False
        if camera is not None and camera_backend == "process":
            shared_capture = getattr(camera, "_shared_capture", None)
            camera_process = (
                getattr(shared_capture, "_process", None)
                if shared_capture is not None else None
            )
            try:
                camera_alive = bool(
                    camera_process is not None and camera_process.is_alive()
                )
            except Exception:
                camera_alive = False
        elif camera is not None:
            camera_alive = bool(getattr(camera, "camera_initialized", False))
        capture_at = getattr(camera, "last_capture_at", None)
        frame_age_ms = (
            max(0.0, (time.monotonic() - capture_at) * 1000.0)
            if capture_at is not None
            else None
        )
        camera_skipped = getattr(camera, "dropped_camera_frames", 0)
        source_items = []
        if camera_fps is not None:
            source_items.append(f"camera_fps={float(camera_fps):.1f}")
        if frame_age_ms is not None:
            source_items.append(f"camera_frame_age_ms={frame_age_ms:.1f}")
        if camera is not None:
            source_items.extend((
                f"camera_backend={camera_backend}",
                f"camera_alive={camera_alive}",
                f"camera_skipped_frames={int(camera_skipped or 0)}",
            ))
            reported_fps = getattr(camera, "reported_frame_rate", None)
            requested_fps = getattr(camera, "requested_frame_rate", None)
            if reported_fps is not None:
                source_items.append(f"camera_reported_fps={float(reported_fps):.1f}")
            if requested_fps is not None:
                source_items.append(f"camera_requested_fps={float(requested_fps):.1f}")
            backend_name = getattr(camera, "opencv_backend_name", None)
            fourcc_name = getattr(camera, "opencv_fourcc", None)
            if backend_name:
                source_items.append(f"camera_api={str(backend_name).lower()}")
            if fourcc_name:
                source_items.append(f"camera_fourcc={str(fourcc_name)}")

        sign_worker = getattr(self.config, "sign_detector", None)
        if sign_worker is not None and callable(getattr(sign_worker, "status", None)):
            try:
                sign = sign_worker.status()
                kind = "process" if getattr(sign_worker, "multiprocess", False) else "thread"
                source_items.extend((
                    f"sign_worker={kind}",
                    f"sign_alive={bool(sign.get('worker_alive', False))}",
                    *(
                        [f"sign_intra_threads={int(sign['intra_op_num_threads'])}"]
                        if sign.get("intra_op_num_threads") is not None else []
                    ),
                    f"sign_queue={int(sign.get('queue_depth', 0) or 0)}",
                    f"sign_submitted={int(sign.get('submitted', 0) or 0)}",
                    f"sign_completed={int(sign.get('completed', 0) or 0)}",
                    f"sign_replaced={int(sign.get('replaced', 0) or 0)}",
                    f"sign_dropped={int(sign.get('dropped', 0) or 0)}",
                    f"sign_failures={int(sign.get('failures', 0) or 0)}",
                ))
                latency = sign.get("last_latency_ms")
                input_age = sign.get("last_result_input_age_s")
                if latency is not None:
                    source_items.append(f"sign_inference_ms={float(latency):.1f}")
                if input_age is not None:
                    source_items.append(f"sign_result_input_age_ms={float(input_age) * 1000.0:.1f}")
            except Exception:
                logger.debug("Could not collect sign-worker performance status", exc_info=True)
        if source_items:
            logger.info("performance sources: %s", " ".join(source_items))

    def stop(self):
        return self.avg_fps

    def __call__(self):
        return self.avg_fps

    def print_every_second(self, *values):
        now = time.monotonic()
        if not hasattr(self, "_last_print"):
            self._last_print = now
        if now - self._last_print >= 1.0:
            print(*values)
            self._last_print = now
