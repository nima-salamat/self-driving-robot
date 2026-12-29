"""Independent middleware adapters for the physical robot's perception detectors.

The cooperative Executor only admits detector requests; bounded per-detector
workers run image inference and return typed observations on correlated topics.
The sign adapter preserves the existing latest-frame async/process worker.
"""
from collections import OrderedDict, deque
import asyncio
import logging
import math
import threading
import time
import uuid

from ..communication import PERCEPTION_LATEST, SENSOR_LATEST, STATE_BOUNDED
from ..core.node import Node
from ..messages import MessageHeader
from ..messages.schemas import create_schema_publisher, create_schema_subscription
from ..pipeline import FrameKey, FreshnessGuard, PerceptionFrameRejected
from ..runtime.process_pool import (
    ProcessPoolTaskInterrupted, ProcessPoolTaskTimeout, ProcessPoolUnavailable,
  )
from ..messages.detectors import (
    AprilTagObservation,
    ImageDetectionRequest,
    ObjectDetectionObservation,
    SignDetectionCommand,
    SignDetectionObservation,
    TrafficLightObservation,
    thaw_metadata,
)

logger = logging.getLogger(__name__)


def _header(node, sequence, epoch, *, timestamp_ns=None):
    if timestamp_ns is None:
        timestamp_ns = node.bus.clock.now_ns()
    return MessageHeader(
        timestamp_ns=timestamp_ns,
        sequence=sequence,
        frame_id="camera_optical_frame",
        source_node=node.fully_qualified_name,
        valid=True,
        source_epoch=epoch,
    )


