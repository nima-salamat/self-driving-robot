"""Middleware lane-perception node and synchronous physical-mode bridge."""
from collections import OrderedDict
from dataclasses import replace
import logging
import math
import threading
import time
import uuid

import numpy as np

from ..communication import PERCEPTION_LATEST, SENSOR_LATEST
from ..core.node import Node
from ..messages import ArduinoTelemetry, ImageFrame, LanePerception, MessageHeader
from ..messages.schemas import create_schema_publisher, create_schema_subscription
from ..pipeline import (
    FrameKey, FreshnessGuard, PerceptionFrameRejected, PerceptionRequestTimeout,
    PipelineCoordinator,
)
from ..runtime import LatestFrameMailbox, WorkerManager, WorkerRegistry
from ..runtime.async_loop import (
    AsyncLoopRuntime, AsyncRuntimeBusy, AsyncRuntimeUnavailable,
)
from .async_perception import AsyncFrameSession
from ..runtime.process_pool import (
    ProcessPerceptionPool,
    build_detector_specs,
    resolve_process_pool_plan,
)
from ..runtime_options import MiddlewareRuntimeOptions
from .camera import CameraFramePublisher

logger = logging.getLogger(__name__)


class _PhysicalModeBridgeNode(Node):
    """Lifecycle hook that cancels synchronous mode waits on deactivation."""

    def __init__(self, name, bus, *, pipeline, namespace="/", remappings=None):
        super().__init__(name, bus, namespace=namespace, remappings=remappings)
        self.pipeline = pipeline

    def on_deactivate(self):
        # Notify the mode thread before waking any blocked synchronous detect()
        # call, so the control loop can issue STOP before returning to actuation.
        self.pipeline._notify_runtime_fault(
            self.fully_qualified_name,
            "mode bridge deactivated",
            (self.fully_qualified_name,),
        )
        self.pipeline._cancel_pending_requests("mode node deactivated")

    def on_activate(self):
        self.pipeline._reactivate_pending_requests()


