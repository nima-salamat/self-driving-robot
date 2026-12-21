"""Middleware lane-perception node and synchronous physical-mode bridge."""
from collections import OrderedDict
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
        self._worker_stop = False
        self._worker_thread = None
        self._pending_frame = None
        self._processing_sequence = None
        self._callback_error_handler = None
        self.last_processed_sequence = None
        self.last_error_sequence = None
        self.last_error = None

    def on_configure(self):
        self.result_publisher = create_schema_publisher(
            self, self.result_topic, LanePerception, qos=PERCEPTION_LATEST
        )
        self._frame_subscription = create_schema_subscription(
            self, self.frame_topic, ImageFrame, self._on_frame, qos=SENSOR_LATEST
        )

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
            if self._pending_frame is not None:
                pending_sequence = self._pending_frame[0].header.sequence
                self._mark_cancelled_locked(pending_sequence)
                self._pending_frame = None
            if self._processing_sequence is not None:
                self._mark_cancelled_locked(self._processing_sequence)
            self._worker_condition.notify_all()

    def reopen(self):
        with self._worker_condition:
            self._stopping = False
            # A detector call from the previous lifecycle generation may still
            # be returning. Keep that one sequence cancelled across reactivation.
            active_sequence = self._processing_sequence
            self._cancelled_sequences.clear()
            if active_sequence is not None:
                self._mark_cancelled_locked(active_sequence)
            self._worker_condition.notify_all()

    def take_debug_result(self, sequence):
        with self._state_lock:
            return self._debug_results.pop(sequence, None)

    def on_activate(self):
        self._start_worker()

    def on_deactivate(self):
        self._worker_active = False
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
            self._worker_stop = False
            self._worker_active = True
            thread = self._worker_thread
            if thread is None or not thread.is_alive():
                thread = threading.Thread(
                    target=self._worker_loop,
                    name=f"lane-perception-{self.name}",
                    daemon=True,
                )
                self._worker_thread = thread
                try:
                    thread.start()
                except Exception:
                    self._worker_thread = None
                    self._worker_active = False
                    raise
            self._worker_condition.notify_all()

    def _stop_worker(self):
        with self._worker_condition:
            self._worker_stop = True
            self._worker_active = False
            if self._pending_frame is not None:
                pending_sequence = self._pending_frame[0].header.sequence
                self._mark_cancelled_locked(pending_sequence)
                self._pending_frame = None
            if self._processing_sequence is not None:
                self._mark_cancelled_locked(self._processing_sequence)
            self._worker_condition.notify_all()
            thread = self._worker_thread

        if thread is not None and thread.is_alive():
            if threading.current_thread() is thread:
                raise RuntimeError("Lane perception worker cannot join itself")
            raw_timeout = getattr(
                self.config, "MIDDLEWARE_WORKER_SHUTDOWN_TIMEOUT_S", 0.5
            )
            try:
                timeout = float(raw_timeout)
            except (TypeError, ValueError, OverflowError):
                timeout = 0.5
            if not math.isfinite(timeout) or timeout <= 0:
                timeout = 0.5
            thread.join(timeout)
            if thread.is_alive():
                raise RuntimeError(
                    "Lane perception worker shutdown timed out; detector callback may be blocked"
                )
        with self._worker_condition:
            if self._worker_thread is thread:
                self._worker_thread = None

    def _worker_loop(self):
        while True:
            heartbeat_idle = False
            with self._worker_condition:
                while self._pending_frame is None and not self._worker_stop:
                    notified = self._worker_condition.wait(timeout=0.05)
                    if (
                        not notified
                        and self._worker_active
                        and not self._stopping
                    ):
                        # Node liveness is independent of sensor traffic. A
                        # healthy idle worker must not be reported as a failed
                        # lane detector just because City/Race is stopped.
                        heartbeat_idle = True
                        break
                if self._worker_stop:
                    return
                if heartbeat_idle:
                    image = None
                    debug_frame = None
                    sequence = None
                elif not self._worker_active or self._stopping:
                    self._pending_frame = None
                    continue
                else:
                    image, debug_frame = self._pending_frame
                    self._pending_frame = None
                    sequence = image.header.sequence
                    self._processing_sequence = sequence

            if heartbeat_idle:
                try:
                    self.heartbeat()
                except RuntimeError:
                    # Deactivation/fault handling may race an idle heartbeat.
                    # The Supervisor owns that lifecycle decision.
                    pass
                continue

            try:
                self._process_frame(image, debug_frame)
            except Exception:
                logger.exception(
                    "Lane perception worker failed for frame %s", sequence
                )
            finally:
                with self._worker_condition:
                    self._cancelled_sequences.pop(sequence, None)
                    if self._processing_sequence == sequence:
                        self._processing_sequence = None
                    self._worker_condition.notify_all()

    def _on_frame(self, image):
        sequence = image.header.sequence
        with self._worker_condition:
            if self.is_cancelled(sequence) or not self._worker_active:
                self._mark_cancelled_locked(sequence)
                return

            debug_frame = self._debug_frames.pop(sequence, None)
            if self._pending_frame is not None:
                dropped_sequence = self._pending_frame[0].header.sequence
                self._mark_cancelled_locked(dropped_sequence)
                self._debug_frames.pop(dropped_sequence, None)
                if self.metrics is not None:
                    self.metrics.try_increment("perception.worker_dropped_frames")
            self._pending_frame = (image, debug_frame)
            self._worker_condition.notify()

    def _process_frame(self, image, debug_frame=None):
        sequence = image.header.sequence
        if self.is_cancelled(sequence):
            with self._state_lock:
                self._cancelled_sequences.pop(sequence, None)
            return
        started_ns = time.monotonic_ns()
        try:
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
            self.heartbeat()
        except Exception as exc:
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
            if self._pending_frame is not None:
                pending_sequence = self._pending_frame[0].header.sequence
                self._mark_cancelled_locked(pending_sequence)
                self._pending_frame = None
            if self._processing_sequence is not None:
                self._mark_cancelled_locked(self._processing_sequence)
            self._worker_condition.notify_all()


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
        request_timeout_s=2.0, runtime_fault_handler=None,
    ):
        if mode not in {"city", "race"}:
            raise ValueError("mode must be 'city' or 'race'")
        if not callable(getattr(processor, "detect", None)):
            raise TypeError("processor must provide detect(frame, debug_frame=None)")
        if config is None:
            raise ValueError("mode config is required")
        if isinstance(request_timeout_s, bool) or not isinstance(request_timeout_s, (int, float)) or request_timeout_s <= 0:
            raise ValueError("request_timeout_s must be positive")
        if runtime_fault_handler is not None and not callable(runtime_fault_handler):
            raise TypeError("runtime_fault_handler must be callable or None")

        from ..core.context import MiddlewareContext
        from .detectors import (
            AprilTagDetectionClient, AprilTagDetectionNode,
            ObjectDetectionClient, ObjectDetectionNode,
            SignDetectionClient, SignDetectionNode,
            TrafficLightDetectionClient, TrafficLightDetectionNode,
        )

        self.mode = mode
        self.config = config
        self.controller = controller
        self.context = MiddlewareContext()
        self.context.parameters.set_safety_guard(
            self._safety_parameter_change_allowed
        )
        self.closed = False
        self.request_timeout_s = float(request_timeout_s)
        self.runtime_fault_handler = runtime_fault_handler
        self._observations = OrderedDict()
        self._observation_errors = OrderedDict()
        self._staged_debug_sequences = set()
        self._published_sequences = OrderedDict()
        self._requests_cancelled = False
        self._hardware_telemetry = OrderedDict()
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._capture_lock = threading.Lock()
        self.raw_topic = "/sensors/camera/image_raw"
        self.resized_topic = "/sensors/camera/image_resized"
        self.result_topic = f"/perception/{mode}/lane"
        self.detector_nodes = {}

        try:
            self.camera_node = self.context.create_node(
                "camera", namespace="/sensors"
            )
            self.camera_frames = CameraFramePublisher(
                self.camera_node,
                raw_topic="~/image_raw",
                resized_topic="~/image_resized",
                qos=SENSOR_LATEST,
                copy_payload=True,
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
                },
                dependencies=(self.camera_node.fully_qualified_name,),
                heartbeat_timeout_ns=getattr(
                    config, "MIDDLEWARE_LANE_HEARTBEAT_TIMEOUT_NS", 500_000_000
                ),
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
                self._receive_observation, qos=PERCEPTION_LATEST,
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
                )
                if self.apriltag_node is not None else None
            )
            self.traffic_light_client = (
                TrafficLightDetectionClient(
                    self.mode_node, self.traffic_light_node,
                    request_topic="/perception/traffic_light/requests",
                    timeout_s=self.request_timeout_s,
                )
                if self.traffic_light_node is not None else None
            )
            self.object_client = (
                ObjectDetectionClient(
                    self.mode_node, self.object_node,
                    request_topic="/perception/object/requests",
                    timeout_s=self.request_timeout_s,
                )
                if self.object_node is not None else None
            )
            self.telemetry_node = None
            if (
                arduino_connection is not None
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
            self.runner = self.context.start_runner()
        except Exception:
            cleanup_errors = self.context.shutdown()
            for error in cleanup_errors or ():
                logger.error("Middleware startup cleanup reported: %s", error)
            self.closed = True
            raise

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

    def attach_sign_worker(self, worker):
        if self.closed:
            raise RuntimeError("physical perception pipeline is closed")
        self.sign_client.set_worker(worker)

    def publish_capture(
        self, raw_frame, resized_frame=None, *, timestamp_ns=None, debug_frame=None,
    ):
        if self.closed:
            raise RuntimeError("physical perception pipeline is closed")
        with self._capture_lock:
            sequence = self.camera_frames.next_sequence
            if debug_frame is not None:
                self.perception_node.set_debug_frame(sequence, debug_frame)
            try:
                receipt = self.camera_frames.publish_capture(
                    raw_frame, resized_frame, timestamp_ns=timestamp_ns
                )
            except Exception:
                self.perception_node.discard_frame(sequence)
                raise
            if receipt.sequence != sequence:
                self.perception_node.discard_frame(sequence)
                self.perception_node.cancel_frame(receipt.sequence)
                raise RuntimeError("camera sequence changed during middleware publication")
            if debug_frame is not None:
                with self._condition:
                    self._staged_debug_sequences.add(sequence)
            with self._condition:
                self._published_sequences[sequence] = True
                while len(self._published_sequences) > 32:
                    self._published_sequences.popitem(last=False)
        if self.context.runner is not None:
            self.context.runner.wake()
        return receipt

    def detect(self, receipt, *, debug_frame=None):
        if self.closed:
            raise RuntimeError("physical perception pipeline is closed")
        if receipt is None or isinstance(getattr(receipt, "sequence", None), bool):
            raise TypeError("a camera publish receipt is required")
        if receipt.resized_subscribers < 1:
            raise RuntimeError("no perception subscriber accepted the resized frame")
        with self._condition:
            if self._requests_cancelled:
                self.perception_node.cancel_frame(receipt.sequence)
                self._staged_debug_sequences.discard(receipt.sequence)
                raise RuntimeError("mode perception requests are deactivated")

            # SENSOR_LATEST intentionally replaces queued old images. If a
            # newer capture has already been published, the older receipt is
            # no longer eligible to drive the physical controller. Reject it
            # immediately instead of waiting for a result that cannot arrive
            # and turning a dropped frame into a two-second control stall.
            latest_sequence = (
                next(reversed(self._published_sequences))
                if self._published_sequences else receipt.sequence
            )
            if receipt.sequence < latest_sequence:
                self._observations.pop(receipt.sequence, None)
                self._observation_errors.pop(receipt.sequence, None)
                self._staged_debug_sequences.discard(receipt.sequence)
                self.perception_node.cancel_frame(receipt.sequence)
                raise RuntimeError(
                    f"frame {receipt.sequence} was not delivered; "
                    f"newer frame {latest_sequence} superseded it"
                )

            debug_was_staged = receipt.sequence in self._staged_debug_sequences
            self._staged_debug_sequences.discard(receipt.sequence)
        if debug_frame is not None and not debug_was_staged:
            # Runtime callers stage debug output before publication; this fallback
            # only serves direct callers whose frame has not started dispatch yet.
            self.perception_node.set_debug_frame(receipt.sequence, debug_frame)
        clock = self.context.clock
        deadline_ns = clock.now_ns() + int(self.request_timeout_s * 1_000_000_000)
        wall_deadline = time.monotonic() + self.request_timeout_s
        if self.context.runner is not None:
            self.context.runner.wake()
        with self._condition:
            while (
                receipt.sequence not in self._observations
                and receipt.sequence not in self._observation_errors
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
            observation = self._observations.pop(receipt.sequence, None)
            error = self._observation_errors.pop(receipt.sequence, None)
            if observation is None and error is None:
                self.perception_node.cancel_frame(receipt.sequence)
            self._staged_debug_sequences.discard(receipt.sequence)
        if error is not None:
            raise RuntimeError(
                f"{self.mode} lane detector failed for frame {receipt.sequence}: "
                f"{type(error).__name__}: {error}"
            ) from error
        if observation is None:
            reason = (
                "pipeline is shutting down" if self.closed
                else "mode perception requests are deactivated" if self._requests_cancelled
                else "request timed out"
            )
            raise RuntimeError(
                f"{self.mode} lane detector {reason} for frame {receipt.sequence} "
                f"after {self.request_timeout_s:.3f}s"
            )
        result = observation.to_dict()
        # Carry the original camera-frame provenance to the final actuator
        # validator. A fresh control timestamp must not disguise stale vision.
        result["_middleware_safety_context"] = {
            "timestamp_ns": observation.header.timestamp_ns,
            "sequence": observation.header.sequence,
            "source_node": observation.header.source_node,
            "source_epoch": observation.header.source_epoch,
        }
        result["debug"] = self.perception_node.take_debug_result(receipt.sequence)
        return result

    def detect_apriltag(self, frame, debug_frame=None):
        if self.apriltag_client is None:
            raise RuntimeError("AprilTag detector is not configured in this pipeline")
        return self.apriltag_client.detect(frame, debug_frame)

    def detect_traffic_light(self, frame):
        if self.traffic_light_client is None:
            raise RuntimeError("traffic-light detector is not configured in this pipeline")
        return self.traffic_light_client.detect(frame)

    def detect_object(self, frame):
        if self.object_client is None:
            raise RuntimeError("object detector is not configured in this pipeline")
        return self.object_client.detect(frame)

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

    def graph(self):
        return self.context.graph()

    def _cancel_pending_requests(self, reason):
        with self._condition:
            self._requests_cancelled = True
            sequences = tuple(self._published_sequences)
            self._observations.clear()
            self._observation_errors.clear()
            self._staged_debug_sequences.clear()
            self._condition.notify_all()
        self.perception_node.cancel_pending()
        for sequence in sequences:
            self.perception_node.cancel_frame(sequence)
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
        with self._condition:
            self._requests_cancelled = False
            self._published_sequences.clear()

    def shutdown(self):
        if self.closed and self.context.closed:
            return ()
        self.closed = True
        with self._condition:
            self._observations.clear()
            self._observation_errors.clear()
            self._hardware_telemetry.clear()
            self._staged_debug_sequences.clear()
            self._condition.notify_all()
        self._cancel_pending_requests("middleware pipeline is shutting down")
        return self.context.shutdown()