class _SynchronousDetectorNode(Node):
    """Bounded request facade with detector inference isolated from Executor."""

    detector_kind = ""
    result_message_type = object
    result_topic_default = ""
    REQUEST_QUEUE_DEPTH = 8
    WORKER_SHUTDOWN_TIMEOUT_S = 0.5

    def __init__(
        self, name, bus, *, detector, request_topic, result_topic=None,
        max_frame_age_ns=250_000_000, process_pool=None, latest_only=False,
        namespace="/", remappings=None,
    ):
        super().__init__(name, bus, namespace=namespace, remappings=remappings)
        if detector is None or not callable(getattr(detector, "detect", None)):
            raise TypeError("detector must provide detect()")
        if (
            isinstance(max_frame_age_ns, bool)
            or not isinstance(max_frame_age_ns, int)
            or max_frame_age_ns < 1
        ):
            raise ValueError("max_frame_age_ns must be a positive integer")
        if process_pool is not None and not callable(getattr(process_pool, "run", None)):
            raise TypeError("process_pool must provide run() or be None")
        if not isinstance(latest_only, bool):
            raise TypeError("latest_only must be bool")
        self.detector = detector
        self.process_pool = process_pool
        self.latest_only = latest_only
        self._process_pool_fallback = False
        self._process_pool_fallback_reason = None
        self.max_frame_age_ns = max_frame_age_ns
        self.request_topic = request_topic
        self.result_topic = result_topic or self.result_topic_default
        if not self.request_topic or not self.result_topic:
            raise ValueError("detector request and result topics are required")
        self.result_publisher = None
        self._request_subscription = None
        self._debug_results = OrderedDict()
        self._cancelled_requests = OrderedDict()
        self._request_lock = threading.RLock()
        self._request_condition = threading.Condition(self._request_lock)
        self._pending_requests = deque()
        self._processing_sequence = None
        self._worker_active = False
        self._worker_stop = False
        self._worker_thread = None
        self._request_error_handler = None
        self.last_error = None

    def on_configure(self):
        self.result_publisher = create_schema_publisher(
            self, self.result_topic, self.result_message_type, qos=STATE_BOUNDED
        )
        self._request_subscription = create_schema_subscription(
            self, self.request_topic, ImageDetectionRequest,
            self._on_request, qos=STATE_BOUNDED,
        )

    def on_activate(self):
        self._start_worker()

    def on_deactivate(self):
        with self._request_condition:
            pool_request_in_flight = self._processing_sequence is not None
        self._cancel_pending_requests("detector node deactivated")
        if pool_request_in_flight and self.process_pool is not None:
            # One request thread per detector may be blocked in a shared pool
            # call. Terminating the image-only pool wakes it immediately; all
            # participating detector nodes then fall back to their own threads.
            self._process_pool_fallback = True
            self._process_pool_fallback_reason = (
                "shared process pool stopped during detector deactivation"
            )
            for error in self.process_pool.shutdown():
                logger.warning(
                    "%s process-pool shutdown during deactivation: %s",
                    self.detector_kind, error,
                )

    def on_cleanup(self):
        self._stop_worker()
        with self._request_condition:
            self._debug_results.clear()
            self._cancelled_requests.clear()
        self.result_publisher = None
        self._request_subscription = None

    def on_shutdown(self):
        self._stop_worker()

    def _start_worker(self):
        with self._request_condition:
            self._worker_stop = False
            self._worker_active = True
            thread = self._worker_thread
            if thread is None or not thread.is_alive():
                thread = threading.Thread(
                    target=self._worker_loop,
                    name=f"detector-{self.detector_kind}-{self.name}",
                    daemon=True,
                )
                self._worker_thread = thread
                try:
                    thread.start()
                except Exception:
                    self._worker_thread = None
                    self._worker_active = False
                    raise
            self._request_condition.notify_all()

    def _mark_cancelled_locked(self, sequence):
        self._cancelled_requests[sequence] = True
        active_sequence = self._processing_sequence
        if active_sequence in self._cancelled_requests:
            self._cancelled_requests.move_to_end(active_sequence)
        while len(self._cancelled_requests) > 32:
            self._cancelled_requests.popitem(last=False)

    def _notify_request_error(self, sequence, error):
        self.last_error = f"{type(error).__name__}: {error}"
        handler = self._request_error_handler
        if handler is not None:
            try:
                handler(sequence, error)
            except Exception:
                logger.exception(
                    "%s request error callback failed for sequence %s",
                    self.detector_kind,
                    sequence,
                )
        if self.metrics is not None:
            self.metrics.try_increment(f"perception.{self.detector_kind}.errors")

    def _on_request(self, request):
        sequence = request.header.sequence
        if request.detector != self.detector_kind:
            self._notify_request_error(
                sequence,
                ValueError(
                    f"{self.fully_qualified_name} cannot process {request.detector!r}"
                ),
            )
            return

        superseded = []
        with self._request_condition:
            if (
                not self._worker_active
                or self._worker_stop
                or sequence in self._cancelled_requests
            ):
                rejected = RuntimeError(
                    f"{self.detector_kind} detector worker is not active"
                )
            else:
                rejected = None
                if self.latest_only:
                    while self._pending_requests:
                        old_request = self._pending_requests.popleft()
                        old_sequence = old_request.header.sequence
                        self._mark_cancelled_locked(old_sequence)
                        superseded.append(old_sequence)
                elif len(self._pending_requests) >= self.REQUEST_QUEUE_DEPTH:
                    rejected = RuntimeError(
                        f"{self.detector_kind} detector queue is full "
                        f"(limit {self.REQUEST_QUEUE_DEPTH})"
                    )
                    if self.metrics is not None:
                        self.metrics.try_increment(
                            f"perception.{self.detector_kind}.queue_rejected"
                        )
                if rejected is None:
                    self._pending_requests.append(request)
                    if self.metrics is not None:
                        self.metrics.try_set_gauge(
                            f"perception.{self.detector_kind}.queue_depth",
                            len(self._pending_requests),
                        )
                    self._request_condition.notify()

        if rejected is not None:
            self._notify_request_error(sequence, rejected)
        for old_sequence in superseded:
            if self.metrics is not None:
                self.metrics.try_increment(
                    f"perception.{self.detector_kind}.superseded"
                )
            self._notify_request_error(
                old_sequence,
                PerceptionFrameRejected(
                    "superseded",
                    sequence=old_sequence,
                    terminal_status="superseded",
                    message=(
                        f"{self.detector_kind} request {old_sequence} was replaced "
                        "before inference started"
                    ),
                ),
            )

    def _worker_loop(self):
        while True:
            with self._request_condition:
                while (
                    not self._pending_requests or not self._worker_active
                ) and not self._worker_stop:
                    self._request_condition.wait()
                if self._worker_stop:
                    return
                request = self._pending_requests.popleft()
                sequence = request.header.sequence
                self._processing_sequence = sequence
                if self.metrics is not None:
                    self.metrics.try_set_gauge(
                        f"perception.{self.detector_kind}.queue_depth",
                        len(self._pending_requests),
                    )

            try:
                self._process_request(request)
            except Exception:
                # The request caller receives a correlated error through the
                # client callback. Worker failures must not kill this thread.
                logger.exception(
                    "%s detector worker failed for request %s",
                    self.detector_kind,
                    sequence,
                )
            finally:
                with self._request_condition:
                    self._cancelled_requests.pop(sequence, None)
                    if self._processing_sequence == sequence:
                        self._processing_sequence = None
                    self._request_condition.notify_all()

    def _run_detector(self, request, local_inference):
        """Use the optional pool, degrading to the existing thread on pool loss."""
        if self.process_pool is None or self._process_pool_fallback:
            return local_inference()
        try:
            return self.process_pool.run(
                self.detector_kind, request.frame, request.debug_frame
            )
        except ProcessPoolTaskInterrupted as exc:
            # The task was already submitted to a pool that was terminated by
            # another detector's failure. Its completion state is unknown, so
            # this frame must not be replayed in the parent worker.
            self._process_pool_fallback = True
            self._process_pool_fallback_reason = (
                f"{type(exc).__name__}: {exc}"
            )[:300]
            logger.warning(
                "%s process-pool task was interrupted; rejecting this frame "
                "and using the local worker thread for subsequent frames: %s",
                self.detector_kind, self._process_pool_fallback_reason,
            )
            raise PerceptionFrameRejected(
                "detector_process_pool_interrupted",
                sequence=request.header.sequence,
                message=(
                    f"{self.detector_kind} inference was interrupted when the "
                    "shared process pool stopped; this frame was discarded"
                ),
            ) from exc
        except ProcessPoolTaskTimeout as exc:
            # The timed-out native task is discarded for this frame. Keep the
            # failed shared pool disabled so only later, fresh requests use the
            # detector's established local worker thread. Never replay this
            # frame in the parent process.
            self._process_pool_fallback = True
            self._process_pool_fallback_reason = (
                f"{type(exc).__name__}: {exc}"
            )[:300]
            logger.warning(
                "%s process-pool task timed out; rejecting this frame and "
                "using the local worker thread for subsequent frames: %s",
                self.detector_kind, self._process_pool_fallback_reason,
            )
            raise PerceptionFrameRejected(
                "detector_process_pool_timeout",
                sequence=request.header.sequence,
                message=(
                    f"{self.detector_kind} inference exceeded its process-pool "
                    "deadline; this frame was discarded"
                ),
            ) from exc
        except ProcessPoolUnavailable as exc:
            if self._is_cancelled(request.header.sequence):
                raise
            self._process_pool_fallback = True
            self._process_pool_fallback_reason = (
                f"{type(exc).__name__}: {exc}"
            )[:300]
            logger.warning(
                "%s process-pool unavailable; this detector is falling back "
                "to its existing worker thread: %s",
                self.detector_kind, self._process_pool_fallback_reason,
            )
            return local_inference()

    def _process_request(self, request):
        sequence = request.header.sequence
        if self._is_cancelled(sequence):
            return
        started_ns = time.monotonic_ns()
        try:
            freshness = FreshnessGuard.check_header(
                request.header,
                now_ns=self.bus.clock.now_ns(),
                max_age_ns=self.max_frame_age_ns,
            )
            if not freshness.fresh:
                raise PerceptionFrameRejected(
                    freshness.reason, sequence=sequence
                )

            observation, debug_frame = self.process(request)
            freshness = FreshnessGuard.check_header(
                observation.header,
                now_ns=self.bus.clock.now_ns(),
                max_age_ns=self.max_frame_age_ns,
            )
            if not freshness.fresh:
                raise PerceptionFrameRejected(
                    freshness.reason, sequence=sequence
                )

            with self._request_condition:
                if (
                    not self._worker_active
                    or self._worker_stop
                    or sequence in self._cancelled_requests
                ):
                    return
                self._debug_results[sequence] = debug_frame
                while len(self._debug_results) > 4:
                    self._debug_results.popitem(last=False)
                accepted = self.result_publisher.publish(observation)
                if accepted < 1:
                    self._debug_results.pop(sequence, None)
                    raise RuntimeError(
                        f"no active result subscriber for {self.result_topic}"
                    )
            self.last_error = None
            if self.metrics is not None:
                self.metrics.try_increment(f"perception.{self.detector_kind}.processed")
                self.metrics.try_observe_ns(
                    f"perception.{self.detector_kind}.duration_ns",
                    time.monotonic_ns() - started_ns,
                )
            self.heartbeat()
        except Exception as exc:
            self._notify_request_error(sequence, exc)
            if self.metrics is not None:
                self.metrics.try_observe_ns(
                    f"perception.{self.detector_kind}.duration_ns",
                    time.monotonic_ns() - started_ns,
                )

    def _cancel_pending_requests(self, reason):
        error = RuntimeError(f"{self.detector_kind} detector request cancelled: {reason}")
        with self._request_condition:
            self._worker_active = False
            pending_sequences = []
            while self._pending_requests:
                request = self._pending_requests.popleft()
                pending_sequences.append(request.header.sequence)
                self._mark_cancelled_locked(request.header.sequence)
            if self._processing_sequence is not None:
                pending_sequences.append(self._processing_sequence)
                self._mark_cancelled_locked(self._processing_sequence)
            self._debug_results.clear()
            self._request_condition.notify_all()
        for sequence in pending_sequences:
            self._notify_request_error(sequence, error)
        return tuple(pending_sequences)

    def _stop_worker(self):
        self._cancel_pending_requests("detector worker is shutting down")
        with self._request_condition:
            self._worker_stop = True
            self._request_condition.notify_all()
            thread = self._worker_thread

        if thread is not None and thread.is_alive():
            if threading.current_thread() is thread:
                raise RuntimeError("Detector worker cannot join itself")
            thread.join(self.WORKER_SHUTDOWN_TIMEOUT_S)
            if thread.is_alive():
                raise RuntimeError(
                    f"{self.detector_kind} detector worker shutdown timed out; "
                    "detector callback may be blocked"
                )
        with self._request_condition:
            if self._worker_thread is thread:
                self._worker_thread = None

    def worker_diagnostics(self):
        """Report this node's bounded FIFO worker without changing its lifecycle."""
        with self._request_condition:
            thread = self._worker_thread
            alive = bool(thread is not None and thread.is_alive())
            node_state = getattr(self.state, "value", str(self.state))
            if alive and self._worker_stop:
                state = "stopping"
            elif alive and self._worker_active:
                state = "running"
            elif alive:
                state = "paused"
            elif node_state in {"unconfigured", "inactive"}:
                state = "not_started"
            else:
                state = "stopped"
            worker = None
            if thread is not None:
                worker = {
                    "kind": "thread",
                    "name": thread.name,
                    "ident": thread.ident,
                }
            last_error = (
                str(self.last_error)[:300]
                if self.last_error is not None else None
            )
            return {
                "state": state,
                "available": alive and self._worker_active and not self._worker_stop,
                "thread_alive": alive,
                "worker": worker,
                "node_state": node_state,
                "queue_depth": len(self._pending_requests),
                "queue_capacity": self.REQUEST_QUEUE_DEPTH,
                "in_flight": self._processing_sequence is not None,
                "last_error": last_error,
                "inference_backend": (
                    "thread-fallback"
                    if self._process_pool_fallback
                    else "process-pool"
                    if self.process_pool is not None
                    and bool(self.process_pool.snapshot().get("available"))
                    else "thread"
                ),
                "process_pool_fallback_reason": self._process_pool_fallback_reason,
            }

    def take_debug_result(self, sequence):
        with self._request_lock:
            return self._debug_results.pop(sequence, None)

    def set_request_error_handler(self, callback):
        if callback is not None and not callable(callback):
            raise TypeError("request error handler must be callable or None")
        with self._request_lock:
            self._request_error_handler = callback

    def cancel_request(self, sequence):
        with self._request_condition:
            self._mark_cancelled_locked(sequence)
            if self._pending_requests:
                self._pending_requests = deque(
                    request for request in self._pending_requests
                    if request.header.sequence != sequence
                )
            self._debug_results.pop(sequence, None)
            self._request_condition.notify_all()
        if self._request_subscription is not None:
            self._request_subscription.discard_sequence(sequence)

    def _is_cancelled(self, sequence):
        with self._request_lock:
            return (
                not self._worker_active
                or self._worker_stop
                or sequence in self._cancelled_requests
            )

    def reopen(self):
        with self._request_condition:
            active_sequence = self._processing_sequence
            self._pending_requests.clear()
            self._debug_results.clear()
            self._cancelled_requests.clear()
            if active_sequence is not None:
                self._mark_cancelled_locked(active_sequence)
            self._worker_stop = False
            self._request_condition.notify_all()