class LanePerceptionNode(Node):
    """Run one existing lane processor from the camera image topic."""

    def __init__(
        self,
        name,
        bus,
        *,
        processor,
        config,
        frame_topic="/sensors/camera/image_resized",
        result_topic="/perception/lane",
        source_epoch=None,
        frame_qos=None,
        result_qos=None,
        pipeline_coordinator=None,
        trace_recorder=None,
        run_id=None,
        max_frame_age_ns=250_000_000,
        namespace="/",
        remappings=None,
    ):
        super().__init__(name, bus, namespace=namespace, remappings=remappings)
        if not callable(getattr(processor, "detect", None)):
            raise TypeError("processor must provide detect(frame, debug_frame=None)")
        if config is None:
            raise ValueError("mode config is required")
        if not isinstance(frame_topic, str) or not frame_topic:
            raise ValueError("frame_topic must be a non-empty string")
        if not isinstance(result_topic, str) or not result_topic:
            raise ValueError("result_topic must be a non-empty string")
        self.processor = processor
        self.config = config
        self.frame_topic = frame_topic
        self.result_topic = result_topic
        self.frame_qos = frame_qos if frame_qos is not None else SENSOR_LATEST
        self.result_qos = (
            result_qos if result_qos is not None else PERCEPTION_LATEST
        )
        self.pipeline_coordinator = pipeline_coordinator
        self.trace_recorder = trace_recorder
        self.run_id = run_id
        if (
            isinstance(max_frame_age_ns, bool)
            or not isinstance(max_frame_age_ns, int)
            or max_frame_age_ns < 1
        ):
            raise ValueError("max_frame_age_ns must be a positive integer")
        self.max_frame_age_ns = max_frame_age_ns
        self.source_epoch = source_epoch or uuid.uuid4().hex
        if not isinstance(self.source_epoch, str) or not self.source_epoch:
            raise ValueError("source_epoch must be a non-empty string")
        self.result_publisher = None
        self._frame_subscription = None
        self._debug_frames = OrderedDict()
        self._debug_results = OrderedDict()
        self._cancelled_sequences = OrderedDict()
        self._state_lock = threading.RLock()
        self._worker_condition = threading.Condition(self._state_lock)
        self._stopping = False
        self._worker_active = False
        self._worker_mailbox = LatestFrameMailbox()
        self._worker_manager = WorkerManager(
            self._worker_loop,
            name=f"lane-perception-{self.name}",
            wake=self._worker_mailbox.wake,
            shutdown_timeout_s=self._worker_shutdown_timeout_s(),
            daemon=True,
        )
        self._processing_sequence = None
        self._last_processing_sequence = None
        self._last_processing_started_at_ns = None
        self._last_processing_completed_at_ns = None
        self._last_processing_duration_ns = None
        self._last_processing_outcome = None
        self._last_frame_age_ns = None
        self._last_frame_rejection_log_at = 0.0
        self._frame_rejections_since_log = 0
        self._callback_error_handler = None
        self.last_processed_sequence = None
        self.last_error_sequence = None
        self.last_error = None

    @property
    def _worker_thread(self):
        """Compatibility view of the thread owned by WorkerManager."""
        return self._worker_manager.thread

    def worker_diagnostics(self):
        lifecycle = self._worker_manager.snapshot()
        mailbox = self._worker_mailbox.snapshot()
        thread = self._worker_manager.thread
        alive = bool(lifecycle.get("thread_alive"))
        with self._worker_condition:
            in_flight = self._processing_sequence is not None
            active = self._worker_active
            node_state = getattr(self.state, "value", str(self.state))
            processing = {
                "sequence": self._last_processing_sequence,
                "started_at_ns": self._last_processing_started_at_ns,
                "completed_at_ns": self._last_processing_completed_at_ns,
                "duration_ms": (
                    round(self._last_processing_duration_ns / 1_000_000.0, 3)
                    if self._last_processing_duration_ns is not None else None
                ),
                "outcome": self._last_processing_outcome,
                "frame_age_ms": (
                    round(self._last_frame_age_ns / 1_000_000.0, 3)
                    if self._last_frame_age_ns is not None else None
                ),
            }

        subscription = self._frame_subscription
        subscription_snapshot = None
        if subscription is not None:
            snapshot_reader = getattr(subscription, "snapshot", None)
            if callable(snapshot_reader):
                try:
                    subscription_snapshot = snapshot_reader()
                except Exception:
                    subscription_snapshot = {"snapshot_error": "subscription state unavailable"}

        if lifecycle.get("state") == "stopping":
            state = "stopping"
        elif alive and active and node_state == "active":
            state = "running"
        elif alive:
            state = "paused"
        elif node_state in {"unconfigured", "inactive"}:
            state = "not_started"
        elif node_state in {"error", "finalized"}:
            state = "error" if node_state == "error" else "stopped"
        else:
            state = "stopped"
        accepting = alive and active and node_state == "active"
        last_error = self.last_error or lifecycle.get("last_error")
        return {
            "state": state,
            "available": accepting,
            "accepting": accepting,
            "node_state": node_state,
            "thread_alive": alive,
            "worker": {
                "kind": "thread",
                "name": getattr(thread, "name", self._worker_manager.name),
                "ident": getattr(thread, "ident", None),
            } if thread is not None else None,
            "queue_depth": mailbox.get("pending", 0),
            "queue_capacity": mailbox.get("capacity", 1),
            "in_flight": in_flight,
            "processing": processing,
            "subscription": subscription_snapshot,
            "last_error": (
                f"{type(last_error).__name__}: {last_error}"[:512]
                if isinstance(last_error, BaseException)
                else str(last_error)[:512] if last_error is not None else None
            ),
            "last_shutdown_error": lifecycle.get("last_shutdown_error"),
            "lifecycle": lifecycle,
            "mailbox": mailbox,
        }

    def _worker_shutdown_timeout_s(self):
        raw_timeout = getattr(
            self.config, "MIDDLEWARE_WORKER_SHUTDOWN_TIMEOUT_S", 0.5
        )
        try:
            timeout = float(raw_timeout)
        except (TypeError, ValueError, OverflowError):
            timeout = 0.5
        if not math.isfinite(timeout) or timeout <= 0:
            timeout = 0.5
        return timeout

    def on_configure(self):
        self.result_publisher = create_schema_publisher(
            self, self.result_topic, LanePerception, qos=self.result_qos
        )
        self._frame_subscription = create_schema_subscription(
            self, self.frame_topic, ImageFrame, self._on_frame, qos=self.frame_qos
        )

    def _frame_key(self, header):
        if self.pipeline_coordinator is None or not self.run_id:
            return None
        try:
            return FrameKey(
                self.run_id, header.source_epoch, header.sequence
            )
        except (AttributeError, TypeError, ValueError):
            return None

    def set_debug_frame(self, sequence, debug_frame):
        """Attach the exact legacy debug canvas to its matching captured frame."""
        if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0:
            raise ValueError("sequence must be a non-negative integer")
        if debug_frame is None:
            return
        with self._state_lock:
            if self._stopping or not self._worker_active:
                return
            self._debug_frames[sequence] = debug_frame
            while len(self._debug_frames) > 4:
                self._debug_frames.popitem(last=False)

    def set_callback_error_handler(self, callback):
        self._callback_error_handler = callback

    def _mark_cancelled_locked(self, sequence):
        self._cancelled_sequences[sequence] = True
        active_sequence = self._processing_sequence
        if active_sequence in self._cancelled_sequences:
            self._cancelled_sequences.move_to_end(active_sequence)
        while len(self._cancelled_sequences) > 32:
            self._cancelled_sequences.popitem(last=False)

    def cancel_frame(self, sequence):
        with self._state_lock:
            self._mark_cancelled_locked(sequence)
            self._debug_frames.pop(sequence, None)
            self._debug_results.pop(sequence, None)

    def discard_frame(self, sequence):
        """Clear staged state when publication did not consume its sequence."""
        with self._state_lock:
            self._cancelled_sequences.pop(sequence, None)
            self._debug_frames.pop(sequence, None)
            self._debug_results.pop(sequence, None)
        if self._frame_subscription is not None:
            self._frame_subscription.discard_sequence(sequence)

    def is_cancelled(self, sequence):
        with self._state_lock:
            return (
                self._stopping
                or not self._worker_active
                or sequence in self._cancelled_sequences
            )

    def cancel_pending(self):
        with self._worker_condition:
            self._stopping = True
            self._debug_frames.clear()
            self._debug_results.clear()
            pending = self._worker_mailbox.clear()
            if pending is not None:
                self._mark_cancelled_locked(pending[0].header.sequence)
            if self._processing_sequence is not None:
                self._mark_cancelled_locked(self._processing_sequence)
            self._worker_condition.notify_all()
        self._worker_mailbox.wake()

    def reopen(self):
        with self._worker_condition:
            self._stopping = False
            # A detector call from the previous lifecycle generation may still
            # be returning. Keep that one sequence cancelled across reactivation.
            active_sequence = self._processing_sequence
            self._cancelled_sequences.clear()
            if active_sequence is not None:
                self._mark_cancelled_locked(active_sequence)
            self._worker_mailbox.reopen()
            self._worker_condition.notify_all()

    def take_debug_result(self, sequence):
        with self._state_lock:
            return self._debug_results.pop(sequence, None)

    def on_activate(self):
        self._start_worker()

    def on_deactivate(self):
        with self._worker_condition:
            self._worker_active = False
            self._worker_condition.notify_all()
        self._clear_pending()

    def on_cleanup(self):
        self._stop_worker()
        self._clear_pending()
        self.result_publisher = None
        self._frame_subscription = None

    def on_shutdown(self):
        self._stop_worker()

    def _start_worker(self):
        with self._worker_condition:
            self._worker_active = True
            self._worker_mailbox.reopen()
            self._worker_manager.start()
            self._worker_condition.notify_all()

    def _stop_worker(self):
        with self._worker_condition:
            self._worker_active = False
            pending = self._worker_mailbox.clear()
            if pending is not None:
                self._mark_cancelled_locked(pending[0].header.sequence)
            if self._processing_sequence is not None:
                self._mark_cancelled_locked(self._processing_sequence)
            self._worker_mailbox.close()
            self._worker_condition.notify_all()
        errors = self._worker_manager.stop(
            timeout_s=self._worker_shutdown_timeout_s()
        )
        if errors:
            raise RuntimeError(
                "Lane perception worker shutdown failed: " + "; ".join(errors)
            )

    def _log_expected_frame_rejection(self, exc, sequence):
        """Summarize expected freshness rejects instead of writing a traceback per frame."""
        reason = str(getattr(exc, "reason", None) or exc)
        if reason != "source_age_exceeded":
            logger.debug(
                "Lane frame %s was rejected by the perception pipeline: %s",
                sequence,
                reason,
            )
            return

        self._frame_rejections_since_log += 1
        now = time.monotonic()
        if now - self._last_frame_rejection_log_at < 5.0:
            return

        count = self._frame_rejections_since_log
        self._frame_rejections_since_log = 0
        self._last_frame_rejection_log_at = now
        age_ns = self._last_frame_age_ns
        age_ms = (
            max(0.0, float(age_ns) / 1_000_000.0)
            if isinstance(age_ns, (int, float))
            else None
        )
        logger.warning(
            "Lane frames are being rejected as stale (count=%d in the last "
            "5s, latest_sequence=%s, latest_age_ms=%s, max_age_ms=%.1f). "
            "Motion remains held until fresh perception recovers.",
            count,
            sequence,
            f"{age_ms:.1f}" if age_ms is not None else "unknown",
            self.max_frame_age_ns / 1_000_000.0,
        )

    def _worker_loop(self, stop_event):
        while not stop_event.is_set():
            pending = self._worker_mailbox.take(timeout=0.05)
            if stop_event.is_set():
                return
            if pending is None:
                # Liveness is renewed by the independent heartbeat thread, so
                # both idle and busy inference periods share one lease owner.
                continue

            image, debug_frame = pending
            sequence = image.header.sequence
            started_ns = time.monotonic_ns()
            try:
                frame_age_ns = max(
                    0, self.bus.clock.now_ns() - image.header.timestamp_ns
                )
            except Exception:
                frame_age_ns = None
            with self._worker_condition:
                if (
                    not self._worker_active
                    or self._stopping
                    or sequence in self._cancelled_sequences
                ):
                    self._mark_cancelled_locked(sequence)
                    continue
                self._processing_sequence = sequence
                self._last_processing_sequence = sequence
                self._last_processing_started_at_ns = started_ns
                self._last_processing_outcome = "running"
                self._last_frame_age_ns = frame_age_ns

            if self.metrics is not None:
                self.metrics.try_increment("perception.worker_frames_dequeued")
            outcome = "completed"
            try:
                self._process_frame(image, debug_frame)
                if self.last_error_sequence == sequence:
                    outcome = "failed"
                elif self.last_processed_sequence != sequence:
                    outcome = "cancelled_or_superseded"
            except PerceptionFrameRejected as exc:
                outcome = f"{type(exc).__name__}: {exc}"[:300]
                if self.metrics is not None:
                    self.metrics.try_increment(
                        "perception.worker_rejected_frames"
                    )
                self._log_expected_frame_rejection(exc, sequence)
            except Exception as exc:
                outcome = f"{type(exc).__name__}: {exc}"[:300]
                logger.exception(
                    "Lane perception worker failed for frame %s", sequence
                )
            finally:
                completed_ns = time.monotonic_ns()
                with self._worker_condition:
                    self._cancelled_sequences.pop(sequence, None)
                    self._last_processing_completed_at_ns = completed_ns
                    self._last_processing_duration_ns = max(0, completed_ns - started_ns)
                    self._last_processing_outcome = outcome
                    if self._processing_sequence == sequence:
                        self._processing_sequence = None
                    self._worker_condition.notify_all()

    def _on_frame(self, image):
        sequence = image.header.sequence
        replaced = None
        with self._worker_condition:
            if self.is_cancelled(sequence) or not self._worker_active:
                self._mark_cancelled_locked(sequence)
                return

            debug_frame = self._debug_frames.pop(sequence, None)
            admission = self._worker_mailbox.put((image, debug_frame))
            if not admission.accepted:
                self._mark_cancelled_locked(sequence)
                return
            replaced = admission.replaced
            if replaced is not None:
                replaced_sequence = replaced[0].header.sequence
                self._mark_cancelled_locked(replaced_sequence)
                self._debug_frames.pop(replaced_sequence, None)

        if replaced is not None:
            replaced_key = self._frame_key(replaced[0].header)
            if replaced_key is not None and self.pipeline_coordinator is not None:
                self.pipeline_coordinator.finish_frame(
                    replaced_key,
                    status="superseded",
                    reason=f"replaced by newer frame {sequence}",
                    timestamp_ns=self.bus.clock.now_ns(),
                )
            if self.metrics is not None:
                self.metrics.try_increment("perception.worker_dropped_frames")

        frame_key = self._frame_key(image.header)
        if frame_key is not None and self.pipeline_coordinator is not None:
            now_ns = self.bus.clock.now_ns()
            self.pipeline_coordinator.start_stage(
                frame_key, "lane_queue", timestamp_ns=now_ns
            )
            self.pipeline_coordinator.finish_stage(
                frame_key, "lane_queue", outcome="accepted",
                timestamp_ns=now_ns,
            )

    def _process_frame(self, image, debug_frame=None):
        sequence = image.header.sequence
        if self.is_cancelled(sequence):
            with self._state_lock:
                self._cancelled_sequences.pop(sequence, None)
            return
        started_ns = time.monotonic_ns()
        frame_key = self._frame_key(image.header)
        stage_started = False
        try:
            now_ns = self.bus.clock.now_ns()
            freshness = FreshnessGuard.check_header(
                image.header,
                now_ns=now_ns,
                max_age_ns=self.max_frame_age_ns,
            )
            if not freshness.fresh:
                if frame_key is not None and self.pipeline_coordinator is not None:
                    self.pipeline_coordinator.finish_frame(
                        frame_key, status="rejected", reason=freshness.reason,
                        timestamp_ns=now_ns,
                    )
                if self.trace_recorder is not None:
                    self.trace_recorder.record(
                        "frame_rejected", frame_key=frame_key,
                        timestamp_ns=now_ns, outcome=freshness.reason,
                        details={"age_ns": freshness.age_ns},
                    )
                raise PerceptionFrameRejected(
                    freshness.reason, sequence=sequence
                )
            if frame_key is not None and self.pipeline_coordinator is not None:
                self.pipeline_coordinator.start_stage(
                    frame_key, "lane_inference", timestamp_ns=now_ns
                )
                stage_started = True
            # Give the stateful legacy processor a writable working array.
            working_frame = np.array(image.data, copy=True, order="C")
            if debug_frame is None and (
                bool(getattr(self.config, "DEBUG", False))
                or bool(getattr(self.config, "STREAM", False))
            ):
                debug_frame = np.array(image.data, copy=True, order="C")
            result = self.processor.detect(working_frame, debug_frame)
            if self.is_cancelled(sequence):
                with self._state_lock:
                    self._cancelled_sequences.pop(sequence, None)
                return
            message_header = MessageHeader(
                timestamp_ns=image.header.timestamp_ns,
                sequence=sequence,
                frame_id=image.header.frame_id,
                source_node=self.fully_qualified_name,
                valid=True,
                source_epoch=self.source_epoch,
            )
            observation = LanePerception.from_result(message_header, result)
            with self._state_lock:
                if (
                    self._stopping
                    or not self._worker_active
                    or sequence in self._cancelled_sequences
                ):
                    return
                self._debug_results[sequence] = result.get("debug")
                while len(self._debug_results) > 4:
                    self._debug_results.popitem(last=False)
                matched = self.result_publisher.publish(observation)
                if matched < 1:
                    self._debug_results.pop(sequence, None)
                    raise RuntimeError(
                        f"no active subscriber accepted {self.result_topic}"
                    )
            self.last_processed_sequence = sequence
            self.last_error_sequence = None
            self.last_error = None
            if frame_key is not None and self.pipeline_coordinator is not None:
                self.pipeline_coordinator.finish_stage(
                    frame_key, "lane_inference", outcome="ok",
                    timestamp_ns=self.bus.clock.now_ns(),
                )
                stage_started = False
            if self.metrics is not None:
                self.metrics.try_increment("perception.frames_processed")
                self.metrics.try_increment(
                    "perception.working_copy_bytes", int(working_frame.nbytes)
                )
                self.metrics.try_observe_ns(
                    "perception.processing_duration_ns",
                    time.monotonic_ns() - started_ns,
                )
                self.metrics.try_increment(
                    "perception.valid_frames" if observation.perception_valid
                    else "perception.invalid_frames"
                )
            # Do not heartbeat from the inference thread: a healthy inference
            # call can outlive the supervisor lease. Liveness has its own thread.
        except Exception as exc:
            if stage_started and frame_key is not None and self.pipeline_coordinator is not None:
                self.pipeline_coordinator.finish_stage(
                    frame_key, "lane_inference", outcome="failed",
                    timestamp_ns=self.bus.clock.now_ns(),
                    details={"error": type(exc).__name__},
                )
                self.pipeline_coordinator.finish_frame(
                    frame_key, status="failed", reason=str(exc),
                    timestamp_ns=self.bus.clock.now_ns(),
                )
            self.last_error_sequence = sequence
            self.last_error = exc
            if self._callback_error_handler is not None:
                try:
                    self._callback_error_handler(sequence, exc)
                except Exception:
                    pass
            if self.metrics is not None:
                self.metrics.try_increment("perception.processing_errors")
                self.metrics.try_observe_ns(
                    "perception.processing_duration_ns",
                    time.monotonic_ns() - started_ns,
                )
            raise

    def on_error(self, error):
        self.last_error = error
        logger.error(
            "LanePerceptionNode %s failed: %s: %s",
            self.fully_qualified_name, type(error).__name__, error,
        )

    def _clear_pending(self):
        with self._worker_condition:
            self._debug_frames.clear()
            self._debug_results.clear()
            pending = self._worker_mailbox.clear()
            if pending is not None:
                self._mark_cancelled_locked(pending[0].header.sequence)
            if self._processing_sequence is not None:
                self._mark_cancelled_locked(self._processing_sequence)
            self._worker_condition.notify_all()
        self._worker_mailbox.wake()


