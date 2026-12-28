"""Shared lifecycle, scheduling and STOP-state behavior for physical modes.

City and Race deliberately keep their maneuver/perception strategies in their
own modules. This mixin contains only the stable physical-runtime primitives
that both modes implement identically.
"""
import threading


import logging
import math
import time

from middleware.pipeline import PerceptionRequestTimeout
from traffic_sign_detector.stop_hold import StopSignHold
from utils.processing_rate import DEFAULT_TARGET_FPS, ProcessingRateController


class PhysicalModeRuntimeMixin:
    """Small set of shared operations used by physical City and Race runtimes."""

    @property
    def runtime_config(self):
        """Return the configuration module owned by the concrete mode."""
        raise NotImplementedError("physical mode must provide runtime_config")

    @property
    def runtime_logger(self):
        return logging.getLogger(type(self).__module__)

    @property
    def runtime_processing_rate_factory(self):
        """Factory hook kept mode-overridable for settings and test injection."""
        return ProcessingRateController

    def _maintain_perception_safety_stop(self):
        """Latch Python motion and retry an unacknowledged firmware STOP at a bounded rate."""
        control = getattr(self, "control", None)
        logger = self.runtime_logger
        if control is None:
            logger.critical("Perception SAFE_STOP has no controller; motion cannot be gated.")
            return False

        now = time.monotonic()
        refresh_interval = max(
            0.05,
            float(
                getattr(
                    self.runtime_config,
                    "STOP_COMMAND_REFRESH_INTERVAL",
                    0.25,
                )
            ),
        )
        without_arduino = getattr(control, "without_arduino", False) is True
        connection = getattr(control, "connection", None)
        connected = without_arduino or bool(
            getattr(connection, "connected", False)
        )
        generation = getattr(connection, "connection_generation", None)

        try:
            gate_confirmed = bool(
                control.set_motion_inhibited(
                    True, reason="perception_safety_stop"
                )
            )
        except Exception:
            gate_confirmed = False
            logger.exception("Could not latch Python motion gate for perception SAFE_STOP")

        if not gate_confirmed:
            from controller.physical_lane_policy import stop_for_actuator_failure
            stop_for_actuator_failure(
                self, self.runtime_config, "Perception safety motion gate"
            )
            return False

        active = bool(getattr(self, "_perception_safety_stop_active", False))
        confirmed = bool(getattr(self, "_perception_safety_stop_confirmed", False))
        previous_generation = getattr(
            self, "_perception_safety_stop_generation", None
        )
        if active and generation == previous_generation:
            if connected and confirmed:
                return True
            last_attempt = getattr(
                self, "_perception_safety_stop_attempt_at", None
            )
            if last_attempt is not None and now - last_attempt < refresh_interval:
                return False

        self._perception_safety_stop_active = True
        if without_arduino:
            self._perception_safety_stop_confirmed = True
            self._perception_safety_stop_generation = None
            self._perception_safety_stop_attempt_at = now
            return True

        self._perception_safety_stop_attempt_at = now
        self._perception_safety_stop_generation = generation
        if not connected:
            stop_confirmed = False
        else:
            try:
                stop_confirmed = bool(
                    control.stop(reason="perception_safety_stop")
                )
            except Exception:
                stop_confirmed = False
                logger.exception("Firmware STOP raised during perception SAFE_STOP")

        self._perception_safety_stop_confirmed = stop_confirmed
        if stop_confirmed:
            if (
                not confirmed
                or generation != previous_generation
                or not active
            ):
                logger.warning(
                    "Perception safety STOP acknowledged; Python motion gate remains latched."
                )
            self._set_mode_runtime_fault(
                "perception_safety_stop",
                False,
                "Firmware STOP acknowledged; perception safety gate remains latched.",
            )
            return True

        self._set_mode_runtime_fault(
            "perception_safety_stop",
            True,
            "Perception safety STOP has not been acknowledged; Python motion remains inhibited.",
        )
        logger.critical(
            "Perception safety STOP is unconfirmed (connected=%s, generation=%s); "
            "Python motion gate remains latched and STOP will be retried no faster than %.0f ms.",
            connected,
            generation,
            refresh_interval * 1000.0,
        )
        return False

    def _release_perception_safety_stop(self):
        """Release a confirmed mode STOP, or perform the one-time startup MCU handshake."""
        if bool(getattr(self, "_mode_runtime_fault_auxiliary_perception_frame", False)):
            self._maintain_perception_safety_stop()
            return False

        control = getattr(self, "control", None)
        if control is None:
            return False

        stop_active = bool(
            getattr(self, "_perception_safety_stop_active", False)
        )
        startup_release_required = bool(
            getattr(control, "_motion_release_required", False)
        )
        if not stop_active and not startup_release_required:
            return True

        without_arduino = getattr(control, "without_arduino", False) is True
        if not without_arduino:
            # Firmware latches such as direct_motor_start are not transient
            # perception faults. In particular, "motion enable" clears the
            # direct-start latch, so never issue it as an automatic perception
            # recovery action. Require the explicit operator fault-recovery flow.
            fault_reader = getattr(control, "firmware_safety_faults", None)
            if callable(fault_reader):
                try:
                    firmware_faults = tuple(fault_reader())
                except Exception:
                    firmware_faults = ("status_unavailable",)
                    self.runtime_logger.exception(
                        "Could not read firmware safety faults before automatic lane resume"
                    )
                if firmware_faults:
                    self._set_mode_runtime_fault(
                        "firmware_safety_latch",
                        True,
                        "Automatic lane resume is blocked by latched Arduino safety faults: "
                        + ", ".join(str(item) for item in firmware_faults[:8])
                        + ". Use the operator-confirmed safety recovery flow after inspecting the robot.",
                    )
                    self._maintain_perception_safety_stop()
                    return False
                self._set_mode_runtime_fault(
                    "firmware_safety_latch",
                    False,
                    "No latched Arduino safety faults remain; perception recovery may release motion.",
                )
            connection = getattr(control, "connection", None)
            connected = bool(getattr(connection, "connected", False))
            generation = getattr(connection, "connection_generation", None)
            if (
                not connected
                or not bool(getattr(self, "_perception_safety_stop_confirmed", False))
                or generation != getattr(
                    self, "_perception_safety_stop_generation", None
                )
            ):
                if not self._maintain_perception_safety_stop():
                    return False

            now = time.monotonic()
            refresh_interval = max(
                0.05,
                float(
                    getattr(
                        self.runtime_config,
                        "STOP_COMMAND_REFRESH_INTERVAL",
                        0.25,
                    )
                ),
            )
            last_attempt = getattr(
                self, "_perception_safety_release_attempt_at", None
            )
            if (
                last_attempt is not None
                and now - last_attempt < refresh_interval
            ):
                return False
            self._perception_safety_release_attempt_at = now

        try:
            released = bool(
                control.set_motion_inhibited(
                    False, reason="perception_recovered"
                )
            )
        except Exception:
            released = False
            self.runtime_logger.exception(
                "Could not release motion gate after lane perception recovered"
            )

        if not released:
            self.runtime_logger.warning(
                "Perception recovered, but firmware did not confirm motion release; "
                "motion remains inhibited."
            )
            return False

        self._perception_safety_stop_active = False
        self._perception_safety_stop_confirmed = False
        self._perception_safety_stop_generation = None
        self._perception_safety_stop_attempt_at = None
        self._perception_safety_release_attempt_at = None
        self._set_mode_runtime_fault(
            "perception_safety_stop",
            False,
            "Lane perception recovered and motion release was confirmed.",
        )
        if without_arduino:
            self.runtime_logger.info(
                "Lane perception recovered; Python motion gate released (no Arduino configured)."
            )
        else:
            self.runtime_logger.info(
                "Lane perception recovered; firmware confirmed motion release."
            )
        return True


    def _runtime_camera_capture_worker_diagnostics(self):
        """Read camera execution health without taking ownership of capture."""
        camera = getattr(self, "camera", None)
        profile = getattr(
            self.runtime_config, "RUNTIME_EXECUTION_CONFIG", None
        )
        backend = getattr(profile, "camera_backend", "in-process")
        if camera is None:
            return {
                "state": "not_started",
                "available": False,
                "backend": backend,
            }

        if backend == "process":
            shared = getattr(camera, "_shared_capture", None)
            process = (
                getattr(shared, "_process", None)
                if shared is not None else None
            )
            if process is None:
                return {
                    "state": "not_attached",
                    "available": False,
                    "backend": backend,
                    "owner": "camera-child",
                }
            try:
                alive = bool(process.is_alive())
            except Exception:
                return {
                    "state": "unknown",
                    "available": False,
                    "backend": backend,
                    "owner": "camera-child",
                }
            return {
                "state": "running" if alive else "stopped",
                "available": alive,
                "backend": backend,
                "owner": "camera-child",
                "worker": {
                    "kind": "process",
                    "name": str(getattr(process, "name", "") or "")[:100],
                    "pid": getattr(process, "pid", None),
                },
                "frame_sequence": getattr(camera, "frame_sequence", None),
                "measured_fps": getattr(camera, "measured_frame_rate", None),
            }

        initialized = bool(getattr(camera, "camera_initialized", False))
        return {
            "state": "running" if initialized else "not_initialized",
            "available": initialized,
            "backend": backend,
            "owner": "mode-main",
            "worker": (
                {"kind": "mode-loop", "name": "main mode loop"}
                if initialized else None
            ),
            "frame_sequence": getattr(camera, "frame_sequence", None),
            "measured_fps": getattr(camera, "measured_frame_rate", None),
        }

    def _runtime_stream_renderer_worker_diagnostics(self):
        """Read the City preview renderer state; never start or join it here."""
        thread = getattr(self, "_stream_render_thread", None)
        if thread is None:
            return {
                "state": "not_started",
                "available": False,
                "owner": "city-stream-runtime",
            }
        alive = bool(thread.is_alive())
        return {
            "state": "running" if alive else "stopped",
            "available": alive,
            "owner": "city-stream-runtime",
            "worker": {
                "kind": "thread",
                "name": str(getattr(thread, "name", "") or "")[:100],
                "ident": getattr(thread, "ident", None),
            },
        }

    def _register_runtime_worker_diagnostics(self, pipeline):
        """Attach mode-owned worker snapshots to the pipeline's read-only registry."""
        registry = getattr(pipeline, "worker_registry", None)
        if registry is None:
            return

        profile = getattr(
            self.runtime_config, "RUNTIME_EXECUTION_CONFIG", None
        )
        camera_backend = getattr(profile, "camera_backend", "in-process")
        registry.register(
            "camera_capture",
            self._runtime_camera_capture_worker_diagnostics,
            component="Camera capture",
            backend=camera_backend,
            owner="mode-runtime",
            queue_policy=(
                "shared-memory-latest"
                if camera_backend == "process" else "mode-loop"
            ),
            critical=True,
        )
        # City has an independent, preview-only latest-frame renderer. Race
        # deliberately has no such worker; the same read-only report explains
        # that it was not started without inventing a worker.
        registry.register(
            "stream_renderer",
            self._runtime_stream_renderer_worker_diagnostics,
            component="Stream renderer",
            backend="thread",
            owner="CityStreamRuntime",
            queue_policy="latest-only",
            critical=False,
        )

    def _start_perception_middleware(self, processor, mode_name):
        """Start the physical camera-to-lane topic path."""
        # Unit/integration harnesses deliberately inject unittest.mock
        # processors. They are test doubles, not detector implementations,
        # and must not trigger the real physical Middleware graph at run() entry.
        if getattr(type(processor), "__module__", "") == "unittest.mock":
            return None

        from middleware.runtime_options import MiddlewareRuntimeOptions
        options = MiddlewareRuntimeOptions.from_config(self.runtime_config)
        if not options.enabled:
            self.runtime_logger.info(
                "Middleware disabled; using the legacy direct perception path."
            )
            return None

        pipeline = getattr(self, "_perception_middleware", None)
        if pipeline is not None and not pipeline.closed:
            return pipeline
        from middleware.adapters import PhysicalPerceptionPipeline
        pipeline = PhysicalPerceptionPipeline(
            processor,
            mode=mode_name,
            config=self.runtime_config,
            sign_worker=getattr(self, "_sign_worker", None),
            apriltag_detector=getattr(self, "apriltag_detector", None),
            traffic_light_detector=getattr(self, "traffic_light_detector", None),
            object_detector=getattr(self, "object_detector", None),
            arduino_connection=getattr(getattr(self, "control", None), "connection", None),
            telemetry_parser=getattr(getattr(self, "control", None), "parse_status_line", None),
            controller=getattr(self, "control", None),
            odometry=getattr(self, "odometry", None),
            request_timeout_s=options.request_timeout_s,
            options=options,
            runtime_fault_handler=self._queue_middleware_runtime_fault,
        )
        self._perception_middleware = pipeline
        self._register_runtime_worker_diagnostics(pipeline)
        self._last_camera_publish_receipt = None
        # The legacy API remains available, but sign requests/results now use
        # the dedicated middleware topics.
        self.sign_detector = pipeline.sign_client
        setattr(self.runtime_config, "sign_detector", self.sign_detector)
        setattr(self.runtime_config, "middleware_context", pipeline.context)
        return pipeline

    def _capture_camera_frame(self, with_resize=True):
        """Keep the legacy camera as sole capture owner and publish its frame."""
        control = getattr(self, "control", None)
        clear_safety_context = getattr(control, "set_motion_safety_context", None)
        if callable(clear_safety_context):
            # A previous frame must never authorize a later cycle which does
            # not produce a new, accepted lane observation.
            clear_safety_context(None)
        pipeline = getattr(self, "_perception_middleware", None)
        if pipeline is not None and not pipeline.closed:
            pipeline.close_async_frame("new camera capture supersedes previous frame")
        frame, resized = self.camera.capture_frame(with_resize=with_resize)
        self._last_camera_publish_receipt = None
        self._last_captured_frame = frame
        return frame, resized

    def _camera_capture_timestamp_ns(self):
        capture_at = getattr(getattr(self, "camera", None), "last_capture_at", None)
        if (
            isinstance(capture_at, (int, float))
            and not isinstance(capture_at, bool)
            and math.isfinite(float(capture_at))
            and capture_at > 0
        ):
            return int(float(capture_at) * 1_000_000_000)
        return None

    def _detect_lane(self, frame, debug_frame=None):
        """Consume the result published for the latest camera capture."""
        pipeline = getattr(self, "_perception_middleware", None)
        if pipeline is None or pipeline.closed:
            return self.vision.detect(frame, debug_frame)
        raw_frame = getattr(self, "_last_captured_frame", None)
        if (
            raw_frame is None
            or not bool(getattr(self.camera, "last_capture_valid", False))
        ):
            raise RuntimeError(
                "lane detection requested without a valid captured camera frame"
            )
        timestamp_ns = self._camera_capture_timestamp_ns()
        metrics = getattr(self, "metrics", None)
        measure_stages = bool(
            getattr(self.runtime_config, "PERFORMANCE", False) and metrics is not None
        )

        def start_stage():
            return time.perf_counter() if measure_stages else None

        def finish_stage(name, started_at):
            if started_at is not None:
                metrics.record_stage(
                    name, (time.perf_counter() - started_at) * 1000.0
                )

        publish_started = start_stage()
        try:
            receipt = pipeline.publish_capture(
                raw_frame, frame, timestamp_ns=timestamp_ns, debug_frame=debug_frame
            )
        finally:
            finish_stage("middleware_publish", publish_started)
        self._last_camera_publish_receipt = receipt

        auxiliary_started = start_stage()
        try:
            self._begin_async_perception_frame(
                pipeline, receipt, raw_frame, debug_frame
            )
        finally:
            finish_stage("middleware_aux_submit", auxiliary_started)

        wait_started = start_stage()
        try:
            return pipeline.detect(receipt, debug_frame=debug_frame)
        finally:
            finish_stage("middleware_wait", wait_started)

    def _begin_async_perception_frame(
        self, pipeline, receipt, raw_frame, debug_frame
    ):
        """Submit independent auxiliary detector requests before waiting for lanes."""
        if not bool(getattr(pipeline, "async_enabled", False)):
            return None

        from utils.roi_manager import crop_image
        from vision.apriltag import crop_debug_frame_roi

        config = self.runtime_config
        requests = {}
        hold_active = bool(
            getattr(getattr(self, "stop_hold", None), "active", False)
        )
        hold_detector = getattr(self, "stop_hold_detector_kind", None)
        use_apriltag = (
            hold_detector == "apriltag"
            if hold_active else bool(getattr(config, "WITH_APRILTAG", False))
        )
        if use_apriltag and pipeline.apriltag_client is not None:
            tag_frame = crop_image(
                raw_frame,
                getattr(config, "ST_TOP_ROI", 0.0),
                getattr(config, "ST_BOTTOM_ROI", 1.0),
                getattr(config, "ST_LEFT_ROI", 0.0),
                getattr(config, "ST_RIGHT_ROI", 1.0),
            )
            # ApriltagDetector draws marker IDs in coordinates relative to
            # the cropped tag image. Give its worker the matching ROI-sized
            # debug canvas; the mode merges that canvas back into the full frame
            # after consuming this same FrameKey's result.
            tag_debug_frame, _tag_debug_bounds = crop_debug_frame_roi(
                debug_frame,
                raw_frame,
                config,
                prefix="ST",
            )
            requests["apriltag"] = (tag_frame, tag_debug_frame)

        # Traffic-light inference is only relevant while a confirmed crosswalk
        # hold is active. It is intentionally not run on ordinary road frames.
        crossing_active = bool(getattr(self, "crosswalk_time_start", 0))
        if (
            crossing_active
            and not bool(getattr(self, "_crosswalk_hardcode_sent", False))
            and bool(getattr(config, "TRAFFIC_LIGHTS_ENABLED", False))
            and pipeline.traffic_light_client is not None
        ):
            wait_before_check = bool(
                getattr(config, "TRAFFIC_LIGHT_WAIT_BEFORE_CHECK", False)
            )
            elapsed = max(
                0.0, time.monotonic() - float(self.crosswalk_time_start)
            )
            dwell = max(0.0, float(getattr(config, "CROSSWALK_SLEEP", 0.0)))
            if not (wait_before_check and elapsed < dwell):
                requests["traffic_light"] = (raw_frame, None)

        if (
            not crossing_active
            and bool(getattr(config, "DETECT_OBJECT", False))
            and pipeline.object_client is not None
        ):
            object_frame = crop_image(
                raw_frame,
                getattr(config, "OBJ_TOP_ROI", 0.0),
                getattr(config, "OBJ_BOTTOM_ROI", 1.0),
                getattr(config, "OBJ_LEFT_ROI", 0.0),
                getattr(config, "OBJ_RIGHT_ROI", 1.0),
            )
            requests["object"] = (object_frame, None)

        if not requests:
            return None
        try:
            return pipeline.begin_async_frame(receipt, requests)
        except Exception:
            self.runtime_logger.exception(
                "Could not admit asynchronous detector work for frame %s",
                getattr(receipt, "sequence", None),
            )
            return None

    def _consume_auxiliary_perception_error(self):
        error = getattr(self, "_last_auxiliary_perception_error", None)
        if error is None:
            return False
        self._last_auxiliary_perception_error = None
        self._set_mode_runtime_fault(
            "auxiliary_perception_frame",
            True,
            (
                "A required auxiliary perception result was missing, stale, or "
                "failed. The current frame was discarded and motion remains stopped. "
                f"{type(error).__name__}: {error}"
            ),
        )
        self._maintain_perception_safety_stop()
        return True

    def _clear_auxiliary_perception_fault(self):
        self._set_mode_runtime_fault(
            "auxiliary_perception_frame",
            False,
            "A fresh auxiliary perception result was accepted for the current frame.",
        )

    def _current_camera_frame_key(self):
        """Return the last published camera key, or None outside that capture."""
        pipeline = getattr(self, "_perception_middleware", None)
        receipt = getattr(self, "_last_camera_publish_receipt", None)
        key_factory = getattr(pipeline, "frame_key_for_receipt", None)
        if pipeline is None or getattr(pipeline, "closed", True) or receipt is None:
            return None
        if not callable(key_factory):
            return None
        try:
            key = key_factory(receipt)
            return key.as_dict() if key is not None else None
        except Exception:
            self.runtime_logger.debug(
                "Could not resolve current camera FrameKey for auxiliary detector",
                exc_info=True,
            )
            return None

    def _trace_auxiliary_decision_consumed(
        self, detector_name, provenance, *, decision, details=None
    ):
        """Record how a mode consumed an already-correlated detector result."""
        if not isinstance(provenance, dict):
            return False
        frame_key = provenance.get("frame_key")
        if not isinstance(frame_key, dict):
            return False
        pipeline = getattr(self, "_perception_middleware", None)
        trace = getattr(pipeline, "trace", None)
        record = getattr(trace, "record", None)
        if not callable(record):
            return False
        event_details = {
            "frame_role": "decision_input_consumed",
            "detector": str(detector_name)[:32],
            "decision": str(decision)[:64],
        }
        request_sequence = provenance.get("detector_request_sequence")
        if isinstance(request_sequence, int) and not isinstance(request_sequence, bool):
            event_details["detector_request_sequence"] = request_sequence
        event_details.update(details if isinstance(details, dict) else {})
        runtime_context = getattr(pipeline, "context", None)
        clock = getattr(runtime_context, "clock", None)
        timestamp_ns = (
            clock.now_ns()
            if callable(getattr(clock, "now_ns", None))
            else time.monotonic_ns()
        )
        try:
            return bool(record(
                "detector_decision_consumed",
                frame_key=frame_key,
                stage=f"{detector_name}_decision",
                timestamp_ns=timestamp_ns,
                outcome=decision,
                details=event_details,
            ))
        except Exception:
            self.runtime_logger.debug(
                "Could not record auxiliary detector decision consumption",
                exc_info=True,
            )
            return False

    def _trace_sign_decision_consumed(
        self,
        request_id,
        sign_result,
        *,
        accepted,
        uncertain_stop_candidate=False,
        stop_seen=False,
        tag_id=None,
        phase=None,
        confidence_ok=None,
    ):
        """Link a mode's sign-filtering decision to the exact async worker input."""
        pipeline = getattr(self, "_perception_middleware", None)
        if pipeline is None or getattr(pipeline, "closed", True):
            return False
        sign_client = getattr(self, "sign_detector", None)
        key_reader = getattr(sign_client, "source_frame_key_for_request", None)
        if not callable(key_reader):
            return False
        try:
            frame_key = key_reader(request_id)
        except Exception:
            self.runtime_logger.debug(
                "Could not resolve sign decision FrameKey", exc_info=True
            )
            return False
        if not isinstance(frame_key, dict):
            return False

        trace = getattr(pipeline, "trace", None)
        record = getattr(trace, "record", None)
        if not callable(record):
            return False
        label = (
            sign_result.get("text", "")
            if isinstance(sign_result, dict) else ""
        )
        decision = (
            "accepted" if accepted
            else "uncertain_stop_candidate" if uncertain_stop_candidate
            else "rejected"
        )
        details = {
            "frame_role": "decision_input_consumed",
            "detector": "sign",
            "detector_request_id": request_id,
            "decision": decision,
            "accepted": bool(accepted),
            "uncertain_stop_candidate": bool(uncertain_stop_candidate),
            "stop_seen": bool(stop_seen),
            "label": str(label)[:64],
        }
        if isinstance(tag_id, int) and not isinstance(tag_id, bool):
            details["tag_id"] = tag_id
        if isinstance(phase, str):
            details["phase"] = phase[:32]
        if isinstance(confidence_ok, bool):
            details["confidence_ok"] = confidence_ok
        try:
            runtime_context = getattr(pipeline, "context", None)
            clock = getattr(runtime_context, "clock", None)
            timestamp_ns = (
                clock.now_ns()
                if callable(getattr(clock, "now_ns", None))
                else time.monotonic_ns()
            )
            return bool(record(
                "detector_decision_consumed",
                frame_key=frame_key,
                stage="sign_decision",
                timestamp_ns=timestamp_ns,
                outcome=decision,
                details=details,
            ))
        except Exception:
            self.runtime_logger.debug(
                "Could not record sign decision consumption", exc_info=True
            )
            return False

    def _detect_apriltag(self, frame, debug_frame=None):
        self._last_apriltag_provenance = None
        pipeline = getattr(self, "_perception_middleware", None)
        if pipeline is not None and not pipeline.closed and pipeline.apriltag_client is not None:
            frame_key = self._current_camera_frame_key()
            if pipeline.has_async_request("apriltag", frame_key):
                result = pipeline.take_async_result("apriltag", frame_key)
            else:
                result = pipeline.detect_apriltag(
                    frame, debug_frame,
                    timestamp_ns=self._camera_capture_timestamp_ns(),
                    source_frame_key=frame_key,
                )
            self._last_apriltag_provenance = (
                pipeline.apriltag_client.last_result_provenance
            )
            return result
        self._last_apriltag_provenance = None
        return self.apriltag_detector.detect(frame, debug_frame)

    def _detect_traffic_light(self, frame):
        self._last_traffic_light_provenance = None
        pipeline = getattr(self, "_perception_middleware", None)
        if pipeline is not None and not pipeline.closed and pipeline.traffic_light_client is not None:
            frame_key = self._current_camera_frame_key()
            if pipeline.has_async_request("traffic_light", frame_key):
                result = pipeline.take_async_result("traffic_light", frame_key)
            else:
                result = pipeline.detect_traffic_light(
                    frame,
                    timestamp_ns=self._camera_capture_timestamp_ns(),
                    source_frame_key=frame_key,
                )
            self._last_traffic_light_provenance = (
                pipeline.traffic_light_client.last_result_provenance
            )
            return result
        self._last_traffic_light_provenance = None
        detector = getattr(self, "traffic_light_detector", None)
        return detector.detect(frame) if detector is not None else (None, None)

    def _detect_object(self, frame):
        self._last_object_provenance = None
        pipeline = getattr(self, "_perception_middleware", None)
        if pipeline is not None and not pipeline.closed and pipeline.object_client is not None:
            frame_key = self._current_camera_frame_key()
            if bool(getattr(pipeline, "async_enabled", False)):
                if not pipeline.has_async_request("object", frame_key):
                    return None
                result = pipeline.take_async_result(
                    "object", frame_key, wait=False
                )
                if result is None:
                    return None
            else:
                result = pipeline.detect_object(
                    frame,
                    timestamp_ns=self._camera_capture_timestamp_ns(),
                    source_frame_key=frame_key,
                )
            self._last_object_provenance = (
                pipeline.object_client.last_result_provenance
            )
            return result
        detector = self.object_detector
        detected, percent, mask = detector.detect(frame)
        component = detector.localize(frame, mask)
        return detected, percent, component


    def _queue_middleware_runtime_fault(self, node_name, reason, affected=()):
        """Record a graph fault for the owning physical control thread.

        Supervisor and executor callbacks never write to the Arduino. They
        latch the host command gate and wake the mode thread, which owns STOP.
        """
        lock = getattr(self, "_middleware_fault_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._middleware_fault_lock = lock
        with lock:
            self._middleware_pending_fault = (
                str(node_name),
                str(reason),
                tuple(str(name) for name in affected),
            )
            event = getattr(self, "_middleware_fault_event", None)
            if event is None:
                event = threading.Event()
                self._middleware_fault_event = event
            event.set()

        # Latch the controller's host-side gate immediately. This method never
        # writes to Serial; the mode loop owns the correlated firmware STOP.
        control = getattr(self, "control", None)
        inhibit = getattr(control, "set_motion_inhibited", None)
        if callable(inhibit):
            try:
                inhibit(True, reason="middleware_critical_fault")
            except Exception:
                self.runtime_logger.exception(
                    "Could not latch host motion gate after middleware fault"
                )

    def _consume_middleware_runtime_fault(self):
        """Latch a graph failure and perform the physical STOP on the mode thread."""
        event = getattr(self, "_middleware_fault_event", None)
        latched = bool(getattr(self, "_middleware_runtime_fault_latched", False))
        if event is not None and event.is_set():
            lock = getattr(self, "_middleware_fault_lock", None)
            if lock is None:
                pending = getattr(self, "_middleware_pending_fault", None)
            else:
                with lock:
                    pending = getattr(self, "_middleware_pending_fault", None)
                    event.clear()
            self._middleware_runtime_fault_latched = True
            if pending is None:
                pending = ("middleware", "critical_runtime_deactivation", ())
            node_name, reason, affected = pending
            self._set_mode_runtime_fault(
                "middleware_critical_fault",
                True,
                (
                    f"Critical middleware runtime fault at {node_name}: {reason}; "
                    "physical motion is inhibited until a STOP is confirmed and the graph is restarted."
                ),
            )
            # Never clear a newly-arrived graph fault in the same control cycle.
            self._maintain_perception_safety_stop()
            return True

        if latched:
            pipeline = getattr(self, "_perception_middleware", None)
            context = getattr(pipeline, "context", None)
            supervisor = getattr(context, "supervisor", None)
            snapshot = supervisor.snapshot() if supervisor is not None else {}
            graph_restarted = (
                snapshot.get("started") is True
                and not bool(getattr(pipeline, "_requests_cancelled", True))
                and not bool(getattr(pipeline, "closed", True))
            )
            stop_confirmed = bool(
                getattr(self, "_perception_safety_stop_confirmed", False)
            )
            if graph_restarted and stop_confirmed:
                # A deliberate context.start() reactivated the full graph, and
                # the MCU has confirmed STOP. Keep the perception STOP latch
                # until a fresh lane result reaches the mode's normal release path.
                self._middleware_runtime_fault_latched = False
                self._set_mode_runtime_fault(
                    "middleware_critical_fault",
                    False,
                    "Middleware graph restarted with a confirmed STOP; waiting for a fresh lane result.",
                )
                return False
            self._maintain_perception_safety_stop()
            return True

        return False


    def _publish_lane_unavailable_debug(self, frame, debug_frame=None, *, status):
        """Keep the live camera/debug surface updating without inventing lane data."""
        config = self.runtime_config
        angle = int(getattr(config, "SERVO_CENTER", 95))
        result = {
            "steering_angle": angle,
            "error": 0.0,
            "lane_type": "none",
            "perception_valid": False,
            "crosswalk": False,
            "debug": {"combined": frame},
            "diagnostic_status": "lane_perception_unavailable",
        }
        try:
            from stream import publish_vision_debug
            publish_vision_debug(config, result)
            if bool(getattr(config, "STREAM", False)) or bool(
                getattr(config, "DEBUG", False)
            ):
                canvas = debug_frame if debug_frame is not None else frame
                is_city = type(self).__module__.startswith("modes.city.")
                if is_city:
                    self.handle_debug_stream(
                        result, canvas, angle, False, status,
                        "LANE DATA UNAVAILABLE",
                    )
                else:
                    self.handle_debug_stream(
                        result, canvas, angle, status,
                        "LANE DATA UNAVAILABLE",
                    )
        except Exception:
            self.runtime_logger.debug(
                "Could not publish fallback camera diagnostics after lane loss",
                exc_info=True,
            )
        return result

    def _city_relaxed_perception_test_enabled(self):
        """Return whether the explicitly opted-in City bench-test profile is active."""
        return (
            str(getattr(self.runtime_config, "MODE", "")).lower() == "city"
            and bool(getattr(
                self.runtime_config, "CITY_RELAXED_PERCEPTION_TEST", False
            ))
        )

    def _city_relaxed_perception_fallback(self, frame, debug_frame, reason):
        """Build a bounded fallback only when the current camera frame is fresh.

        This deliberately drops perception provenance for this test-only cycle;
        the controller's motion validator, serial readiness, MCU watchdog and
        firmware safety latches remain active. A stale/invalid camera frame is
        never eligible for this fallback.
        """
        if not self._city_relaxed_perception_test_enabled():
            return None

        camera = getattr(self, "camera", None)
        capture_at = getattr(camera, "last_capture_at", None)
        now = time.monotonic()
        try:
            max_age = float(getattr(
                self.runtime_config, "LANE_FRAME_MAX_AGE", 0.25
            ))
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(max_age) or not 0.05 <= max_age <= 1.0:
            return None
        if (
            camera is None
            or getattr(camera, "last_capture_valid", False) is not True
            or isinstance(capture_at, bool)
            or not isinstance(capture_at, (int, float))
            or not math.isfinite(float(capture_at))
            or now - float(capture_at) < 0
            or now - float(capture_at) > max_age
        ):
            return None

        control = getattr(self, "control", None)
        if control is None:
            return None
        angle = getattr(control, "last_angle", None)
        if angle is None:
            angle = getattr(control, "current_angle", None)
        if angle is None:
            angle = getattr(self.runtime_config, "SERVO_CENTER", 95)
        try:
            angle = int(angle)
        except (TypeError, ValueError, OverflowError):
            angle = int(getattr(self.runtime_config, "SERVO_CENTER", 95))

        context_setter = getattr(control, "set_motion_safety_context", None)
        if callable(context_setter):
            context_setter(None)

        was_active = bool(getattr(self, "_city_test_fallback_active", False))
        if not was_active:
            self.runtime_logger.warning(
                "City relaxed-perception test fallback active: %s; "
                "holding steering at %s with the configured low-speed cap. "
                "Camera freshness and Arduino/firmware interlocks remain enforced.",
                str(reason)[:180],
                angle,
            )
        self._city_test_fallback_active = True
        canvas = debug_frame if debug_frame is not None else frame
        return {
            "steering_angle": angle,
            "error": 0.0,
            "lane_type": "none",
            "perception_valid": False,
            "perception_quality": 0.0,
            "observed_lane_boundaries": 0,
            "line_tracking": {"state": "TEST_FALLBACK"},
            "crosswalk": False,
            "debug": {"combined": canvas},
            "diagnostic_status": "city_relaxed_perception_test_fallback",
            "test_fallback_reason": str(reason)[:180],
        }

    def _detect_lane_or_hold(self, frame, debug_frame=None):
        """Convert typed frame rejection/deadline outcomes into a confirmed safe hold.

        Only explicit middleware outcome types are recoverable here. Unexpected
        RuntimeErrors must remain visible as programming/runtime faults rather
        than being classified by matching human-readable exception text.
        """
        if self._consume_middleware_runtime_fault():
            self._publish_lane_unavailable_debug(
                frame, debug_frame, status="MIDDLEWARE FAULT — STOP HELD"
            )
            return None

        try:
            result = self._detect_lane(frame, debug_frame)
            safety_context = (
                result.pop("_middleware_safety_context", None)
                if isinstance(result, dict) else None
            )
            control = getattr(self, "control", None)
            context_setter = getattr(control, "set_motion_safety_context", None)
            if callable(context_setter):
                if not context_setter(safety_context):
                    fallback = self._city_relaxed_perception_fallback(
                        frame, debug_frame,
                        "lane observation provenance is unavailable or invalid",
                    )
                    if fallback is not None:
                        return fallback
                    self._set_mode_runtime_fault(
                        "motion_source_context",
                        True,
                        "The lane observation did not contain valid motion-safety provenance; motion remains held.",
                    )
                    self._maintain_perception_safety_stop()
                    self._publish_lane_unavailable_debug(
                        frame, debug_frame,
                        status="LANE PROVENANCE INVALID — STOP HELD",
                    )
                    return None
                if isinstance(safety_context, dict) and isinstance(
                    safety_context.get("frame_key"), dict
                ):
                    pipeline = getattr(self, "_perception_middleware", None)
                    trace = getattr(pipeline, "trace", None)
                    recorder = getattr(trace, "record", None)
                    if callable(recorder):
                        try:
                            recorder(
                                "control_input_accepted",
                                frame_key=safety_context["frame_key"],
                                stage="control_input",
                                outcome="accepted",
                                details={
                                    "lane_type": str(result.get("lane_type", "")),
                                    "perception_valid": bool(result.get("perception_valid", False)),
                                    "source_sequence": safety_context.get("sequence"),
                                    "source_timestamp_ns": safety_context.get("timestamp_ns"),
                                },
                            )
                        except Exception:
                            self.runtime_logger.debug(
                                "Could not record lane-to-control provenance",
                                exc_info=True,
                            )
            elif safety_context is not None:
                fallback = self._city_relaxed_perception_fallback(
                    frame, debug_frame,
                    "controller cannot validate lane observation provenance",
                )
                if fallback is not None:
                    return fallback
                self._set_mode_runtime_fault(
                    "motion_source_context",
                    True,
                    "Controller cannot accept middleware perception provenance; motion remains held.",
                )
                self._maintain_perception_safety_stop()
                self._publish_lane_unavailable_debug(
                    frame, debug_frame,
                    status="LANE PROVENANCE UNAVAILABLE — STOP HELD",
                )
                return None
        except (RuntimeError, TimeoutError) as exc:
            control = getattr(self, "control", None)
            context_setter = getattr(control, "set_motion_safety_context", None)
            if callable(context_setter):
                context_setter(None)
            if self._consume_middleware_runtime_fault():
                self._publish_lane_unavailable_debug(
                    frame, debug_frame, status="MIDDLEWARE FAULT — STOP HELD"
                )
                return None
            frame_rejected = (
                getattr(exc, "recoverable_perception_frame", False) is True
            )
            request_timed_out = isinstance(exc, PerceptionRequestTimeout)
            if not (request_timed_out or frame_rejected):
                raise

            fault_name = (
                "perception_frame_rejected"
                if frame_rejected else "perception_request_timeout"
            )
            fault_message = (
                "The lane frame was rejected as stale or superseded; "
                "motion is being held until a fresh frame is processed successfully."
                if frame_rejected
                else
                "Lane perception request timed out; motion is being held "
                "until a fresh frame is processed successfully."
            )
            if request_timed_out:
                worker = getattr(exc, "worker_diagnostics", None)
                if isinstance(worker, dict):
                    snapshot = {
                        key: worker.get(key)
                        for key in (
                            "state", "node_state", "queue_depth", "in_flight",
                            "last_error", "last_shutdown_error",
                        )
                    }
                    snapshot["worker"] = worker.get("worker")
                    executor = worker.get("executor_runner")
                    if isinstance(executor, dict):
                        snapshot["executor_runner"] = executor
                    fault_message += (
                        " Middleware lane-worker/executor snapshot: "
                        + repr(snapshot)[:1800]
                    )
            fallback = self._city_relaxed_perception_fallback(
                frame, debug_frame, fault_message
            )
            if fallback is not None:
                return fallback

            self._set_mode_runtime_fault(fault_name, True, fault_message)
            self._maintain_perception_safety_stop()
            self._publish_lane_unavailable_debug(
                frame,
                debug_frame,
                status=(
                    "LANE PERCEPTION TIMEOUT — STOP HELD"
                    if request_timed_out
                    else "LANE FRAME REJECTED — STOP HELD"
                ),
            )
            return None

        if self._consume_middleware_runtime_fault():
            control = getattr(self, "control", None)
            context_setter = getattr(control, "set_motion_safety_context", None)
            if callable(context_setter):
                context_setter(None)
            self._publish_lane_unavailable_debug(
                frame, debug_frame, status="MIDDLEWARE FAULT — STOP HELD"
            )
            return None

        if bool(getattr(self, "_city_test_fallback_active", False)):
            self._city_test_fallback_active = False
            self.runtime_logger.info(
                "City relaxed-perception test fallback ended; a new middleware lane observation was accepted."
            )
        self._set_mode_runtime_fault(
            "motion_source_context",
            False,
            "Lane observation provenance is valid for actuator freshness checks.",
        )
        self._set_mode_runtime_fault(
            "perception_request_timeout",
            False,
            "Lane perception recovered after a request timeout.",
        )
        self._set_mode_runtime_fault(
            "perception_frame_rejected",
            False,
            "A fresh lane frame was accepted after a previous frame rejection.",
        )
        return result

    def _shutdown_perception_middleware(self):
        """Stop the local graph before releasing camera resources."""
        pipeline = getattr(self, "_perception_middleware", None)
        if pipeline is None:
            return ()
        try:
            errors = pipeline.shutdown()
            for error in errors or ():
                self.runtime_logger.error(
                    "Perception middleware shutdown reported a cleanup error: %s",
                    error,
                )
            return errors
        finally:
            config = self.runtime_config
            runner = pipeline.context.runner
            runner_alive = bool(
                runner is not None and runner.snapshot()["thread_alive"]
            )
            async_runtime = getattr(pipeline, "async_runtime", None)
            async_alive = bool(
                async_runtime is not None
                and async_runtime.snapshot().get("thread_alive")
            )
            if pipeline.context.closed and not runner_alive and not async_alive:
                if getattr(config, "middleware_context", None) is pipeline.context:
                    delattr(config, "middleware_context")
                self._perception_middleware = None
            self._last_camera_publish_receipt = None
            self._last_captured_frame = None

    def _close_sign_detector(self):
        """Close the mode-owned worker only after middleware dispatch has stopped."""
        sign_detector = getattr(self, "sign_detector", None)
        if sign_detector is None:
            return True
        pipeline = getattr(self, "_perception_middleware", None)
        runner = getattr(getattr(pipeline, "context", None), "runner", None)
        if runner is not None and runner.snapshot()["thread_alive"]:
            self.runtime_logger.error(
                "Sign worker remains open because the middleware runner is still active"
            )
            return False
        async_runtime = getattr(pipeline, "async_runtime", None)
        if (
            async_runtime is not None
            and async_runtime.snapshot().get("thread_alive")
        ):
            self.runtime_logger.error(
                "Sign worker remains open because async perception coordination is still active"
            )
            return False
        return sign_detector.close()

    def _sleep_interruptible(self, seconds):
        event = getattr(self.runtime_config, "SHUTDOWN_EVENT", None)
        seconds = max(0.0, float(seconds))
        if event is None:
            time.sleep(seconds)
            return False
        return bool(event.wait(seconds))

    def _pace_control_loop(self):
        period = max(0.001, float(getattr(self.runtime_config, "CONTROL_PERIOD", 0.01)))
        self._next_control_time += period
        delay = self._next_control_time - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        else:
            self._next_control_time = time.monotonic()

    def _wait_for_processing_slot(self):
        """Wait for a new frame slot and preserve the existing rate metric."""
        started = time.monotonic()
        try:
            if not getattr(self, "processing_rate", None):
                self.processing_rate = self.runtime_processing_rate_factory(
                    getattr(
                        self.runtime_config,
                        "TARGET_PROCESSING_FPS",
                        DEFAULT_TARGET_FPS,
                    )
                )
                self.runtime_config.processing_rate_controller = self.processing_rate
            return self.processing_rate.wait_for_slot(
                getattr(self.runtime_config, "SHUTDOWN_EVENT", None)
            )
        finally:
            metrics = getattr(self, "metrics", None)
            if metrics is not None:
                metrics.record_stage("rate_wait", (time.monotonic() - started) * 1000.0)

    def _set_mode_runtime_fault(self, name, active, message):
        """Log fault transitions once and mirror them to the shared health monitor."""
        active = bool(active)
        state_attr = "_mode_runtime_fault_" + str(name)
        was_active = bool(getattr(self, state_attr, False))
        if active == was_active:
            return
        setattr(self, state_attr, active)
        health = getattr(self, "health", None)
        logger = self.runtime_logger

        # A stale frame can be followed by one fresh frame and another stale
        # frame when the Pi is CPU-saturated. Keep the health latch accurate,
        # but do not print an ERROR/INFO pair for every alternating frame.
        if name == "perception_frame_rejected":
            log_state = getattr(self, "_perception_rejection_fault_log_state", None)
            if not isinstance(log_state, dict):
                log_state = {"last_at": 0.0, "suppressed": 0}
                self._perception_rejection_fault_log_state = log_state
            now = time.monotonic()
            should_log = now - float(log_state.get("last_at", 0.0)) >= 5.0
            if should_log:
                suppressed = int(log_state.get("suppressed", 0) or 0)
                suffix = (
                    f" ({suppressed} repeated transitions suppressed)"
                    if suppressed else ""
                )
                if active:
                    logger.warning("%s%s", message, suffix)
                else:
                    logger.info("%s%s", message, suffix)
                log_state["last_at"] = now
                log_state["suppressed"] = 0
            else:
                log_state["suppressed"] = int(log_state.get("suppressed", 0) or 0) + 1
        elif active:
            logger.error("%s", message)
        else:
            logger.info("%s", message)

        if health is not None:
            if active:
                from utils.health import FaultSeverity

                health.set_fault(
                    name, True, severity=FaultSeverity.CRITICAL, message=message
                )
            else:
                health.set_fault(name, False)

    def _report_control_progress(self):
        """Renew the MCU motion lease only from a healthy physical control cycle."""
        control = getattr(self, "control", None)
        if control is None:
            return False
        if getattr(control, "without_arduino", False) is True:
            return True

        connection = getattr(control, "connection", None)
        reporter = getattr(connection, "report_control_progress", None)
        if callable(reporter):
            try:
                success = bool(reporter())
            except Exception:
                success = False
                self.runtime_logger.exception(
                    "Failed to renew the Arduino control-progress lease"
                )
        else:
            # A real enabled transport without the lease API must fail closed.
            success = not bool(getattr(connection, "enabled", False))

        self._set_mode_runtime_fault(
            "control_progress_watchdog",
            not success,
            (
                "Arduino control-progress lease could not be renewed; "
                "the MCU watchdog will inhibit motion."
                if not success
                else "Arduino control-progress lease is healthy."
            ),
        )
        return success

    def _read_physical_motion_status(self, limit=16):
        """Read fresh MCU ownership/ODOM telemetry and feed the shared odometer.

        The status bit is required to distinguish normal lane following from an
        Arduino-owned pulse route. A stale/missing status is not interpreted as
        proof that the MCU is idle.
        """
        control = getattr(self, "control", None)
        if control is None:
            return None, False
        if getattr(control, "without_arduino", False) is True:
            return None, True

        reader = getattr(control, "encoder_telemetry", None)
        if not callable(reader):
            return None, False
        try:
            samples = reader(limit=limit)
        except Exception:
            self.runtime_logger.exception("Could not read Arduino motion/encoder telemetry")
            return None, False
        if not isinstance(samples, (list, tuple)) or not samples:
            return None, False

        odometry = getattr(self, "odometry", None)
        if odometry is not None:
            for sample in samples:
                if isinstance(sample, dict) and sample.get("extended") is True:
                    try:
                        odometry.ingest(
                            sample, received_at=sample.get("received_at")
                        )
                    except Exception:
                        self.runtime_logger.exception("Could not ingest Arduino ODOM1 telemetry")
                        odometry.mark_discontinuity(
                            "malformed encoder telemetry during physical lane control"
                        )

        latest = samples[-1]
        received_at = latest.get("received_at") if isinstance(latest, dict) else None
        try:
            age = time.monotonic() - float(received_at)
        except (TypeError, ValueError, OverflowError):
            return latest, False
        fresh = math.isfinite(age) and 0.0 <= age <= 0.5
        previous_status = getattr(self, "_last_firmware_motion_status", None)
        previous_pulse_owned = bool(
            isinstance(previous_status, dict)
            and previous_status.get(
                "pulse_motion_owned", previous_status.get("doing_hardcode", False)
            )
        )
        current_pulse_owned = bool(
            latest.get("pulse_motion_owned", latest.get("doing_hardcode", False))
        )
        if current_pulse_owned or previous_pulse_owned or getattr(control, "last_angle", None) is None:
            # Firmware pulse routes can change the servo without a Python
            # set_angle ACK. Synchronize the controller's remembered angle
            # from the MCU's last servo command as ownership starts/ends. The
            # first fresh ODOM2 sample is also a valid fallback when no host
            # steering acknowledgement has ever been recorded.
            reported_servo = latest.get("servo")
            if (
                isinstance(reported_servo, int)
                and not isinstance(reported_servo, bool)
                and 0 <= reported_servo <= 180
            ):
                control.last_angle = int(reported_servo)
                control.current_angle = int(reported_servo)

        self._last_firmware_motion_status = latest
        self._last_firmware_motion_status_at = float(received_at)

        sequence_state = int(latest.get("sequence_state", 0) or 0)
        state_names = {
            0: "IDLE",
            1: "ACTIVE",
            2: "COMPLETED",
            3: "ABORTED",
        }
        motion_snapshot = {
            "fresh": bool(fresh),
            "sample_age_s": round(max(0.0, age), 3) if math.isfinite(age) else None,
            "pulse_motion_owned": bool(latest.get("pulse_motion_owned", latest.get("doing_hardcode", False))),
            "doing_hardcode": bool(latest.get("doing_hardcode", False)),
            "sequence_id": latest.get("sequence_id"),
            "sequence_state": state_names.get(sequence_state, "UNKNOWN"),
            "sequence_state_code": sequence_state,
            "total_steps": latest.get("hardcode_total_steps"),
            "completed_steps": latest.get("hardcode_completed_steps"),
            "current_step": latest.get("hardcode_current_step"),
            "queued_steps": latest.get("hardcode_queued_steps"),
            "remaining_steps": latest.get("hardcode_remaining_steps"),
            "active_step_target_pulses": latest.get("active_step_target_pulses"),
            "active_step_progress_pulses": latest.get("active_step_progress_pulses"),
            "active_step_remaining_pulses": latest.get("active_step_remaining_pulses"),
            "signed_pulses": latest.get("signed_pulses"),
            "raw_count": latest.get("raw_count"),
            "servo_command": latest.get("servo"),
        }
        setattr(self.runtime_config, "firmware_motion_status", motion_snapshot)
        return latest, fresh

    def _format_firmware_motion_status(self, sample):
        """Format live pulse ownership and hardcode progress for the video overlay."""
        if not isinstance(sample, dict):
            return "FIRMWARE PULSE MOTION · status unavailable"
        if sample.get("doing_hardcode") is True:
            completed = int(sample.get("hardcode_completed_steps", 0) or 0)
            total = int(sample.get("hardcode_total_steps", 0) or 0)
            current = int(sample.get("hardcode_current_step", 0) or 0)
            queued = int(sample.get("hardcode_queued_steps", 0) or 0)
            pulse_progress = int(sample.get("active_step_progress_pulses", 0) or 0)
            pulse_target = int(sample.get("active_step_target_pulses", 0) or 0)
            sequence_id = sample.get("sequence_id", "—")
            return (
                f"HARDCODE #{sequence_id} · completed {completed}/{total}"
                f" · current step {current}/{total} · queued {queued}"
                f" · step pulses {pulse_progress}/{pulse_target}"
            )
        progress = int(sample.get("active_step_progress_pulses", 0) or 0)
        target = int(sample.get("active_step_target_pulses", 0) or 0)
        return f"FIRMWARE PULSE MOTION · {progress}/{target} pulses"

    def _reset_lane_loss_pulse_recovery(self, reason="lane recovery reset"):
        self._lane_loss_pulse_recovery_latched = False
        recovery = getattr(self, "_lane_loss_pulse_recovery", None)
        if recovery is not None:
            recovery.reset()
        policy = getattr(self, "_physical_lane_policy", None)
        if policy is not None:
            policy.reset()
        status = {
            "state": "IDLE",
            "reason": str(reason),
            "progress_pulses": 0,
            "target_pulses": int(
                getattr(self.runtime_config, "LANE_LOSS_RECOVERY_PULSES", 20)
            ),
        }
        setattr(self.runtime_config, "lane_loss_recovery_diagnostics", status)
        self._set_mode_runtime_fault(
            "lane_loss_pulse_recovery", False,
            "Lane-loss pulse recovery was reset: " + str(reason),
        )

    def _advance_lane_loss_pulse_recovery(self, firmware_sample):
        """Advance the encoder-bounded recovery and own actuation while it is active."""
        from controller.lane_loss_recovery import PulseLaneLossRecovery
        from controller.physical_lane_policy import (
            handle_motor_command_result, stop_for_actuator_failure,
        )

        control = getattr(self, "control", None)
        config = self.runtime_config
        if control is None:
            return {
                "state": PulseLaneLossRecovery.FAILED,
                "reason": "no robot controller is available",
                "progress_pulses": 0,
                "target_pulses": 0,
                "steering_angle": None,
            }

        if bool(getattr(self, "_lane_loss_pulse_recovery_latched", False)):
            self._maintain_perception_safety_stop()
            return {
                "state": "LATCHED_STOP",
                "reason": "pulse recovery ended; waiting for fresh lane reacquisition",
                "progress_pulses": 0,
                "target_pulses": int(
                    getattr(config, "LANE_LOSS_RECOVERY_PULSES", 20)
                ),
                "steering_angle": getattr(control, "last_angle", None),
                "speed_pwm": 0,
            }

        recovery = getattr(self, "_lane_loss_pulse_recovery", None)
        if recovery is None:
            recovery = PulseLaneLossRecovery(config)
            self._lane_loss_pulse_recovery = recovery

        now = time.monotonic()
        if recovery.state == PulseLaneLossRecovery.IDLE:
            state = recovery.start(
                firmware_sample,
                last_acknowledged_angle=getattr(control, "last_angle", None),
                now=now,
            )
        else:
            state = recovery.update(firmware_sample, now=now)

        result = {
            "state": state,
            "reason": recovery.reason,
            "progress_pulses": recovery.progress_pulses,
            "target_pulses": recovery.target_pulses,
            "remaining_pulses": recovery.remaining_pulses,
            "steering_angle": recovery.steering_angle,
            "speed_pwm": recovery.speed_pwm,
        }

        if state == PulseLaneLossRecovery.ACTIVE:
            if not self._report_control_progress():
                stop_for_actuator_failure(
                    self, config, "Lane-loss recovery control-progress watchdog"
                )
                recovery.reset()
                self._maintain_perception_safety_stop()
                result["state"] = PulseLaneLossRecovery.FAILED
                result["reason"] = "Arduino control-progress lease could not be renewed"
            elif not control.release_motion():
                stop_for_actuator_failure(
                    self, config, "Lane-loss recovery motion release"
                )
                recovery.reset()
                self._maintain_perception_safety_stop()
                result["state"] = PulseLaneLossRecovery.FAILED
                result["reason"] = "Firmware did not confirm motion release"
            else:
                motor_ok = bool(control.set_speed(recovery.speed_pwm))
                handled = handle_motor_command_result(self, config, motor_ok)
                if not handled and getattr(control, "last_motor_interlock", None) != "front_sensor":
                    recovery.reset()
                    self._maintain_perception_safety_stop()
                    result["state"] = PulseLaneLossRecovery.FAILED
                    result["reason"] = "Arduino rejected the lane-loss recovery motor command"
                else:
                    config.lane_loss_recovery_diagnostics = dict(result)
                    return result

        if state == PulseLaneLossRecovery.HARD_CODE:
            recovery.reset()
            result["state"] = PulseLaneLossRecovery.HARD_CODE
            config.lane_loss_recovery_diagnostics = dict(result)
            return result

        if state in {PulseLaneLossRecovery.COMPLETE, PulseLaneLossRecovery.FAILED}:
            # One lane-loss episode gets one encoder-distance budget. Never
            # start another X-pulse blind drive on the next camera frame.
            self._lane_loss_pulse_recovery_latched = True
            recovery.reset()
            policy = getattr(self, "_physical_lane_policy", None)
            if policy is not None:
                policy.reset()
            self._maintain_perception_safety_stop()
            if state == PulseLaneLossRecovery.FAILED:
                self._set_mode_runtime_fault(
                    "lane_loss_pulse_recovery", True,
                    "Lane-loss pulse recovery failed; motion remains stopped. "
                    + str(result["reason"]),
                )
                self.runtime_logger.error(
                    "Lane-loss pulse recovery failed at %s/%s pulses: %s",
                    result["progress_pulses"], result["target_pulses"],
                    result["reason"],
                )
            else:
                self.runtime_logger.warning(
                    "Lane-loss pulse target reached (%s pulses); motion is held until lane reacquisition.",
                    result["target_pulses"],
                )
        config.lane_loss_recovery_diagnostics = dict(result)
        return result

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
            stop_confirmed = self._set_mcu_stop_latched(
                True,
                force=True,
                send_command=True,
            )
            self._set_mode_runtime_fault(
                "stop_sign_stop_unconfirmed",
                not stop_confirmed,
                (
                    "STOP-sign hold is active but firmware STOP is not acknowledged; "
                    "motion remains inhibited and STOP will be retried."
                    if not stop_confirmed
                    else "STOP-sign hold is active and firmware STOP was acknowledged."
                ),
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
                    self.runtime_config,
                    "STOP_COMMAND_REFRESH_INTERVAL",
                    0.25,
                )
            ),
        )

        inhibit = getattr(control, "set_motion_inhibited", None)
        logger = self.runtime_logger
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
                # A latched host-side hold is not proof that the MCU stopped.
                # Preserve the failed-ACK state until this serial generation
                # confirms STOPPED.
                return bool(
                    getattr(connection, "last_stop_acknowledged", True)
                )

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
        """Keep motion inhibited and retry STOP until the MCU confirms it."""
        control = getattr(self, "control", None)
        connection = getattr(control, "connection", None)
        stop_acknowledged = getattr(
            connection, "last_stop_acknowledged", None
        )
        # The configuration flag controls only periodic refreshes after a
        # confirmed STOP. It must never suppress recovery from a missing ACK.
        send_command = bool(
            getattr(self.runtime_config, "SEND_TRAFFIC_STOP_COMMAND", False)
            or stop_acknowledged is False
        )
        success = bool(
            self._set_mcu_stop_latched(True, send_command=send_command)
        )
        self._set_mode_runtime_fault(
            "stop_sign_stop_unconfirmed",
            not success,
            (
                "STOP-sign hold remains latched; waiting for a correlated MCU STOPPED ACK."
                if not success
                else "STOP-sign hold remains latched and the MCU STOP state is confirmed."
            ),
        )
        return success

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

    def _stop_actuators_before_teardown(self):
        """Issue the safety STOP before joining middleware or render workers."""
        control = getattr(self, "control", None)
        stop = getattr(control, "stop", None)
        if not callable(stop):
            self.runtime_logger.critical(
                "Runtime shutdown has no controller STOP operation."
            )
            return False
        try:
            acknowledged = stop(reason="runtime_shutdown") is True
        except Exception:
            acknowledged = False
            self.runtime_logger.exception(
                "Shutdown STOP raised before runtime teardown"
            )
        if not acknowledged:
            self.runtime_logger.critical(
                "Shutdown STOP was not acknowledged by firmware; "
                "motion remains inhibited while teardown continues."
            )
        return acknowledged

    def _shutdown_requested(self):
        event = getattr(self.runtime_config, "SHUTDOWN_EVENT", None)
        return bool(event is not None and event.is_set())