class AprilTagDetectionNode(_SynchronousDetectorNode):
    detector_kind = "apriltag"
    result_message_type = AprilTagObservation
    result_topic_default = "/perception/apriltag/observations"

    def process(self, request):
        def local_inference():
            tags, debug_frame, largest_tag, coordinate = self.detector.detect(
                request.frame, request.debug_frame
            )
            return {
                "tags": tags, "debug_frame": debug_frame,
                "largest_tag": largest_tag, "coordinate": coordinate,
            }

        result = self._run_detector(request, local_inference)
        observation = AprilTagObservation(
            header=request.header,
            tag_count=len(result.get("tags") or ()),
            tags=tuple(result.get("tags") or ()),
            largest_tag=result.get("largest_tag"),
            coordinate=result.get("coordinate"),
        )
        return observation, result.get("debug_frame")


class TrafficLightDetectionNode(_SynchronousDetectorNode):
    detector_kind = "traffic_light"
    result_message_type = TrafficLightObservation
    result_topic_default = "/perception/traffic_light/observations"

    def process(self, request):
        def local_inference():
            color, debug_frame = self.detector.detect(request.frame)
            return {
                "color": color,
                "debug_frame": debug_frame,
                "detections": tuple(getattr(self.detector, "last_detections", ()) or ()),
                "roi": (
                    tuple(self.detector.last_roi)
                    if getattr(self.detector, "last_roi", None) is not None
                    else None
                ),
            }

        result = self._run_detector(request, local_inference)
        observation = TrafficLightObservation(
            header=request.header,
            color=result.get("color"),
            detections=tuple(result.get("detections") or ()),
            roi=tuple(result["roi"]) if result.get("roi") is not None else None,
        )
        return observation, result.get("debug_frame")


class ObjectDetectionNode(_SynchronousDetectorNode):
    detector_kind = "object"
    result_message_type = ObjectDetectionObservation
    result_topic_default = "/perception/object/observations"

    def process(self, request):
        def local_inference():
            detected, orange_percent, mask = self.detector.detect(request.frame)
            return {
                "detected": bool(detected),
                "percent": orange_percent,
                "component": self.detector.localize(request.frame, mask),
            }

        result = self._run_detector(request, local_inference)
        observation = ObjectDetectionObservation(
            header=request.header,
            detected=bool(result["detected"]),
            orange_percent=result["percent"],
            component=result.get("component"),
        )
        return observation, None