class PhysicalPerceptionPipeline:
    """Process-local graph bridging physical capture and independent detectors.

    The legacy mode retains camera ownership and control-cycle ordering. Image
    detectors have independent lifecycle Nodes and typed request/result topics;
    the managed Executor thread dispatches callbacks while mode calls wait for
    their matching request result. Sign inference keeps its existing bounded
    async/process worker behind a topic facade.
    """

    def __init__(
        self, processor, *, mode, config, sign_worker=None,
        apriltag_detector=None, traffic_light_detector=None, object_detector=None,
        arduino_connection=None, telemetry_parser=None, controller=None, odometry=None,
        request_timeout_s=None, runtime_fault_handler=None, options=None,
    ):
        if mode not in {"city", "race"}:
            raise ValueError("mode must be 'city' or 'race'")
        if not callable(getattr(processor, "detect", None)):
            raise TypeError("processor must provide detect(frame, debug_frame=None)")
        if config is None:
            raise ValueError("mode config is required")
        if request_timeout_s is not None and (
            isinstance(request_timeout_s, bool)
            or not isinstance(request_timeout_s, (int, float))
            or not math.isfinite(float(request_timeout_s))
            or request_timeout_s <= 0
        ):
            raise ValueError("request_timeout_s must be finite and positive")
        if runtime_fault_handler is not None and not callable(runtime_fault_handler):
            raise TypeError("runtime_fault_handler must be callable or None")

        from ..core.context import MiddlewareContext
        if options is None:
            options = MiddlewareRuntimeOptions.from_config(config)
        if not isinstance(options, MiddlewareRuntimeOptions):
            raise TypeError("options must be MiddlewareRuntimeOptions")
        if not options.enabled:
            raise ValueError("cannot construct PhysicalPerceptionPipeline when middleware is disabled")
        if request_timeout_s is not None:
            options = replace(options, request_timeout_s=float(request_timeout_s))
        from .detectors import (
            AprilTagDetectionClient, AprilTagDetectionNode,
            ObjectDetectionClient, ObjectDetectionNode,
            SignDetectionClient, SignDetectionNode,
            TrafficLightDetectionClient, TrafficLightDetectionNode,
        )

        self.mode = mode
        self.config = config
        self.controller = controller
        self.options = options
        self.request_timeout_s = options.request_timeout_s
        self.async_enabled = bool(
            getattr(config, "ASYNC_PERCEPTION_ENABLED", False)
        )
        self.async_runtime = (
            AsyncLoopRuntime(max_pending=8) if self.async_enabled else None
        )
        self._async_session_lock = threading.RLock()
        self._active_async_session = None
        self.process_pool = None
        self.process_pool_startup_error = None
        self.process_pool_plan = None
        self.context = MiddlewareContext(
            trace_mode=options.trace_mode,
            trace_capacity=options.trace_capacity,
        )
        self.trace = self.context.trace
        self.run_id = uuid.uuid4().hex
        self.coordinator = PipelineCoordinator(
            trace=self.trace, max_frames=128
        )
        self._frame_keys = OrderedDict()
        self._frame_deadlines = OrderedDict()
        self._last_frame_timestamp_ns = None
        self._last_lane_result_at_ns = None
        self.context.parameters.set_safety_guard(
            self._safety_parameter_change_allowed
        )
        self.closed = False
        self.runtime_fault_handler = runtime_fault_handler
        self._observations = OrderedDict()
        self._observation_errors = OrderedDict()
        self._staged_debug_sequences = set()
        self._published_sequences = OrderedDict()
        self._latest_published_sequence = 0
        self._requests_cancelled = False
        self._hardware_telemetry = OrderedDict()
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._capture_lock = threading.Lock()
        self.raw_topic = "/sensors/camera/image_raw"
        self.resized_topic = "/sensors/camera/image_resized"
        self.result_topic = f"/perception/{mode}/lane"
        self.detector_nodes = {}
        self.worker_registry = WorkerRegistry()
        self.frame_qos = replace(
            SENSOR_LATEST,
            max_age_ns=options.max_frame_age_ns,
            max_queue_age_ns=options.max_queue_age_ns,
        )
        self._configure_auxiliary_process_pool({
            "apriltag": apriltag_detector,
            "traffic_light": traffic_light_detector,
            "object": object_detector,
        })

        try:
            self.camera_node = self.context.create_node(
                "camera", namespace="/sensors"
            )
            self.camera_frames = CameraFramePublisher(
                self.camera_node,
                raw_topic="~/image_raw",
                resized_topic="~/image_resized",
                qos=self.frame_qos,
                # Each capture returns fresh, owned arrays. FrameLease retains
                # them until every subscriber releases the image message.
                copy_payload=False,
                on_buffer_released=lambda _frame: None,
            )
            # The mode waits on a correlated response for this exact frame.
            # Do not let the generic topic queue silently discard a 100-250 ms
            # old lane sample before LanePerceptionNode can return a typed
            # PerceptionFrameRejected to that waiter. The worker performs the
            # authoritative 250 ms capture-age check immediately after dequeue.
            # Keep the queue one-deep/latest-only so it remains bounded.
            lane_input_qos = replace(
                self.frame_qos,
                max_age_ns=None,
                max_queue_age_ns=None,
            )
            # Lane results carry the original capture timestamp. The mode
            # waiter must receive even an over-age result so detect() can reject
            # it with FreshnessGuard instead of silently waiting for the
            # unrelated two-second request timeout.
            lane_result_qos = replace(
                PERCEPTION_LATEST,
                max_age_ns=None,
                max_queue_age_ns=None,
            )
            self.perception_node = self.context.create_node(
                "lane_detector",
                namespace=f"/perception/{mode}",
                node_class=LanePerceptionNode,
                node_options={
                    "processor": processor,
                    "config": config,
                    "frame_topic": self.resized_topic,
                    "result_topic": self.result_topic,
                    "frame_qos": lane_input_qos,
                    "result_qos": lane_result_qos,
                    "pipeline_coordinator": self.coordinator,
                    "trace_recorder": self.trace,
                    "run_id": self.run_id,
                    "max_frame_age_ns": options.max_frame_age_ns,
                },
                dependencies=(self.camera_node.fully_qualified_name,),
                # Lane inference is a request/response workload: a detector
                # may legitimately spend longer than a heartbeat period inside
                # OpenCV. Its per-frame request timeout, capture freshness and
                # physical SAFE_STOP policy are the liveness contract; a node
                # heartbeat would misclassify long compute as a dead worker.
                heartbeat_timeout_ns=None,
                critical=True,
            )

            self.sign_node = self.context.create_node(
                "detector",
                namespace="/perception/sign",
                node_class=SignDetectionNode,
                node_options={"worker": sign_worker},
                dependencies=(self.camera_node.fully_qualified_name,),
            )
            self.detector_nodes["sign"] = self.sign_node

            self.apriltag_node = None
            if apriltag_detector is not None:
                self.apriltag_node = self.context.create_node(
                    "detector",
                    namespace="/perception/apriltag",
                    node_class=AprilTagDetectionNode,
                    node_options={
                        "detector": apriltag_detector,
                        "request_topic": "/perception/apriltag/requests",
                        "max_frame_age_ns": options.max_frame_age_ns,
                        "process_pool": self._process_pool_for("apriltag"),
                        "latest_only": self.async_enabled,
                    },
                    dependencies=(self.camera_node.fully_qualified_name,),
                )
                self.detector_nodes["apriltag"] = self.apriltag_node

            self.traffic_light_node = None
            if traffic_light_detector is not None:
                self.traffic_light_node = self.context.create_node(
                    "detector",
                    namespace="/perception/traffic_light",
                    node_class=TrafficLightDetectionNode,
                    node_options={
                        "detector": traffic_light_detector,
                        "request_topic": "/perception/traffic_light/requests",
                        "max_frame_age_ns": options.max_frame_age_ns,
                        "process_pool": self._process_pool_for("traffic_light"),
                        "latest_only": self.async_enabled,
                    },
                    dependencies=(self.camera_node.fully_qualified_name,),
                )
                self.detector_nodes["traffic_light"] = self.traffic_light_node

            self.object_node = None
            if object_detector is not None:
                self.object_node = self.context.create_node(
                    "detector",
                    namespace="/perception/object",
                    node_class=ObjectDetectionNode,
                    node_options={
                        "detector": object_detector,
                        "request_topic": "/perception/object/requests",
                        "max_frame_age_ns": options.max_frame_age_ns,
                        "process_pool": self._process_pool_for("object"),
                        "latest_only": self.async_enabled,
                    },
                    dependencies=(self.camera_node.fully_qualified_name,),
                )
                self.detector_nodes["object"] = self.object_node

            dependencies = (
                self.perception_node.fully_qualified_name,
                *(node.fully_qualified_name for node in self.detector_nodes.values()),
            )
            self.mode_node = self.context.create_node(
                "runtime",
                namespace=f"/modes/{mode}",
                node_class=_PhysicalModeBridgeNode,
                node_options={"pipeline": self},
                dependencies=dependencies,
            )
            create_schema_subscription(
                self.mode_node, self.result_topic, LanePerception,
                self._receive_observation, qos=lane_result_qos,
            )

            self.sign_client = SignDetectionClient(
                self.mode_node, self.sign_node,
                request_topic="/perception/sign/requests",
                timeout_s=self.request_timeout_s,
            )
            self.apriltag_client = (
                AprilTagDetectionClient(
                    self.mode_node, self.apriltag_node,
                    request_topic="/perception/apriltag/requests",
                    timeout_s=self.request_timeout_s,
                    max_frame_age_ns=self.options.max_frame_age_ns,
                )
                if self.apriltag_node is not None else None
            )
            self.traffic_light_client = (
                TrafficLightDetectionClient(
                    self.mode_node, self.traffic_light_node,
                    request_topic="/perception/traffic_light/requests",
                    timeout_s=self.request_timeout_s,
                    max_frame_age_ns=self.options.max_frame_age_ns,
                )
                if self.traffic_light_node is not None else None
            )
            self.object_client = (
                ObjectDetectionClient(
                    self.mode_node, self.object_node,
                    request_topic="/perception/object/requests",
                    timeout_s=self.request_timeout_s,
                    max_frame_age_ns=self.options.max_frame_age_ns,
                )
                if self.object_node is not None else None
            )
            self.telemetry_node = None
            if (
                self.options.telemetry_enabled
                and arduino_connection is not None
                and bool(getattr(arduino_connection, "enabled", False))
                and callable(telemetry_parser)
            ):
                from .arduino_telemetry import (
                    ArduinoTelemetryNode, HARDWARE_TELEMETRY_QOS,
                )
                self.telemetry_node = self.context.create_node(
                    "telemetry",
                    namespace="/hardware/arduino",
                    node_class=ArduinoTelemetryNode,
                    node_options={
                        "connection": arduino_connection,
                        "parser": telemetry_parser,
                    },
                    dependencies=(self.mode_node.fully_qualified_name,),
                )
                create_schema_subscription(
                    self.mode_node, "/hardware/arduino/telemetry",
                    ArduinoTelemetry, self._receive_hardware_telemetry,
                    qos=HARDWARE_TELEMETRY_QOS,
                )
            self.runtime_state_node = None
            if controller is not None:
                from .runtime_state import RuntimeStateSnapshotNode
                self.runtime_state_node = self.context.create_node(
                    "state_snapshot",
                    namespace=f"/runtime/{mode}",
                    node_class=RuntimeStateSnapshotNode,
                    node_options={"controller": controller, "odometry": odometry},
                    dependencies=(self.mode_node.fully_qualified_name,),
                )
            self.perception_node.set_callback_error_handler(
                self._receive_perception_error
            )
            self.context.start()
            if self.async_runtime is not None:
                self.async_runtime.start()
            self.runner = self.context.start_runner(
                wakeup_mode=(
                    "event-wakeup"
                    if self.options.executor == "event-wakeup" else "polling"
                ),
            )
            self._register_worker_diagnostics()
        except Exception:
            if self.process_pool is not None:
                for error in self.process_pool.shutdown():
                    logger.error("Auxiliary process-pool startup cleanup: %s", error)
            cleanup_errors = self.context.shutdown()
            for error in cleanup_errors or ():
                logger.error("Middleware startup cleanup reported: %s", error)
            if self.async_runtime is not None:
                self.async_runtime.shutdown(timeout_s=2.0)
            self.closed = True
            raise

    def _configure_auxiliary_process_pool(self, detectors):
        """Resolve the opt-in pool from CPU availability and existing backends."""
        requested = bool(getattr(
            self.config, "AUXILIARY_DETECTOR_PROCESS_POOL_ENABLED", False
        ))
        detector_enabled = {
            "apriltag": bool(getattr(self.config, "WITH_APRILTAG", True)),
            "traffic_light": bool(getattr(
                self.config, "TRAFFIC_LIGHTS_ENABLED", True
            )),
            "object": bool(
                getattr(self.config, "DETECT_OBJECT", True)
                or getattr(
                    self.config, "ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED", False
                )
            ),
        }
        active_detectors = tuple(
            kind for kind, detector in detectors.items()
            if detector is not None and detector_enabled.get(kind, False)
        )
        execution = getattr(self.config, "RUNTIME_EXECUTION_CONFIG", None)
        camera_backend = getattr(
            execution,
            "camera_backend",
            "process" if bool(getattr(self.config, "MULTIPROCESS_CAMERA", False))
            else "in-process",
        )
        sign_backend = getattr(
            execution,
            "sign_backend",
            "process" if bool(getattr(self.config, "MULTIPROCESS_SIGN_DETECTOR", False))
            else "thread",
        )
        sign_threads = getattr(execution, "sign_intra_op_threads", None)
        if sign_threads is None:
            sign_threads = getattr(
                self.config, "MULTIPROCESS_SIGN_INTRA_OP_THREADS", None
            )
        if not sign_threads:
            sign_threads = 1
        max_workers = (
            getattr(
                self.config, "AUXILIARY_DETECTOR_PROCESS_POOL_MAX_WORKERS", None
            )
            if requested else None
        )
        self.process_pool_plan = resolve_process_pool_plan(
            requested=requested,
            active_detectors=active_detectors,
            camera_backend=camera_backend,
            sign_backend=sign_backend,
            sign_intra_op_threads=sign_threads,
            max_workers=max_workers,
        )
        if not self.process_pool_plan.enabled:
            if requested:
                logger.info(
                    "No auxiliary detector process-pool workers started (%s): "
                    "cpu_count=%d reserved=%d active_detectors=%s. Selected "
                    "camera_backend=%s sign_backend=%s run independently; "
                    "enable AprilTag, traffic-light or object detection to add "
                    "auxiliary process-pool workers. Lane tracking and control "
                    "remain in the main runtime.",
                    self.process_pool_plan.reason,
                    self.process_pool_plan.cpu_count,
                    self.process_pool_plan.reserved_cpu_slots,
                    ",".join(active_detectors) or "none",
                    camera_backend,
                    sign_backend,
                )
            return

        try:
            # The plan is mode/config aware. Do not initialize models for
            # disabled detectors: an unused detector must not consume RAM or
            # make an otherwise valid pool startup fail.
            active_specs = {
                kind: detectors[kind]
                for kind in active_detectors
                if kind in detectors and detectors[kind] is not None
            }
            specs = build_detector_specs(active_specs)
            if not specs:
                return
            startup_timeout_s = getattr(
                self.config,
                "AUXILIARY_DETECTOR_PROCESS_POOL_STARTUP_TIMEOUT_S",
                15.0,
            )
            self.process_pool = ProcessPerceptionPool(
                specs,
                max_workers=self.process_pool_plan.worker_count,
                task_timeout_s=min(
                    self.request_timeout_s,
                    self.options.max_frame_age_ns / 1_000_000_000,
                ),
                startup_timeout_s=startup_timeout_s,
            )
            logger.warning(
                "Experimental auxiliary process pool enabled: workers=%d/%d "
                "available CPUs (reserved=%d), detectors=%s. Lane tracking, "
                "control, STOP and Arduino serial remain in the main runtime.",
                self.process_pool_plan.worker_count,
                self.process_pool_plan.cpu_count,
                self.process_pool_plan.reserved_cpu_slots,
                ",".join(specs),
            )
        except Exception as exc:
            self.process_pool_startup_error = (
                f"{type(exc).__name__}: {exc}"
            )[:512]
            self.process_pool_plan = replace(
                self.process_pool_plan,
                enabled=False,
                worker_count=0,
                reason="startup_failed",
            )
            self.process_pool = None
            logger.warning(
                "Auxiliary process pool could not start; retaining the existing "
                "per-detector threads: %s",
                self.process_pool_startup_error,
                exc_info=True,
            )

    def _process_pool_for(self, detector_kind):
        """Return the pool only when this detector was included in its plan."""
        if self.process_pool is None:
            return None
        return (
            self.process_pool
            if detector_kind in self.process_pool.detector_specs else None
        )

    def _auxiliary_process_pool_diagnostics(self):
        plan = (
            self.process_pool_plan.snapshot()
            if self.process_pool_plan is not None else {}
        )
        if self.process_pool is None:
            return {
                **plan,
                "state": "thread_fallback",
                "available": False,
                "last_error": self.process_pool_startup_error,
            }
        return {
            **plan,
            **self.process_pool.snapshot(),
            "plan": plan,
            "startup_error": self.process_pool_startup_error,
        }

    def _safety_parameter_change_allowed(self, name, value, descriptor):
        """Permit protected parameter updates only after a confirmed safe hold."""
        controller = self.controller
        if controller is None:
            return False
        if getattr(controller, "current_pwm", None) != 0:
            return False
        if getattr(controller, "motion_inhibited", False) is not True:
            return False
        if getattr(controller, "_motion_release_required", False) is not True:
            return False

        ready = getattr(controller, "hardware_ready", None)
        if not callable(ready):
            return False
        try:
            return ready() is True
        except Exception:
            logger.exception(
                "Could not verify hardware readiness for safety parameter %s", name
            )
            return False

    def _notify_runtime_fault(self, node_name, reason, affected=()):
        """Notify the owning mode without crossing into the hardware thread."""
        callback = self.runtime_fault_handler
        if callback is not None:
            try:
                callback(node_name, reason, affected)
            except Exception:
                logger.exception("Physical mode fault notification failed")

    def _executor_worker_diagnostics(self):
        runner = getattr(self, "runner", None)
        if runner is None:
            return {"state": "not_started", "available": False}
        snapshot = dict(runner.snapshot())
        thread = getattr(runner, "_thread", None)
        if snapshot.get("running") is True:
            state = "running"
        elif snapshot.get("shutdown_timed_out") is True:
            state = "stopping"
        elif snapshot.get("thread_alive") is False:
            state = "stopped"
        else:
            state = "unknown"
        snapshot["state"] = state
        snapshot["available"] = bool(snapshot.get("thread_alive"))
        snapshot["worker"] = {
            "kind": "thread",
            "name": getattr(thread, "name", "middleware-executor"),
            "ident": getattr(thread, "ident", None),
        } if thread is not None else None
        return snapshot

    def _register_worker_diagnostics(self):
        self.worker_registry.register(
            "lane_perception",
            self.perception_node.worker_diagnostics,
            component="Lane perception",
            backend="thread",
            owner="LanePerceptionNode",
            queue_policy="latest-only",
            critical=True,
        )
        sign_backend = (
            "process"
            if bool(getattr(self.config, "MULTIPROCESS_SIGN_DETECTOR", False))
            else "thread"
        )
        self.worker_registry.register(
            "sign_inference",
            self.sign_node.worker_diagnostics,
            component="Traffic-sign inference",
            backend=sign_backend,
            owner="SignDetectionNode",
            queue_policy="latest-only",
            critical=False,
        )
        labels = {
            "apriltag": "AprilTag detection",
            "traffic_light": "Traffic-light detection",
            "object": "Object detection",
        }
        for name, node in self.detector_nodes.items():
            if name == "sign":
                continue
            provider = getattr(node, "worker_diagnostics", None)
            if callable(provider):
                self.worker_registry.register(
                    f"{name}_detector",
                    provider,
                    component=labels.get(name, name.replace("_", " ").title()),
                    backend=(
                        "process-pool"
                        if getattr(node, "process_pool", None) is not None
                        else "thread"
                    ),
                    owner=type(node).__name__,
                    queue_policy=(
                        "latest-only" if self.async_enabled else "bounded-fifo"
                    ),
                    critical=False,
                )
        self.worker_registry.register(
            "auxiliary_detector_process_pool",
            self._auxiliary_process_pool_diagnostics,
            component="Auxiliary detector process pool",
            backend=(
                "process-pool" if self.process_pool is not None else "thread-fallback"
            ),
            owner="PhysicalPerceptionPipeline",
            queue_policy="bounded-submissions",
            critical=False,
        )
        if self.async_runtime is not None:
            self.worker_registry.register(
                "async_perception",
                self.async_runtime.snapshot,
                component="Async perception coordinator",
                backend="asyncio",
                owner="AsyncLoopRuntime",
                queue_policy="bounded-futures",
                critical=False,
            )
        self.worker_registry.register(
            "middleware_executor",
            self._executor_worker_diagnostics,
            component="Middleware executor",
            backend="thread",
            owner="MiddlewareContext",
            queue_policy="cooperative-dispatch",
            critical=True,
        )

    def attach_sign_worker(self, worker):
        if self.closed:
            raise RuntimeError("physical perception pipeline is closed")
        self.sign_client.set_worker(worker)

    def _release_frame_tracking(self, sequence):
        """Remove terminal frame metadata without changing publication ordering."""
        with self._capture_lock:
            frame_key = self._frame_keys.pop(sequence, None)
            deadline_ns = self._frame_deadlines.pop(sequence, None)
        with self._condition:
            self._published_sequences.pop(sequence, None)
            self._observations.pop(sequence, None)
            self._observation_errors.pop(sequence, None)
            self._staged_debug_sequences.discard(sequence)
        return frame_key, deadline_ns

    def publish_capture(
        self, raw_frame, resized_frame=None, *, timestamp_ns=None, debug_frame=None,
    ):
        if self.closed:
            raise RuntimeError("physical perception pipeline is closed")
        with self._capture_lock:
            if self.closed:
                raise RuntimeError("physical perception pipeline is closed")
            with self._condition:
                if self._requests_cancelled:
                    raise RuntimeError("mode perception requests are deactivated")
            sequence = self.camera_frames.next_sequence
            captured_at_ns = (
                self.context.clock.now_ns()
                if timestamp_ns is None else timestamp_ns
            )
            frame_key = FrameKey(
                self.run_id, self.camera_frames.source_epoch, sequence
            )
            deadline_ns = captured_at_ns + int(
                self.request_timeout_s * 1_000_000_000
            )
            self.coordinator.begin_frame(
                frame_key, captured_at_ns=captured_at_ns,
                deadline_ns=deadline_ns,
            )
            self._frame_keys[sequence] = frame_key
            self._frame_deadlines[sequence] = deadline_ns
            while len(self._frame_keys) > 64:
                old_sequence, old_key = self._frame_keys.popitem(last=False)
                self._frame_deadlines.pop(old_sequence, None)
                self.coordinator.finish_frame(
                    old_key, status="superseded",
                    reason="frame tracking window exceeded",
                    timestamp_ns=self.context.clock.now_ns(),
                )
            if debug_frame is not None:
                self.perception_node.set_debug_frame(sequence, debug_frame)
            try:
                receipt = self.camera_frames.publish_capture(
                    raw_frame, resized_frame, timestamp_ns=captured_at_ns
                )
            except Exception as exc:
                self.perception_node.discard_frame(sequence)
                self._frame_keys.pop(sequence, None)
                self._frame_deadlines.pop(sequence, None)
                self.coordinator.finish_frame(
                    frame_key, status="failed", reason=str(exc),
                    timestamp_ns=self.context.clock.now_ns(),
                )
                raise
            if receipt.sequence != sequence:
                self.perception_node.discard_frame(sequence)
                self.perception_node.cancel_frame(receipt.sequence)
                self._frame_keys.pop(sequence, None)
                self._frame_deadlines.pop(sequence, None)
                self.coordinator.finish_frame(
                    frame_key, status="failed",
                    reason="camera sequence changed during publication",
                    timestamp_ns=self.context.clock.now_ns(),
                )
                raise RuntimeError("camera sequence changed during middleware publication")
            self._last_frame_timestamp_ns = captured_at_ns
            self._latest_published_sequence = max(
                self._latest_published_sequence, receipt.sequence
            )
            if debug_frame is not None:
                with self._condition:
                    self._staged_debug_sequences.add(sequence)
            with self._condition:
                self._published_sequences[sequence] = True
                while len(self._published_sequences) > 32:
                    self._published_sequences.popitem(last=False)
        self.trace.record(
            "camera_published",
            frame_key=frame_key,
            timestamp_ns=self.context.clock.now_ns(),
            details={
                "raw_subscribers": receipt.raw_subscribers,
                "resized_subscribers": receipt.resized_subscribers,
            },
        )
        if self.context.runner is not None:
            self.context.runner.wake()
        return receipt

    def detect(self, receipt, *, debug_frame=None):
        if self.closed:
            raise RuntimeError("physical perception pipeline is closed")
        if receipt is None or isinstance(getattr(receipt, "sequence", None), bool):
            raise TypeError("a camera publish receipt is required")

        sequence = receipt.sequence
        if receipt.resized_subscribers < 1:
            reason = "no perception subscriber accepted the resized frame"
            self.perception_node.discard_frame(sequence)
            frame_key, _deadline_ns = self._release_frame_tracking(sequence)
            if frame_key is not None:
                self.coordinator.finish_frame(
                    frame_key,
                    status="failed",
                    reason=reason,
                    timestamp_ns=self.context.clock.now_ns(),
                )
            raise RuntimeError(reason)

        cancelled = False
        superseded = False
        latest_sequence = self._latest_published_sequence
        with self._condition:
            cancelled = self._requests_cancelled
            if cancelled:
                self._observations.pop(sequence, None)
                self._observation_errors.pop(sequence, None)
                self._staged_debug_sequences.discard(sequence)
                self._published_sequences.pop(sequence, None)
            else:
                # The high-water mark is deliberately independent of the bounded
                # publication ring, so clearing an old terminal entry cannot make
                # an older receipt look current again.
                superseded = sequence < latest_sequence
                if superseded:
                    self._observations.pop(sequence, None)
                    self._observation_errors.pop(sequence, None)
                    self._staged_debug_sequences.discard(sequence)
                    self._published_sequences.pop(sequence, None)
                else:
                    debug_was_staged = sequence in self._staged_debug_sequences
                    self._staged_debug_sequences.discard(sequence)

        if cancelled:
            self.perception_node.cancel_frame(sequence)
            frame_key, _deadline_ns = self._release_frame_tracking(sequence)
            if frame_key is not None:
                self.coordinator.finish_frame(
                    frame_key,
                    status="cancelled",
                    reason="mode perception requests are deactivated",
                    timestamp_ns=self.context.clock.now_ns(),
                )
            raise RuntimeError("mode perception requests are deactivated")

        if superseded:
            self.perception_node.cancel_frame(sequence)
            stale_key, _deadline_ns = self._release_frame_tracking(sequence)
            if stale_key is not None:
                self.coordinator.finish_frame(
                    stale_key, status="superseded",
                    reason=f"newer frame {latest_sequence} already published",
                    timestamp_ns=self.context.clock.now_ns(),
                )
            raise PerceptionFrameRejected(
                f"superseded by newer frame {latest_sequence}",
                sequence=sequence,
                terminal_status="superseded",
                message=(
                    f"frame {sequence} was not delivered; "
                    f"newer frame {latest_sequence} superseded it"
                ),
            )

        if debug_frame is not None and not debug_was_staged:
            # Runtime callers stage debug output before publication; this fallback
            # only serves direct callers whose frame has not started dispatch yet.
            self.perception_node.set_debug_frame(sequence, debug_frame)

        with self._capture_lock:
            frame_key = self._frame_keys.get(sequence)
            deadline_ns = self._frame_deadlines.get(sequence)
        clock = self.context.clock
        if deadline_ns is None:
            deadline_ns = clock.now_ns() + int(
                self.request_timeout_s * 1_000_000_000
            )
        remaining_budget_s = max(
            0.0, (deadline_ns - clock.now_ns()) / 1_000_000_000
        )
        wall_deadline = time.monotonic() + remaining_budget_s
        if frame_key is not None:
            self.coordinator.start_stage(
                frame_key, "mode_wait", timestamp_ns=clock.now_ns()
            )
        if self.context.runner is not None:
            self.context.runner.wake()

        with self._condition:
            while (
                sequence not in self._observations
                and sequence not in self._observation_errors
                and not self.closed
                and not self._requests_cancelled
            ):
                remaining = min(
                    (deadline_ns - clock.now_ns()) / 1_000_000_000,
                    wall_deadline - time.monotonic(),
                )
                if remaining <= 0:
                    break
                self._condition.wait(remaining)
            observation = self._observations.pop(sequence, None)
            error = self._observation_errors.pop(sequence, None)
            was_cancelled = self.closed or self._requests_cancelled
            should_cancel_frame = observation is None and error is None
            self._staged_debug_sequences.discard(sequence)

        timeout_worker_diagnostics = None
        if should_cancel_frame and not was_cancelled:
            # Snapshot before cancel_frame() changes the worker's in-flight state.
            diagnostics_reader = getattr(
                self.perception_node, "worker_diagnostics", None
            )
            if callable(diagnostics_reader):
                try:
                    snapshot = diagnostics_reader()
                    if isinstance(snapshot, dict):
                        timeout_worker_diagnostics = dict(snapshot)
                        runner = getattr(self, "runner", None)
                        runner_snapshot = getattr(runner, "snapshot", None)
                        if callable(runner_snapshot):
                            try:
                                runner_state = runner_snapshot()
                                if isinstance(runner_state, dict):
                                    timeout_worker_diagnostics["executor_runner"] = {
                                        key: runner_state.get(key)
                                        for key in (
                                            "running", "thread_alive",
                                            "callback_executing", "dispatch_count",
                                            "callback_count", "dispatch_errors",
                                            "last_error", "last_callback_at_ns",
                                        )
                                    }
                            except Exception:
                                logger.debug(
                                    "Could not snapshot the executor before lane timeout cancellation",
                                    exc_info=True,
                                )
                except Exception:
                    logger.debug(
                        "Could not snapshot the lane worker before timeout cancellation",
                        exc_info=True,
                    )
        if should_cancel_frame:
            self.perception_node.cancel_frame(sequence)

        if error is not None:
            rejected = isinstance(error, PerceptionFrameRejected)
            terminal_status = error.terminal_status if rejected else "failed"
            reason = error.reason if rejected else str(error)
            if frame_key is not None:
                self.coordinator.finish_stage(
                    frame_key, "mode_wait",
                    outcome=reason if rejected else "failed",
                    timestamp_ns=clock.now_ns(),
                )
                self.coordinator.finish_frame(
                    frame_key,
                    status=terminal_status,
                    reason=reason,
                    timestamp_ns=clock.now_ns(),
                )
            self.perception_node.discard_frame(sequence)
            self._release_frame_tracking(sequence)
            if rejected:
                raise PerceptionFrameRejected(
                    reason,
                    sequence=sequence,
                    terminal_status=terminal_status,
                    message=f"{self.mode} lane frame rejected: {reason}",
                ) from error
            raise RuntimeError(
                f"{self.mode} lane detector failed for frame {sequence}: "
                f"{type(error).__name__}: {error}"
            ) from error

        if observation is None:
            reason = (
                "pipeline is shutting down" if self.closed
                else "mode perception requests are deactivated" if self._requests_cancelled
                else "request timed out"
            )
            terminal_status = "cancelled" if was_cancelled else "timeout"
            if frame_key is not None:
                self.coordinator.finish_stage(
                    frame_key, "mode_wait", outcome=reason,
                    timestamp_ns=clock.now_ns(),
                )
                self.coordinator.finish_frame(
                    frame_key, status=terminal_status, reason=reason,
                    timestamp_ns=clock.now_ns(),
                )
            if not was_cancelled:
                self.trace.record(
                    "frame_timeout", frame_key=frame_key,
                    timestamp_ns=clock.now_ns(), outcome=reason,
                )
            self._release_frame_tracking(sequence)
            if reason == "request timed out":
                worker_diagnostics = timeout_worker_diagnostics
                raise PerceptionRequestTimeout(
                    sequence=sequence,
                    timeout_s=self.request_timeout_s,
                    worker_diagnostics=worker_diagnostics,
                )
            raise RuntimeError(
                f"{self.mode} lane detector {reason} for frame {sequence} "
                f"after {self.request_timeout_s:.3f}s"
            )

        if observation.header.sequence != sequence:
            reason = "lane_result_sequence_mismatch"
            if frame_key is not None:
                self.coordinator.finish_frame(
                    frame_key, status="rejected", reason=reason,
                    timestamp_ns=clock.now_ns(),
                )
            self.perception_node.discard_frame(sequence)
            self._release_frame_tracking(sequence)
            raise RuntimeError(
                f"{self.mode} lane result sequence did not match frame {sequence}"
            )

        if observation.header.timestamp_ns != receipt.timestamp_ns:
            reason = "lane_result_timestamp_mismatch"
            if frame_key is not None:
                self.coordinator.finish_frame(
                    frame_key, status="rejected", reason=reason,
                    timestamp_ns=clock.now_ns(),
                )
            self.perception_node.discard_frame(sequence)
            self._release_frame_tracking(sequence)
            raise RuntimeError(
                f"{self.mode} lane result timestamp did not match frame {sequence}"
            )

        freshness = FreshnessGuard.check_header(
            observation.header,
            now_ns=clock.now_ns(),
            max_age_ns=self.options.max_frame_age_ns,
            deadline_ns=deadline_ns,
        )
        if not freshness.fresh:
            if frame_key is not None:
                self.coordinator.finish_stage(
                    frame_key, "mode_wait", outcome=freshness.reason,
                    timestamp_ns=clock.now_ns(),
                    details={"age_ns": freshness.age_ns},
                )
                self.coordinator.finish_frame(
                    frame_key, status="rejected", reason=freshness.reason,
                    timestamp_ns=clock.now_ns(),
                )
            self.perception_node.discard_frame(sequence)
            self._release_frame_tracking(sequence)
            raise PerceptionFrameRejected(
                freshness.reason, sequence=sequence
            )

        if frame_key is not None:
            self.coordinator.finish_stage(
                frame_key, "mode_wait", outcome="accepted",
                timestamp_ns=clock.now_ns(),
                details={"result_age_ns": freshness.age_ns},
            )
            self.coordinator.finish_frame(
                frame_key, status="completed",
                timestamp_ns=clock.now_ns(),
            )
        self._last_lane_result_at_ns = clock.now_ns()
        result = observation.to_dict()
        # Carry both the lane-result safety header and the original camera
        # FrameKey to the final actuator boundary. The lane node has its own
        # source epoch; the FrameKey deliberately retains the camera epoch.
        safety_context = {
            "timestamp_ns": observation.header.timestamp_ns,
            "sequence": observation.header.sequence,
            "source_node": observation.header.source_node,
            "source_epoch": observation.header.source_epoch,
        }
        if frame_key is not None:
            safety_context["frame_key"] = frame_key.as_dict()
            try:
                self.trace.record(
                    "lane_result_delivered",
                    frame_key=frame_key,
                    stage="mode_wait",
                    timestamp_ns=clock.now_ns(),
                    outcome="accepted",
                    details={
                        "lane_type": str(result.get("lane_type", "")),
                        "perception_valid": bool(result.get("perception_valid", False)),
                        "source_node": observation.header.source_node,
                        "source_sequence": observation.header.sequence,
                        "result_age_ns": freshness.age_ns,
                    },
                )
            except Exception:
                # Trace is diagnostic-only and cannot become a dependency of
                # returning an otherwise accepted lane observation.
                logger.debug("Could not record lane result delivery trace", exc_info=True)
        result["_middleware_safety_context"] = safety_context
        result["debug"] = self.perception_node.take_debug_result(sequence)
        self._release_frame_tracking(sequence)
        return result

    def frame_key_for_receipt(self, receipt):
        """Return the camera FrameKey for a receipt produced by this pipeline."""
        if receipt is None:
            return None
        sequence = getattr(receipt, "sequence", None)
        if (
            isinstance(sequence, bool)
            or not isinstance(sequence, int)
            or sequence < 1
            or sequence >= self.camera_frames.next_sequence
            or getattr(receipt, "source_epoch", None) != self.camera_frames.source_epoch
        ):
            raise ValueError("receipt does not identify a frame published by this camera")
        return FrameKey(
            self.run_id,
            self.camera_frames.source_epoch,
            sequence,
        )

    def begin_async_frame(self, receipt, requests):
        """Admit bounded detector requests associated with one camera FrameKey."""
        if self.async_runtime is None or self.closed or not requests:
            return None
        frame_key = self.frame_key_for_receipt(receipt)
        timestamp_ns = receipt.timestamp_ns
        deadline_ns = timestamp_ns + self.options.max_frame_age_ns

        with self._async_session_lock:
            previous = self._active_async_session
            self._active_async_session = None
        if previous is not None:
            previous.close("superseded by newer camera frame")

        clients = {
            "apriltag": self.apriltag_client,
            "traffic_light": self.traffic_light_client,
            "object": self.object_client,
        }
        futures = {}
        for detector, payload in requests.items():
            client = clients.get(detector)
            if client is None:
                continue
            if not isinstance(payload, tuple) or len(payload) != 2:
                raise TypeError(
                    f"async request {detector!r} must be a (frame, debug_frame) tuple"
                )
            frame, debug_frame = payload
            # ImageDetectionRequest deliberately keeps image payloads process-local
            # and does not copy them. Give every async request its own owned buffers
            # because its native inference may outlive the camera's next capture.
            frame_copy = getattr(frame, "copy", None)
            if callable(frame_copy):
                frame = frame_copy()
            debug_copy = getattr(debug_frame, "copy", None)
            if callable(debug_copy):
                debug_frame = debug_copy()
            submit = getattr(client, "detect_async", None)
            if not callable(submit):
                continue
            try:
                if detector == "apriltag":
                    awaitable = submit(
                        frame,
                        debug_frame,
                        timestamp_ns=timestamp_ns,
                        source_frame_key=frame_key,
                    )
                else:
                    awaitable = submit(
                        frame,
                        timestamp_ns=timestamp_ns,
                        source_frame_key=frame_key,
                    )
                futures[detector] = self.async_runtime.submit(awaitable)
            except (AsyncRuntimeBusy, AsyncRuntimeUnavailable) as exc:
                logger.warning(
                    "Async perception admission skipped for %s on frame %s: %s",
                    detector, frame_key.sequence, exc,
                )
                self.context.metrics.try_increment(
                    f"async_perception.{detector}.admission_rejected"
                )

        if not futures:
            return None
        session = AsyncFrameSession(
            frame_key, futures, deadline_ns=deadline_ns
        )
        with self._async_session_lock:
            self._active_async_session = session
        self.context.metrics.try_increment("async_perception.frames_started")
        self.context.metrics.try_increment("async_perception.requests_started")
        return session

    def has_async_request(self, detector, source_frame_key):
        if self.async_runtime is None or source_frame_key is None:
            return False
        expected = (
            source_frame_key.as_dict()
            if isinstance(source_frame_key, FrameKey)
            else source_frame_key
        )
        with self._async_session_lock:
            session = self._active_async_session
        return bool(
            session is not None
            and session.frame_key.as_dict() == expected
            and session.has(detector)
        )

    def take_async_result(self, detector, source_frame_key, *, wait=True):
        if not isinstance(wait, bool):
            raise TypeError("wait must be bool")
        expected = (
            source_frame_key.as_dict()
            if isinstance(source_frame_key, FrameKey)
            else source_frame_key
        )
        with self._async_session_lock:
            session = self._active_async_session
        if session is None or session.frame_key.as_dict() != expected:
            raise PerceptionFrameRejected(
                "async_detector_frame_mismatch",
                message=f"{detector} has no session matching the current camera frame",
            )
        now_ns = self.context.clock.now_ns()
        if now_ns >= session.deadline_ns:
            session.discard(detector)
            if session.fully_consumed():
                session.close("all frame results expired or discarded")
                with self._async_session_lock:
                    if self._active_async_session is session:
                        self._active_async_session = None
            self.context.metrics.try_increment(
                f"async_perception.{detector}.rejected"
            )
            if not wait:
                return None
            raise PerceptionFrameRejected(
                "async_detector_deadline_expired",
                sequence=session.frame_key.sequence,
                message=(
                    f"{detector} result was not consumed before its frame deadline"
                ),
            )
        if not wait and not session.ready(detector):
            session.discard(detector)
            self.context.metrics.try_increment(
                f"async_perception.{detector}.skipped_before_ready"
            )
            if session.fully_consumed():
                session.close("optional frame results not ready at decision point")
                with self._async_session_lock:
                    if self._active_async_session is session:
                        self._active_async_session = None
            return None
        remaining_s = max(
            0.0, (session.deadline_ns - now_ns) / 1_000_000_000
        )
        timeout_s = min(self.request_timeout_s, remaining_s)
        try:
            result = session.result(detector, timeout_s=timeout_s)
            self.context.metrics.try_increment(
                f"async_perception.{detector}.completed"
            )
            return result
        except PerceptionFrameRejected:
            self.context.metrics.try_increment(
                f"async_perception.{detector}.rejected"
            )
            raise
        except Exception as exc:
            self.context.metrics.try_increment(
                f"async_perception.{detector}.failed"
            )
            raise PerceptionFrameRejected(
                "async_detector_failed",
                sequence=session.frame_key.sequence,
                message=f"{detector} asynchronous inference failed: {type(exc).__name__}: {exc}",
            ) from exc
        finally:
            if session.fully_consumed():
                session.close("all frame detector results consumed")
                with self._async_session_lock:
                    if self._active_async_session is session:
                        self._active_async_session = None

    def close_async_frame(self, reason="control cycle completed"):
        with self._async_session_lock:
            session = self._active_async_session
            self._active_async_session = None
        if session is None:
            return None
        session.close(reason)
        self.context.metrics.try_increment("async_perception.sessions_closed")
        return session.snapshot()

    def detect_apriltag(
        self, frame, debug_frame=None, *,
        timestamp_ns=None, source_frame_key=None,
    ):
        if self.apriltag_client is None:
            raise RuntimeError("AprilTag detector is not configured in this pipeline")
        return self.apriltag_client.detect(
            frame, debug_frame, timestamp_ns=timestamp_ns,
            source_frame_key=source_frame_key,
        )

    def detect_traffic_light(
        self, frame, *, timestamp_ns=None, source_frame_key=None
    ):
        if self.traffic_light_client is None:
            raise RuntimeError("traffic-light detector is not configured in this pipeline")
        return self.traffic_light_client.detect(
            frame, timestamp_ns=timestamp_ns,
            source_frame_key=source_frame_key,
        )

    def detect_object(self, frame, *, timestamp_ns=None, source_frame_key=None):
        if self.object_client is None:
            raise RuntimeError("object detector is not configured in this pipeline")
        return self.object_client.detect(
            frame, timestamp_ns=timestamp_ns,
            source_frame_key=source_frame_key,
        )

    def _receive_observation(self, observation):
        with self._condition:
            sequence = observation.header.sequence
            if self.perception_node is not None and self.perception_node.is_cancelled(sequence):
                self.perception_node.take_debug_result(sequence)
                return
            self._observations[sequence] = observation
            while len(self._observations) > 8:
                self._observations.popitem(last=False)
            self._condition.notify_all()

    def _receive_perception_error(self, sequence, error):
        with self._condition:
            if self.perception_node.is_cancelled(sequence):
                return
            self._observation_errors[sequence] = error
            while len(self._observation_errors) > 8:
                self._observation_errors.popitem(last=False)
            self._condition.notify_all()

    def _receive_hardware_telemetry(self, message):
        header = getattr(message, "header", None)
        now_ns = self.context.clock.now_ns()
        if (
            header is None
            or not bool(getattr(header, "valid", False))
            or isinstance(getattr(header, "timestamp_ns", None), bool)
            or not isinstance(getattr(header, "timestamp_ns", None), int)
            or header.timestamp_ns > now_ns
            or now_ns - header.timestamp_ns > 1_000_000_000
            or isinstance(getattr(header, "sequence", None), bool)
            or not isinstance(getattr(header, "sequence", None), int)
        ):
            self.context.metrics.try_increment("hardware.telemetry_rejected")
            return

        with self._lock:
            latest = (
                next(reversed(self._hardware_telemetry.values()))
                if self._hardware_telemetry else None
            )
            if (
                latest is not None
                and latest.header.source_epoch == header.source_epoch
                and header.sequence <= latest.header.sequence
            ):
                self.context.metrics.try_increment("hardware.telemetry_replayed")
                return
            self._hardware_telemetry[header.sequence] = message
            while len(self._hardware_telemetry) > 64:
                self._hardware_telemetry.popitem(last=False)
        self.context.metrics.try_increment("hardware.telemetry_received")
        self.context.metrics.try_set_gauge(
            "hardware.telemetry_age_ns", now_ns - header.timestamp_ns
        )

    def latest_hardware_telemetry(self):
        with self._lock:
            if not self._hardware_telemetry:
                return None
            sequence = next(reversed(self._hardware_telemetry))
            return self._hardware_telemetry[sequence]

    def input_health(self):
        """Separate worker execution liveness from freshness of real input data."""
        now_ns = self.context.clock.now_ns()
        frame_age = (
            None if self._last_frame_timestamp_ns is None
            else max(0, now_ns - self._last_frame_timestamp_ns)
        )
        lane_age = (
            None if self._last_lane_result_at_ns is None
            else max(0, now_ns - self._last_lane_result_at_ns)
        )
        lane_diagnostics = self.perception_node.worker_diagnostics()
        telemetry = self.latest_hardware_telemetry()
        telemetry_age = (
            None if telemetry is None
            else max(0, now_ns - telemetry.header.timestamp_ns)
        )
        optional_workers = {}
        for name, node in self.detector_nodes.items():
            diagnostics = node.worker_diagnostics()
            optional_workers[name] = {
                "node_state": getattr(getattr(node, "state", None), "value", None),
                "worker_alive": diagnostics.get(
                    "worker_alive", diagnostics.get("thread_alive")
                ),
                "last_error": str(diagnostics.get("last_error") or "")[:160] or None,
                "worker_status": diagnostics,
            }
        return {
            "camera_input": {
                "last_frame_at_ns": self._last_frame_timestamp_ns,
                "age_ns": frame_age,
                "fresh": frame_age is not None and frame_age <= self.options.max_frame_age_ns,
            },
            "lane_worker": {
                "thread_alive": lane_diagnostics["thread_alive"],
                "last_result_at_ns": self._last_lane_result_at_ns,
                "result_age_ns": lane_age,
                "result_fresh": lane_age is not None and lane_age <= self.options.max_frame_age_ns,
                "last_processed_sequence": self.perception_node.last_processed_sequence,
                "last_error_sequence": self.perception_node.last_error_sequence,
                "worker_manager": lane_diagnostics["lifecycle"],
                "frame_mailbox": lane_diagnostics["mailbox"],
            },
            "arduino_telemetry_source": {
                "configured": self.telemetry_node is not None,
                "fresh": telemetry_age is not None and telemetry_age <= 1_000_000_000,
                "age_ns": telemetry_age,
                "sequence": telemetry.header.sequence if telemetry is not None else None,
            },
            "optional_detectors": optional_workers,
            "auxiliary_process_pool": self._auxiliary_process_pool_diagnostics(),
            "async_perception": (
                self.async_runtime.snapshot()
                if self.async_runtime is not None
                else {"state": "disabled", "available": False}
            ),
            "active_async_frame": (
                self._active_async_session.snapshot()
                if self._active_async_session is not None else None
            ),
            "worker_registry": self.worker_registry.snapshot(),
        }

    def graph(self):
        snapshot = self.context.graph()
        snapshot["options"] = self.options.snapshot()
        snapshot["pipeline"] = self.coordinator.snapshot(
            now_ns=self.context.clock.now_ns()
        )
        snapshot["input_health"] = self.input_health()
        return snapshot

    def _cancel_pending_requests(self, reason):
        self.close_async_frame(reason)
        with self._capture_lock:
            with self._condition:
                self._requests_cancelled = True
                sequences = tuple(dict.fromkeys((
                    *self._published_sequences.keys(),
                    *self._frame_keys.keys(),
                )))
                frame_keys = dict(self._frame_keys)
                self._frame_keys.clear()
                self._frame_deadlines.clear()
                self._published_sequences.clear()
                self._observations.clear()
                self._observation_errors.clear()
                self._staged_debug_sequences.clear()
                self._condition.notify_all()
        self.perception_node.cancel_pending()
        for sequence in sequences:
            self.perception_node.cancel_frame(sequence)
            frame_key = frame_keys.get(sequence)
            if frame_key is not None:
                self.coordinator.finish_frame(
                    frame_key, status="cancelled", reason=reason,
                    timestamp_ns=self.context.clock.now_ns(),
                )
        for client in (
            self.apriltag_client, self.traffic_light_client,
            self.object_client, self.sign_client,
        ):
            if client is not None:
                client.cancel_pending(reason)

    def _reactivate_pending_requests(self):
        for client in (
            self.apriltag_client, self.traffic_light_client,
            self.object_client, self.sign_client,
        ):
            if client is not None:
                client.reopen()
        self.perception_node.reopen()
        with self._capture_lock:
            with self._condition:
                self._requests_cancelled = False
                self._published_sequences.clear()

    def shutdown(self):
        async_thread_alive = bool(
            self.async_runtime is not None
            and self.async_runtime.snapshot().get("thread_alive")
        )
        if self.closed and self.context.closed and not async_thread_alive:
            return ()
        self.closed = True
        with self._condition:
            self._observations.clear()
            self._observation_errors.clear()
            self._hardware_telemetry.clear()
            self._staged_debug_sequences.clear()
            self._condition.notify_all()
        self._cancel_pending_requests("middleware pipeline is shutting down")
        errors = []
        if self.process_pool is not None:
            # Unblock detector-node worker threads waiting on process results
            # before Context attempts its bounded thread shutdown.
            errors.extend(self.process_pool.shutdown())
        errors.extend(self.context.shutdown())
        if self.async_runtime is not None:
            if not self.async_runtime.shutdown(timeout_s=2.0):
                errors.append(
                    "async perception runtime did not stop within its shutdown deadline"
                )
        if self.options.trace_path and self.trace.mode != "off":
            try:
                self.trace.export_jsonl(self.options.trace_path)
            except Exception as exc:
                errors.append(
                    f"trace export: {type(exc).__name__}: {exc}"
                )
                logger.exception("Could not export middleware trace")
        return tuple(errors)