class _SynchronousDetectorClient:
    """Request/result topic client which preserves one-frame synchronous semantics."""

    detector_kind = ""
    result_message_type = object
    result_topic = ""

    def __init__(
        self, mode_node, detector_node, *, request_topic, timeout_s=2.0,
        max_frame_age_ns=250_000_000,
    ):
        if (
            isinstance(timeout_s, bool)
            or not isinstance(timeout_s, (int, float))
            or not math.isfinite(float(timeout_s))
            or timeout_s <= 0
        ):
            raise ValueError("timeout_s must be finite and positive")
        if (
            isinstance(max_frame_age_ns, bool)
            or not isinstance(max_frame_age_ns, int)
            or max_frame_age_ns < 1
        ):
            raise ValueError("max_frame_age_ns must be a positive integer")
        self.mode_node = mode_node
        self.detector_node = detector_node
        self._sequence = 0
        self._epoch = uuid.uuid4().hex
        self._condition = threading.Condition(threading.RLock())
        self._timeout_s = float(timeout_s)
        self._max_frame_age_ns = max_frame_age_ns
        self._pending = OrderedDict()
        self._async_waiters = {}
        self._results = OrderedDict()
        self._errors = OrderedDict()
        self._closed = False
        self._last_result_provenance = None
        self._request_publisher = create_schema_publisher(
            mode_node, request_topic, ImageDetectionRequest, qos=STATE_BOUNDED
        )
        self._result_subscription = create_schema_subscription(
            mode_node, self.result_topic, self.result_message_type,
            self._receive, qos=STATE_BOUNDED,
        )
        detector_node.set_request_error_handler(self._receive_error)

    @staticmethod
    def _complete_async_future(future, value=None, error=None):
        if future.done():
            return
        if error is not None:
            future.set_exception(error)
        else:
            future.set_result(value)

    def _receive(self, result):
        sequence = result.header.sequence
        with self._condition:
            if (
                result.header.source_epoch != self._epoch
                or sequence not in self._pending
            ):
                self.detector_node.take_debug_result(sequence)
                return
            waiter = self._async_waiters.get(sequence)
            if waiter is None:
                self._results[sequence] = result
                self._condition.notify_all()
                return
        loop, future = waiter
        try:
            loop.call_soon_threadsafe(
                self._complete_async_future, future, result, None
            )
        except RuntimeError:
            self.detector_node.take_debug_result(sequence)

    def _receive_error(self, sequence, error):
        with self._condition:
            if sequence not in self._pending:
                return
            waiter = self._async_waiters.get(sequence)
            if waiter is None:
                self._errors[sequence] = error
                self._condition.notify_all()
                return
        loop, future = waiter
        try:
            loop.call_soon_threadsafe(
                self._complete_async_future, future, None, error
            )
        except RuntimeError:
            logger.debug(
                "%s async result loop closed before error delivery for request %s",
                self.detector_kind, sequence,
            )

    @property
    def last_result_provenance(self):
        with self._condition:
            return (
                dict(self._last_result_provenance)
                if isinstance(self._last_result_provenance, dict) else None
            )

    def _request(
        self, frame, debug_frame=None, *,
        timestamp_ns=None, source_frame_key=None,
    ):
        with self._condition:
            self._last_result_provenance = None
        frame_key = None
        if source_frame_key is not None:
            try:
                if isinstance(source_frame_key, FrameKey):
                    frame_key = source_frame_key
                elif isinstance(source_frame_key, dict):
                    frame_key = FrameKey(
                        run_id=source_frame_key.get("run_id"),
                        source_epoch=source_frame_key.get("source_epoch"),
                        sequence=source_frame_key.get("sequence"),
                    )
                else:
                    raise TypeError("source_frame_key must be a FrameKey or mapping")
            except (TypeError, ValueError):
                raise ValueError("source_frame_key is invalid") from None
        if frame is None:
            raise ValueError(f"{self.detector_kind} frame cannot be None")
        clock = self.mode_node.bus.clock
        if timestamp_ns is None:
            timestamp_ns = clock.now_ns()
        freshness = FreshnessGuard.check(
            timestamp_ns,
            now_ns=clock.now_ns(),
            max_age_ns=self._max_frame_age_ns,
        )
        if not freshness.fresh:
            raise PerceptionFrameRejected(freshness.reason)

        with self._condition:
            if self._closed:
                raise RuntimeError(f"{self.detector_kind} detector client is closed")
            if len(self._pending) >= 8:
                raise RuntimeError(f"{self.detector_kind} detector already has 8 pending requests")
            self._sequence += 1
            sequence = self._sequence
            self._pending[sequence] = True
        try:
            request = ImageDetectionRequest(
                header=_header(
                    self.mode_node, sequence, self._epoch,
                    timestamp_ns=timestamp_ns,
                ),
                detector=self.detector_kind,
                frame=frame,
                debug_frame=debug_frame,
            )
            accepted = self._request_publisher.publish(request)
        except Exception:
            with self._condition:
                self._pending.pop(sequence, None)
            raise
        if accepted < 1:
            with self._condition:
                self._pending.pop(sequence, None)
            raise RuntimeError(
                f"no detector subscriber for {self.detector_kind} requests"
            )
        runner = getattr(getattr(self.mode_node, "context", None), "runner", None)
        if runner is not None:
            runner.wake()
        clock = self.mode_node.bus.clock
        deadline_ns = clock.now_ns() + int(self._timeout_s * 1_000_000_000)
        wall_deadline = time.monotonic() + self._timeout_s
        with self._condition:
            while (
                sequence not in self._results
                and sequence not in self._errors
                and not self._closed
            ):
                remaining = min(
                    (deadline_ns - clock.now_ns()) / 1_000_000_000,
                    wall_deadline - time.monotonic(),
                )
                if remaining <= 0:
                    break
                self._condition.wait(remaining)
            result = self._results.pop(sequence, None)
            error = self._errors.pop(sequence, None)
            self._pending.pop(sequence, None)
            closed = self._closed
        if result is None:
            self.detector_node.cancel_request(sequence)
            if isinstance(error, PerceptionFrameRejected):
                raise error
            if error is not None:
                raise RuntimeError(
                    f"{self.detector_kind} detector request {sequence} failed: "
                    f"{type(error).__name__}: {error}"
                ) from error
            if closed:
                raise RuntimeError(
                    f"{self.detector_kind} detector request {sequence} was cancelled"
                )
            raise RuntimeError(
                f"{self.detector_kind} detector request {sequence} timed out after "
                f"{self._timeout_s:.3f}s; result topic {self.result_topic}"
            )
        result_freshness = FreshnessGuard.check_header(
            result.header,
            now_ns=clock.now_ns(),
            max_age_ns=self._max_frame_age_ns,
        )
        if not result_freshness.fresh:
            self.detector_node.cancel_request(sequence)
            raise PerceptionFrameRejected(
                result_freshness.reason, sequence=sequence
            )
        if frame_key is not None:
            with self._condition:
                self._last_result_provenance = {
                    "frame_key": frame_key.as_dict(),
                    "detector": self.detector_kind,
                    "detector_request_sequence": sequence,
                    "detector_source_epoch": self._epoch,
                    "source_timestamp_ns": timestamp_ns,
                    "result_age_ns": result_freshness.age_ns,
                }
            runtime_context = getattr(self.mode_node, "context", None)
            trace = getattr(runtime_context, "trace", None)
            record = getattr(trace, "record", None)
            if callable(record):
                try:
                    record(
                        "auxiliary_detector_result",
                        frame_key=frame_key,
                        stage=self.detector_kind,
                        timestamp_ns=clock.now_ns(),
                        outcome="accepted",
                        details={
                            "frame_role": "auxiliary_detector_input",
                            "detector": self.detector_kind,
                            "detector_request_sequence": sequence,
                            "detector_source_epoch": self._epoch,
                            "source_timestamp_ns": timestamp_ns,
                            "result_age_ns": result_freshness.age_ns,
                        },
                    )
                except Exception:
                    logger.debug(
                        "Could not record auxiliary detector frame provenance",
                        exc_info=True,
                    )
        return sequence, result

    async def _request_async(
        self, frame, debug_frame=None, *,
        timestamp_ns=None, source_frame_key=None,
    ):
        """Await a correlated detector result without blocking the event-loop thread."""
        loop = asyncio.get_running_loop()
        with self._condition:
            self._last_result_provenance = None

        frame_key = None
        if source_frame_key is not None:
            try:
                if isinstance(source_frame_key, FrameKey):
                    frame_key = source_frame_key
                elif isinstance(source_frame_key, dict):
                    frame_key = FrameKey(
                        run_id=source_frame_key.get("run_id"),
                        source_epoch=source_frame_key.get("source_epoch"),
                        sequence=source_frame_key.get("sequence"),
                    )
                else:
                    raise TypeError("source_frame_key must be a FrameKey or mapping")
            except (TypeError, ValueError):
                raise ValueError("source_frame_key is invalid") from None

        if frame is None:
            raise ValueError(f"{self.detector_kind} frame cannot be None")
        clock = self.mode_node.bus.clock
        if timestamp_ns is None:
            timestamp_ns = clock.now_ns()
        freshness = FreshnessGuard.check(
            timestamp_ns,
            now_ns=clock.now_ns(),
            max_age_ns=self._max_frame_age_ns,
        )
        if not freshness.fresh:
            raise PerceptionFrameRejected(freshness.reason)

        future = loop.create_future()
        with self._condition:
            if self._closed:
                raise RuntimeError(f"{self.detector_kind} detector client is closed")
            if len(self._pending) >= 8:
                raise RuntimeError(
                    f"{self.detector_kind} detector already has 8 pending requests"
                )
            self._sequence += 1
            sequence = self._sequence
            self._pending[sequence] = True
            self._async_waiters[sequence] = (loop, future)

        published = False
        succeeded = False
        try:
            request = ImageDetectionRequest(
                header=_header(
                    self.mode_node, sequence, self._epoch,
                    timestamp_ns=timestamp_ns,
                ),
                detector=self.detector_kind,
                frame=frame,
                debug_frame=debug_frame,
            )
            accepted = self._request_publisher.publish(request)
            if accepted < 1:
                raise RuntimeError(
                    f"no detector subscriber for {self.detector_kind} requests"
                )
            published = True
            runner = getattr(
                getattr(self.mode_node, "context", None), "runner", None
            )
            if runner is not None:
                runner.wake()

            source_deadline_ns = timestamp_ns + self._max_frame_age_ns
            remaining_age_s = max(
                0.0, (source_deadline_ns - clock.now_ns()) / 1_000_000_000
            )
            wait_s = min(self._timeout_s, remaining_age_s)
            if wait_s <= 0:
                raise PerceptionFrameRejected(
                    "source_age_exceeded",
                    sequence=sequence,
                    message=f"{self.detector_kind} input expired before inference",
                )

            try:
                observation = await asyncio.wait_for(future, timeout=wait_s)
            except asyncio.TimeoutError as exc:
                raise PerceptionFrameRejected(
                    "detector_request_timeout",
                    sequence=sequence,
                    message=(
                        f"{self.detector_kind} request {sequence} exceeded its "
                        f"freshness deadline ({wait_s:.3f}s)"
                    ),
                ) from exc

            if observation.header.timestamp_ns != timestamp_ns:
                raise PerceptionFrameRejected(
                    "detector_source_timestamp_mismatch",
                    sequence=sequence,
                    message=(
                        f"{self.detector_kind} result timestamp does not match "
                        "the source camera capture"
                    ),
                )
            result_freshness = FreshnessGuard.check_header(
                observation.header,
                now_ns=clock.now_ns(),
                max_age_ns=self._max_frame_age_ns,
                deadline_ns=source_deadline_ns,
            )
            if not result_freshness.fresh:
                raise PerceptionFrameRejected(
                    result_freshness.reason, sequence=sequence
                )

            if frame_key is not None:
                provenance = {
                    "frame_key": frame_key.as_dict(),
                    "detector": self.detector_kind,
                    "detector_request_sequence": sequence,
                    "detector_source_epoch": self._epoch,
                    "source_timestamp_ns": timestamp_ns,
                    "result_age_ns": result_freshness.age_ns,
                }
                with self._condition:
                    self._last_result_provenance = provenance
                runtime_context = getattr(self.mode_node, "context", None)
                trace = getattr(runtime_context, "trace", None)
                record = getattr(trace, "record", None)
                if callable(record):
                    try:
                        record(
                            "auxiliary_detector_result",
                            frame_key=frame_key,
                            stage=self.detector_kind,
                            timestamp_ns=clock.now_ns(),
                            outcome="accepted",
                            details={
                                "frame_role": "auxiliary_detector_input",
                                "detector": self.detector_kind,
                                "detector_request_sequence": sequence,
                                "detector_source_epoch": self._epoch,
                                "source_timestamp_ns": timestamp_ns,
                                "result_age_ns": result_freshness.age_ns,
                                "execution_mode": "async-coordinated",
                            },
                        )
                    except Exception:
                        logger.debug(
                            "Could not record async detector result provenance",
                            exc_info=True,
                        )

            succeeded = True
            return sequence, observation
        except asyncio.CancelledError:
            raise
        except PerceptionFrameRejected:
            raise
        except Exception as error:
            raise RuntimeError(
                f"{self.detector_kind} async request {sequence} failed: "
                f"{type(error).__name__}: {error}"
            ) from error
        finally:
            with self._condition:
                self._async_waiters.pop(sequence, None)
                self._pending.pop(sequence, None)
            if published and not succeeded:
                self.detector_node.cancel_request(sequence)

    def cancel_pending(self, reason="detector client is shutting down"):
        with self._condition:
            self._closed = True
            self._last_result_provenance = None
            sequences = tuple(self._pending)
            waiters = tuple(self._async_waiters.items())
            self._pending.clear()
            self._async_waiters.clear()
            self._results.clear()
            self._errors.clear()
            self._condition.notify_all()
        for _sequence, (loop, future) in waiters:
            try:
                loop.call_soon_threadsafe(future.cancel)
            except RuntimeError:
                pass
        self.detector_node.set_request_error_handler(None)
        for sequence in sequences:
            self.detector_node.cancel_request(sequence)
        return reason

    def reopen(self):
        with self._condition:
            self._closed = False
            self._pending.clear()
            self._async_waiters.clear()
            self._results.clear()
            self._errors.clear()
        self.detector_node.reopen()
        self.detector_node.set_request_error_handler(self._receive_error)

    @staticmethod
    def _debug(detector_node, sequence):
        return detector_node.take_debug_result(sequence)


class AprilTagDetectionClient(_SynchronousDetectorClient):
    detector_kind = "apriltag"
    result_message_type = AprilTagObservation
    result_topic = "/perception/apriltag/observations"

    def detect(
        self, frame, debug_frame=None, *,
        timestamp_ns=None, source_frame_key=None,
    ):
        sequence, observation = self._request(
            frame, debug_frame, timestamp_ns=timestamp_ns,
            source_frame_key=source_frame_key,
        )
        tags, largest, coordinate = observation.to_legacy()
        return (
            tags,
            self._debug(self.detector_node, sequence),
            largest,
            coordinate,
        )

    async def detect_async(
        self, frame, debug_frame=None, *,
        timestamp_ns=None, source_frame_key=None,
    ):
        sequence, observation = await self._request_async(
            frame, debug_frame, timestamp_ns=timestamp_ns,
            source_frame_key=source_frame_key,
        )
        tags, largest, coordinate = observation.to_legacy()
        return (
            tags,
            self._debug(self.detector_node, sequence),
            largest,
            coordinate,
        )


class TrafficLightDetectionClient(_SynchronousDetectorClient):
    detector_kind = "traffic_light"
    result_message_type = TrafficLightObservation
    result_topic = "/perception/traffic_light/observations"

    def __init__(
        self, mode_node, detector_node, *, request_topic, timeout_s=2.0,
        max_frame_age_ns=250_000_000,
    ):
        super().__init__(
            mode_node, detector_node, request_topic=request_topic,
            timeout_s=timeout_s, max_frame_age_ns=max_frame_age_ns,
        )
        self.last_observation = None

    def detect(self, frame, *, timestamp_ns=None, source_frame_key=None):
        sequence, observation = self._request(
            frame, timestamp_ns=timestamp_ns,
            source_frame_key=source_frame_key,
        )
        self.last_observation = observation
        return observation.color, self._debug(self.detector_node, sequence)

    async def detect_async(self, frame, *, timestamp_ns=None, source_frame_key=None):
        sequence, observation = await self._request_async(
            frame, timestamp_ns=timestamp_ns,
            source_frame_key=source_frame_key,
        )
        self.last_observation = observation
        return observation.color, self._debug(self.detector_node, sequence)


class ObjectDetectionClient(_SynchronousDetectorClient):
    detector_kind = "object"
    result_message_type = ObjectDetectionObservation
    result_topic = "/perception/object/observations"

    def detect(self, frame, *, timestamp_ns=None, source_frame_key=None):
        _sequence, observation = self._request(
            frame, timestamp_ns=timestamp_ns,
            source_frame_key=source_frame_key,
        )
        return (
            observation.detected,
            observation.orange_percent,
            observation.to_component(),
        )

    async def detect_async(self, frame, *, timestamp_ns=None, source_frame_key=None):
        _sequence, observation = await self._request_async(
            frame, timestamp_ns=timestamp_ns,
            source_frame_key=source_frame_key,
        )
        return (
            observation.detected,
            observation.orange_percent,
            observation.to_component(),
        )


class SignDetectionNode(Node):
    """Topic facade around the existing bounded Async/Process sign worker."""

    def __init__(
        self, name, bus, *, worker=None,
        request_topic="/perception/sign/requests",
        result_topic="/perception/sign/observations",
        namespace="/", remappings=None,
    ):
        super().__init__(name, bus, namespace=namespace, remappings=remappings)
        self.worker = worker
        self.request_topic = request_topic
        self.result_topic = result_topic
        self.result_publisher = None
        self._command_subscription = None
        self._last_published_request_id = 0
        self._debug_results = OrderedDict()
        self._command_lock = threading.RLock()
        self._cancelled_commands = OrderedDict()
        self._command_completion_handler = None
        self.last_submitted_id = None
        self.last_error = None
        self._commands_enabled = False
        self._discard_through_request_id = 0

    def set_worker(self, worker):
        if worker is None:
            raise TypeError("sign worker cannot be None")
        if not callable(getattr(worker, "submit", None)) or not callable(getattr(worker, "latest", None)):
            raise TypeError("sign worker must provide submit() and latest()")
        # Serialize worker replacement with submit/poll callbacks. A runtime
        # can swap models while the middleware executor is active, but no
        # callback may keep using the previous worker after set_worker returns.
        with self._command_lock:
            if self.worker is not worker:
                self.worker = worker
                self._last_published_request_id = 0
                self.last_submitted_id = None
                self._discard_through_request_id = 0
                self._debug_results.clear()

    @staticmethod
    def _valid_request_id(value):
        return isinstance(value, int) and not isinstance(value, bool) and value > 0

    def on_configure(self):
        self.result_publisher = create_schema_publisher(
            self, self.result_topic, SignDetectionObservation, qos=STATE_BOUNDED
        )
        self._command_subscription = create_schema_subscription(
            self, self.request_topic, SignDetectionCommand,
            self._on_command, qos=SENSOR_LATEST,
        )

    def _on_command(self, command):
        command_id = command.header.sequence
        operation = command.operation
        outcome = None
        failure = None
        with self._command_lock:
            if command_id in self._cancelled_commands:
                self._cancelled_commands.pop(command_id, None)
                return
            if not self._commands_enabled:
                failure = RuntimeError("sign detector node is not active")
            else:
                worker = self.worker
                try:
                    if worker is None:
                        raise RuntimeError("sign detector has not been configured")
                    if operation == "submit":
                        options = {}
                        if command.confidence_threshold is not None:
                            options["confidence_threshold"] = command.confidence_threshold
                        if command.svm_rejection_threshold is not None:
                            options["svm_rejection_threshold"] = command.svm_rejection_threshold
                        if command.target_sign_types is not None:
                            options["target_sign_types"] = command.target_sign_types
                        options["frame_captured_at"] = command.frame_captured_at
                        request_id = worker.submit(
                            command.frame, command.debug_frame, **options
                        )
                        if self._valid_request_id(request_id):
                            self.last_submitted_id = request_id
                        outcome = request_id
                    elif operation == "poll":
                        outcome = self._publish_latest(command.max_age_s)
                    elif operation == "pause":
                        worker.pause()
                    elif operation == "resume":
                        worker.resume()
                    elif operation == "pause_requests":
                        pause = getattr(worker, "pause_requests", None)
                        if callable(pause):
                            pause()
                        else:
                            worker.pause()
                    elif operation == "resume_requests":
                        resume = getattr(worker, "resume_requests", None)
                        if callable(resume):
                            resume()
                        else:
                            worker.resume()
                except Exception as exc:
                    failure = exc
                    self.last_error = f"{type(exc).__name__}: {exc}"
            handler = self._command_completion_handler

        # A lifecycle transition waits for submit/poll to leave this lock.
        if handler is not None:
            try:
                handler(command_id, operation, outcome, failure)
            except Exception:
                pass
        if failure is not None:
            raise failure

    def set_command_completion_handler(self, callback):
        self._command_completion_handler = callback

    def cancel_command(self, command_id):
        with self._command_lock:
            self._cancelled_commands[command_id] = True
            while len(self._cancelled_commands) > 32:
                self._cancelled_commands.popitem(last=False)
        if self._command_subscription is not None:
            self._command_subscription.discard_sequence(command_id)

    def reopen(self):
        with self._command_lock:
            self._debug_results.clear()
            self._cancelled_commands.clear()

    def _is_command_cancelled(self, command_id):
        with self._command_lock:
            return command_id in self._cancelled_commands

    def _require_active_worker_locked(self):
        if not self._commands_enabled or getattr(self.state, "value", str(self.state)) != "active":
            raise RuntimeError("sign detector node is not active")
        worker = self.worker
        if worker is None:
            raise RuntimeError("sign detector has not been configured")
        return worker

    def submit_frame(
        self, frame, debug_frame=None, confidence_threshold=None,
        target_sign_types=None, frame_captured_at=None,
        svm_rejection_threshold=None,
    ):
        """Submit to the async sign worker without waiting for Executor dispatch.

        The mode loop already owns the captured frame and this adapter is in the
        same process. Going through a topic and then blocking for a command ACK
        adds no inference isolation; it only makes the control loop dependent on
        Executor scheduling. Worker.submit() is the bounded, non-blocking handoff.
        """
        with self._command_lock:
            worker = self._require_active_worker_locked()
            options = {}
            if confidence_threshold is not None:
                options["confidence_threshold"] = confidence_threshold
            if svm_rejection_threshold is not None:
                options["svm_rejection_threshold"] = svm_rejection_threshold
            if target_sign_types is not None:
                options["target_sign_types"] = target_sign_types
            if frame_captured_at is not None:
                options["frame_captured_at"] = frame_captured_at
            request_id = worker.submit(frame, debug_frame, **options)
            if self._valid_request_id(request_id):
                self.last_submitted_id = request_id
            return request_id

    def poll_latest(self, max_age_s=None):
        """Publish and return the latest worker result without an Executor round-trip."""
        with self._command_lock:
            self._require_active_worker_locked()
            return self._publish_latest(max_age_s)

    def control_worker(self, operation):
        """Apply a lightweight worker gate change from the owning mode thread."""
        with self._command_lock:
            worker = self._require_active_worker_locked()
            if operation == "pause":
                worker.pause()
            elif operation == "resume":
                worker.resume()
            elif operation == "pause_requests":
                pause = getattr(worker, "pause_requests", None)
                pause() if callable(pause) else worker.pause()
            elif operation == "resume_requests":
                resume = getattr(worker, "resume_requests", None)
                resume() if callable(resume) else worker.resume()
            else:
                raise ValueError(f"unsupported sign worker operation: {operation}")
        return True

    def _publish_latest(self, max_age_s=None):
        with self._command_lock:
            latest = self.worker.latest(max_age_s=max_age_s)
            if latest is None:
                return None
            if not isinstance(latest, (tuple, list)) or len(latest) < 4:
                raise TypeError("sign worker latest() returned an invalid result tuple")
            request_id = latest[0]
            if isinstance(request_id, bool) or not isinstance(request_id, int):
                raise TypeError("sign worker request id must be an integer")
            if request_id <= self._last_published_request_id:
                return None
            if request_id <= self._discard_through_request_id:
                # A request already handed to Async/Process may finish after
                # Node deactivation. Its result belongs to the old runtime
                # generation and must never be republished after recovery.
                self._last_published_request_id = request_id
                if self.metrics is not None:
                    self.metrics.try_increment("perception.sign.stale_lifecycle_results")
                return None

            result = dict(latest[1])
            debug_frame = result.pop("debug_frame", None)
            captured_at = (
                latest[4] if len(latest) >= 5 and latest[4] is not None else latest[2]
            )
            submitted_at = float(latest[2])
            completed_at = float(latest[3])
            observation = SignDetectionObservation(
                header=MessageHeader(
                    timestamp_ns=self.bus.clock.now_ns(),
                    sequence=request_id,
                    frame_id="camera_optical_frame",
                    source_node=self.fully_qualified_name,
                    valid=True,
                    source_epoch="sign-worker",
                ),
                request_id=request_id,
                result=result,
                submitted_at=submitted_at,
                completed_at=completed_at,
                frame_captured_at=float(captured_at),
            )
            accepted = self.result_publisher.publish(observation)
            if accepted < 1:
                raise RuntimeError(f"no active subscriber for {self.result_topic}")
            self._debug_results[request_id] = debug_frame
            while len(self._debug_results) > 8:
                self._debug_results.popitem(last=False)
            self._last_published_request_id = request_id
            if self.metrics is not None:
                self.metrics.try_increment("perception.sign.results_published")
                self.metrics.try_observe_ns(
                    "perception.sign.result_age_ns",
                    max(0, time.monotonic_ns() - int(float(captured_at) * 1_000_000_000)),
                )
            self.last_error = None
            return observation

    def worker_diagnostics(self):
        """Report the wrapped thread/process sign worker without owning it."""
        worker = self.worker
        if worker is None:
            return {
                "state": "disabled",
                "available": False,
                "worker_alive": False,
                "queue_depth": 0,
                "last_error": str(self.last_error)[:300] or None,
                "reason": "sign detector is not configured",
            }

        status = {}
        reader = getattr(worker, "status", None)
        if callable(reader):
            try:
                result = reader()
                if isinstance(result, dict):
                    status.update(result)
                else:
                    status["status_error"] = "worker status returned a non-mapping value"
            except Exception as exc:
                status["status_error"] = f"{type(exc).__name__}: {exc}"[:300]

        child = getattr(worker, "_worker", None)
        if child is None:
            child = getattr(worker, "_process", None)
        alive = status.get("worker_alive")
        if not isinstance(alive, bool) and child is not None:
            try:
                alive = bool(child.is_alive())
            except Exception:
                alive = None

        with self._command_lock:
            commands_enabled = self._commands_enabled
            node_state = getattr(self.state, "value", str(self.state))
        worker_paused = status.get("paused") is True
        requests_enabled = status.get("requests_enabled", True) is not False
        accepting = (
            alive is True
            and commands_enabled
            and node_state == "active"
            and not worker_paused
            and requests_enabled
        )
        if alive is True and accepting:
            state = "running"
        elif alive is True:
            state = "paused"
        elif alive is False:
            state = "stopped"
        else:
            state = "unknown"

        worker_info = None
        if child is not None:
            is_process = hasattr(child, "pid")
            worker_info = {
                "kind": "process" if is_process else "thread",
                "name": str(getattr(child, "name", "") or "")[:100] or None,
                "pid": getattr(child, "pid", None) if is_process else None,
                "ident": getattr(child, "ident", None) if not is_process else None,
            }
        else:
            worker_kind = (
                "process" if "process" in type(worker).__name__.lower()
                else "thread" if "async" in type(worker).__name__.lower()
                else "managed"
            )
            worker_info = {"kind": worker_kind, "name": type(worker).__name__}

        status.update({
            "state": state,
            "available": accepting,
            "accepting": accepting,
            "node_state": node_state,
            "worker_alive": alive,
            "worker": worker_info,
            "last_error": (
                str(status.get("last_error") or self.last_error)[:300]
                if (status.get("last_error") or self.last_error) is not None
                else None
            ),
        })
        return status

    def take_debug_result(self, request_id):
        with self._command_lock:
            return self._debug_results.pop(request_id, None)

    def on_activate(self):
        with self._command_lock:
            worker = self.worker
            if worker is not None:
                try:
                    latest = worker.latest()
                except Exception:
                    latest = None
                    logger.debug(
                        "Could not inspect previous sign result at activation",
                        exc_info=True,
                    )
                if (
                    isinstance(latest, (tuple, list))
                    and latest
                    and self._valid_request_id(latest[0])
                ):
                    self._discard_through_request_id = max(
                        self._discard_through_request_id, latest[0]
                    )
            self._commands_enabled = True

    def on_deactivate(self):
        with self._command_lock:
            self._commands_enabled = False
            if self._valid_request_id(self.last_submitted_id):
                self._discard_through_request_id = max(
                    self._discard_through_request_id, self.last_submitted_id
                )
            self._debug_results.clear()
            self._cancelled_commands.clear()

    def on_cleanup(self):
        self.on_deactivate()
        self.result_publisher = None
        self._command_subscription = None

    def on_shutdown(self):
        self.on_deactivate()


class SignDetectionClient:
    """Same-process facade for the sign worker with typed result-topic publication.

    Requests enter the worker through its bounded local handoff so the physical
    mode loop never waits for the middleware Executor to acknowledge an
    auxiliary frame. SignDetectionNode still publishes every new result as a
    typed SignDetectionObservation for graph consumers.
    """

    def __init__(self, mode_node, detector_node, *, request_topic, timeout_s=2.0):
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        self.mode_node = mode_node
        self.detector_node = detector_node
        self._request_topic = request_topic
        self._epoch = uuid.uuid4().hex
        self._sequence = 0
        self._condition = threading.Condition(threading.RLock())
        self._timeout_s = float(timeout_s)
        self._pending_commands = OrderedDict()
        self._command_outcomes = OrderedDict()
        self._latest = None
        self._request_publisher = create_schema_publisher(
            mode_node, request_topic, SignDetectionCommand, qos=SENSOR_LATEST
        )
        self._result_subscription = create_schema_subscription(
            mode_node, detector_node.result_topic, SignDetectionObservation,
            self._receive, qos=STATE_BOUNDED,
        )
        self._closed = False
        self._pending_command_frame_keys = {}
        self._source_frame_keys = OrderedDict()
        self._traced_source_request_ids = OrderedDict()
        detector_node.set_command_completion_handler(self._command_completed)

    @staticmethod
    def _normalize_source_frame_key(value):
        if value is None:
            return None
        try:
            if isinstance(value, FrameKey):
                frame_key = value
            elif isinstance(value, dict):
                frame_key = FrameKey(
                    run_id=value.get("run_id"),
                    source_epoch=value.get("source_epoch"),
                    sequence=value.get("sequence"),
                )
            else:
                raise TypeError("source_frame_key must be a FrameKey or mapping")
        except (TypeError, ValueError):
            raise ValueError("source_frame_key is invalid") from None
        return frame_key.as_dict()

    def _send(self, operation, *, source_frame_key=None, **kwargs):
        # Validate before reserving a sequence or changing pending state.
        frame_key = self._normalize_source_frame_key(source_frame_key)
        with self._condition:
            if self._closed:
                raise RuntimeError("sign detection client is closed")
            if self._pending_commands:
                raise RuntimeError("sign detector already has a pending command")
            self._sequence += 1
            sequence = self._sequence
            self._pending_commands[sequence] = operation
            if frame_key is not None:
                self._pending_command_frame_keys[sequence] = frame_key
        try:
            command = SignDetectionCommand(
                header=_header(self.mode_node, sequence, self._epoch),
                operation=operation,
                **kwargs,
            )
            accepted = self._request_publisher.publish(command)
        except Exception:
            with self._condition:
                self._pending_commands.pop(sequence, None)
                self._pending_command_frame_keys.pop(sequence, None)
            raise
        if accepted < 1:
            with self._condition:
                self._pending_commands.pop(sequence, None)
                self._pending_command_frame_keys.pop(sequence, None)
            raise RuntimeError("sign detector command was not accepted")
        runner = getattr(getattr(self.mode_node, "context", None), "runner", None)
        if runner is not None:
            runner.wake()
        clock = self.mode_node.bus.clock
        deadline_ns = clock.now_ns() + int(self._timeout_s * 1_000_000_000)
        wall_deadline = time.monotonic() + self._timeout_s
        with self._condition:
            while sequence not in self._command_outcomes and not self._closed:
                remaining = min(
                    (deadline_ns - clock.now_ns()) / 1_000_000_000,
                    wall_deadline - time.monotonic(),
                )
                if remaining <= 0:
                    break
                self._condition.wait(remaining)
            outcome = self._command_outcomes.pop(sequence, None)
            self._pending_commands.pop(sequence, None)
            self._pending_command_frame_keys.pop(sequence, None)
            closed = self._closed
        if outcome is None:
            self.detector_node.cancel_command(sequence)
            if closed:
                raise RuntimeError(
                    f"sign detector {operation} command {sequence} was cancelled"
                )
            raise RuntimeError(
                f"sign detector {operation} command {sequence} timed out after "
                f"{self._timeout_s:.3f}s"
            )
        completed_operation, value, error = outcome
        if error is not None:
            raise RuntimeError(
                f"sign detector {completed_operation} command {sequence} failed: "
                f"{type(error).__name__}: {error}"
            ) from error
        return value

    def _command_completed(self, sequence, operation, value, error):
        with self._condition:
            if sequence not in self._pending_commands:
                return
            frame_key = self._pending_command_frame_keys.pop(sequence, None)
            if (
                operation == "submit"
                and error is None
                and frame_key is not None
                and self.detector_node._valid_request_id(value)
            ):
                self._source_frame_keys[value] = frame_key
                while len(self._source_frame_keys) > 64:
                    self._source_frame_keys.popitem(last=False)
            self._command_outcomes[sequence] = (operation, value, error)
            while len(self._command_outcomes) > 8:
                self._command_outcomes.popitem(last=False)
            self._condition.notify_all()

    def cancel_pending(self, reason="sign detector client is shutting down"):
        with self._condition:
            self._closed = True
            commands = tuple(self._pending_commands)
            self._pending_commands.clear()
            self._command_outcomes.clear()
            self._pending_command_frame_keys.clear()
            self._source_frame_keys.clear()
            self._traced_source_request_ids.clear()
            self._latest = None
            self._condition.notify_all()
        self.detector_node.set_command_completion_handler(None)
        for sequence in commands:
            self.detector_node.cancel_command(sequence)
        return reason

    def reopen(self):
        with self._condition:
            self._closed = False
            self._pending_commands.clear()
            self._command_outcomes.clear()
            self._pending_command_frame_keys.clear()
            self._source_frame_keys.clear()
            self._traced_source_request_ids.clear()
            self._latest = None
        self.detector_node.reopen()
        self.detector_node.set_command_completion_handler(self._command_completed)

    def _store_observation(self, observation, debug_frame=None):
        result = observation.to_result()
        if debug_frame is not None:
            result["debug_frame"] = debug_frame
        item = (
            observation.request_id,
            result,
            observation.submitted_at,
            observation.completed_at,
            observation.frame_captured_at,
        )
        with self._condition:
            if self._latest is not None and self._latest[0] > observation.request_id:
                return
            if self._latest is not None and self._latest[0] == observation.request_id:
                if "debug_frame" in self._latest[1] and debug_frame is None:
                    return
            self._latest = item
            self._condition.notify_all()
        self._record_sign_frame_provenance(observation)

    def _record_sign_frame_provenance(self, observation):
        request_id = observation.request_id
        with self._condition:
            frame_key = self._source_frame_keys.get(request_id)
            if (
                frame_key is None
                or request_id in self._traced_source_request_ids
            ):
                return False
            self._traced_source_request_ids[request_id] = True
            while len(self._traced_source_request_ids) > 64:
                self._traced_source_request_ids.popitem(last=False)

        runtime_context = getattr(self.mode_node, "context", None)
        trace = getattr(runtime_context, "trace", None)
        record = getattr(trace, "record", None)
        if not callable(record):
            return False
        try:
            return bool(record(
                "auxiliary_detector_result",
                frame_key=frame_key,
                stage="sign",
                timestamp_ns=self.mode_node.bus.clock.now_ns(),
                outcome="accepted",
                details={
                    "frame_role": "auxiliary_detector_input",
                    "detector": "sign",
                    "detector_request_id": request_id,
                    "source_capture_at_s": float(observation.frame_captured_at),
                    "result_age_s": max(
                        0.0, time.monotonic() - float(observation.frame_captured_at)
                    ),
                },
            ))
        except Exception:
            logger.debug(
                "Could not record sign detector frame provenance",
                exc_info=True,
            )
            return False

    def source_frame_key_for_request(self, request_id):
        """Return the camera FrameKey associated with one sign-worker request."""
        if not self.detector_node._valid_request_id(request_id):
            return None
        with self._condition:
            frame_key = self._source_frame_keys.get(request_id)
            return dict(frame_key) if isinstance(frame_key, dict) else None

    def _receive(self, observation):
        debug_frame = self.detector_node.take_debug_result(observation.request_id)
        with self._condition:
            if self._closed:
                return
            self._store_observation(observation, debug_frame)

    def set_worker(self, worker):
        self.detector_node.set_worker(worker)

    @property
    def multiprocess(self):
        return bool(getattr(self.detector_node.worker, "multiprocess", False))

    def submit(
        self, frame, debug_frame=None, confidence_threshold=None,
        target_sign_types=None, frame_captured_at=None, source_frame_key=None,
        svm_rejection_threshold=None,
    ):
        if frame is None:
            return None
        frame_key = self._normalize_source_frame_key(source_frame_key)
        with self._condition:
            if self._closed:
                raise RuntimeError("sign detection client is closed")
        captured_at = (
            float(frame_captured_at)
            if frame_captured_at is not None
            else time.monotonic()
        )
        request_id = self.detector_node.submit_frame(
            frame,
            debug_frame,
            confidence_threshold=confidence_threshold,
            svm_rejection_threshold=svm_rejection_threshold,
            target_sign_types=target_sign_types,
            frame_captured_at=captured_at,
        )
        if frame_key is not None and self.detector_node._valid_request_id(request_id):
            with self._condition:
                self._source_frame_keys[request_id] = frame_key
                while len(self._source_frame_keys) > 64:
                    self._source_frame_keys.popitem(last=False)
        return request_id

    def latest(self, max_age_s=None):
        with self._condition:
            if self._closed:
                raise RuntimeError("sign detection client is closed")
        observation = self.detector_node.poll_latest(max_age_s=max_age_s)
        if observation is not None:
            debug_frame = self.detector_node.take_debug_result(observation.request_id)
            self._store_observation(observation, debug_frame)
        with self._condition:
            latest = self._latest
        if latest is None or max_age_s is None:
            return latest
        age = max(0.0, time.monotonic() - latest[4])
        return latest if age < max(0.0, float(max_age_s)) else None

    def pause(self):
        return self.detector_node.control_worker("pause")

    def resume(self):
        return self.detector_node.control_worker("resume")

    def pause_requests(self):
        return self.detector_node.control_worker("pause_requests")

    def resume_requests(self):
        return self.detector_node.control_worker("resume_requests")

    def wait_until_idle(self, timeout=None):
        worker = self.detector_node.worker
        if worker is None:
            return True
        wait = getattr(worker, "wait_until_idle", None)
        return bool(wait(timeout)) if callable(wait) else True

    def status(self):
        worker = self.detector_node.worker
        if worker is None:
            return {
                "worker_alive": False,
                "paused": True,
                "requests_enabled": False,
                "queue_depth": 0,
                "submitted": 0,
                "completed": 0,
                "failures": 0,
                "replaced": 0,
                "dropped": 0,
                "last_error": "sign detector is not configured",
            }
        return worker.status()

    def close(self):
        self.cancel_pending("sign detector client closed")
        worker = self.detector_node.worker
        if worker is None:
            return True
        close = getattr(worker, "close", None)
        if callable(close):
            # A previous close may have timed out while inference was still
            # running. Allow another call to wait for the worker to finish.
            return close()
        return True
