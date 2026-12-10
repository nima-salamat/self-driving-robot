"""Independent middleware adapters for the physical robot's perception detectors.

Synchronous detectors execute on the mode's cooperative executor and return a
typed observation for the same frame. The sign adapter preserves the existing
latest-frame async/process worker and moves its requests/results across topics.
"""
from collections import OrderedDict
import logging
import math
import threading
import time
import uuid

from ..communication import PERCEPTION_LATEST, SENSOR_LATEST, STATE_BOUNDED
from ..core.node import Node
from ..messages import MessageHeader
from ..messages.schemas import create_schema_publisher, create_schema_subscription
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


def _header(node, sequence, epoch):
    return MessageHeader(
        timestamp_ns=node.bus.clock.now_ns(),
        sequence=sequence,
        frame_id="camera_optical_frame",
        source_node=node.fully_qualified_name,
        valid=True,
        source_epoch=epoch,
    )


class _SynchronousDetectorNode(Node):
    """Common request dispatch contract for one synchronous image detector."""

    detector_kind = ""
    result_message_type = object
    result_topic_default = ""

    def __init__(
        self, name, bus, *, detector, request_topic, result_topic=None,
        namespace="/", remappings=None,
    ):
        super().__init__(name, bus, namespace=namespace, remappings=remappings)
        if detector is None or not callable(getattr(detector, "detect", None)):
            raise TypeError("detector must provide detect()")
        self.detector = detector
        self.request_topic = request_topic
        self.result_topic = result_topic or self.result_topic_default
        if not self.request_topic or not self.result_topic:
            raise ValueError("detector request and result topics are required")
        self.result_publisher = None
        self._request_subscription = None
        self._debug_results = OrderedDict()
        self.last_error = None

    def on_configure(self):
        self.result_publisher = create_schema_publisher(
            self, self.result_topic, self.result_message_type, qos=STATE_BOUNDED
        )
        self._request_subscription = create_schema_subscription(
            self, self.request_topic, ImageDetectionRequest,
            self._on_request, qos=STATE_BOUNDED,
        )

    def _on_request(self, request):
        if request.detector != self.detector_kind:
            raise ValueError(
                f"{self.fully_qualified_name} cannot process {request.detector!r}"
            )
        started_ns = time.monotonic_ns()
        try:
            observation, debug_frame = self.process(request)
            accepted = self.result_publisher.publish(observation)
            if accepted < 1:
                raise RuntimeError(
                    f"no active result subscriber for {self.result_topic}"
                )
            self._debug_results[request.header.sequence] = debug_frame
            while len(self._debug_results) > 4:
                self._debug_results.popitem(last=False)
            self.last_error = None
            if self.metrics is not None:
                self.metrics.try_increment(f"perception.{self.detector_kind}.processed")
                self.metrics.try_observe_ns(
                    f"perception.{self.detector_kind}.duration_ns",
                    time.monotonic_ns() - started_ns,
                )
            self.heartbeat()
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            if self.metrics is not None:
                self.metrics.try_increment(f"perception.{self.detector_kind}.errors")
            raise

    def take_debug_result(self, sequence):
        return self._debug_results.pop(sequence, None)

    def on_deactivate(self):
        self._debug_results.clear()

    def on_cleanup(self):
        self._debug_results.clear()
        self.result_publisher = None
        self._request_subscription = None


class AprilTagDetectionNode(_SynchronousDetectorNode):
    detector_kind = "apriltag"
    result_message_type = AprilTagObservation
    result_topic_default = "/perception/apriltag/observations"

    def process(self, request):
        tags, debug_frame, largest_tag, coordinate = self.detector.detect(
            request.frame, request.debug_frame
        )
        observation = AprilTagObservation(
            header=request.header,
            tag_count=len(tags or ()),
            tags=tuple(tags or ()),
            largest_tag=largest_tag,
            coordinate=coordinate,
        )
        return observation, debug_frame


class TrafficLightDetectionNode(_SynchronousDetectorNode):
    detector_kind = "traffic_light"
    result_message_type = TrafficLightObservation
    result_topic_default = "/perception/traffic_light/observations"

    def process(self, request):
        color, debug_frame = self.detector.detect(request.frame)
        observation = TrafficLightObservation(
            header=request.header,
            color=color,
            detections=tuple(getattr(self.detector, "last_detections", ()) or ()),
            roi=(
                tuple(self.detector.last_roi)
                if getattr(self.detector, "last_roi", None) is not None
                else None
            ),
        )
        return observation, debug_frame


class ObjectDetectionNode(_SynchronousDetectorNode):
    detector_kind = "object"
    result_message_type = ObjectDetectionObservation
    result_topic_default = "/perception/object/observations"

    def process(self, request):
        detected, orange_percent, mask = self.detector.detect(request.frame)
        component = self.detector.localize(request.frame, mask)
        observation = ObjectDetectionObservation(
            header=request.header,
            detected=bool(detected),
            orange_percent=orange_percent,
            component=component,
        )
        return observation, None


class _SynchronousDetectorClient:
    """Request/result topic client which preserves one-frame synchronous semantics."""

    detector_kind = ""
    result_message_type = object
    result_topic = ""

    def __init__(self, mode_node, detector_node, *, request_topic):
        self.mode_node = mode_node
        self.detector_node = detector_node
        self._sequence = 0
        self._epoch = uuid.uuid4().hex
        self._lock = threading.RLock()
        self._results = OrderedDict()
        self._request_publisher = create_schema_publisher(
            mode_node, request_topic, ImageDetectionRequest, qos=STATE_BOUNDED
        )
        self._result_subscription = create_schema_subscription(
            mode_node, self.result_topic, self.result_message_type,
            self._receive, qos=STATE_BOUNDED,
        )

    def _receive(self, result):
        with self._lock:
            self._results[result.header.sequence] = result
            while len(self._results) > 4:
                self._results.popitem(last=False)

    def _request(self, frame, debug_frame=None):
        if frame is None:
            raise ValueError(f"{self.detector_kind} frame cannot be None")
        self._sequence += 1
        sequence = self._sequence
        request = ImageDetectionRequest(
            header=_header(self.mode_node, sequence, self._epoch),
            detector=self.detector_kind,
            frame=frame,
            debug_frame=debug_frame,
        )
        accepted = self._request_publisher.publish(request)
        if accepted < 1:
            raise RuntimeError(
                f"no detector subscriber for {self.detector_kind} requests"
            )
        self.mode_node.executor.spin_once(max_callbacks=32)
        with self._lock:
            result = self._results.pop(sequence, None)
        if result is None:
            detail = getattr(self.detector_node, "last_error", None)
            suffix = f": {detail}" if detail else ""
            raise RuntimeError(
                f"{self.detector_kind} result for frame {sequence} was not delivered{suffix}"
            )
        return sequence, result

    @staticmethod
    def _debug(detector_node, sequence):
        return detector_node.take_debug_result(sequence)


class AprilTagDetectionClient(_SynchronousDetectorClient):
    detector_kind = "apriltag"
    result_message_type = AprilTagObservation
    result_topic = "/perception/apriltag/observations"

    def detect(self, frame, debug_frame=None):
        sequence, observation = self._request(frame, debug_frame)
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

    def __init__(self, mode_node, detector_node, *, request_topic):
        super().__init__(mode_node, detector_node, request_topic=request_topic)
        self.last_observation = None

    def detect(self, frame):
        sequence, observation = self._request(frame)
        self.last_observation = observation
        return observation.color, self._debug(self.detector_node, sequence)


class ObjectDetectionClient(_SynchronousDetectorClient):
    detector_kind = "object"
    result_message_type = ObjectDetectionObservation
    result_topic = "/perception/object/observations"

    def detect(self, frame):
        _sequence, observation = self._request(frame)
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
        self.last_submitted_id = None
        self.last_error = None

    def set_worker(self, worker):
        if worker is None:
            raise TypeError("sign worker cannot be None")
        if not callable(getattr(worker, "submit", None)) or not callable(getattr(worker, "latest", None)):
            raise TypeError("sign worker must provide submit() and latest()")
        if self.worker is not worker:
            self.worker = worker
            self._last_published_request_id = 0
            self._debug_results.clear()

    def on_configure(self):
        self.result_publisher = create_schema_publisher(
            self, self.result_topic, SignDetectionObservation, qos=STATE_BOUNDED
        )
        self._command_subscription = create_schema_subscription(
            self, self.request_topic, SignDetectionCommand,
            self._on_command, qos=SENSOR_LATEST,
        )

    def _on_command(self, command):
        worker = self.worker
        if worker is None:
            self.last_error = "sign detector has not been configured"
            return
        operation = command.operation
        try:
            if operation == "submit":
                options = {}
                if command.confidence_threshold is not None:
                    options["confidence_threshold"] = command.confidence_threshold
                if command.target_sign_types is not None:
                    options["target_sign_types"] = command.target_sign_types
                options["frame_captured_at"] = command.frame_captured_at
                self.last_submitted_id = worker.submit(
                    command.frame, command.debug_frame, **options
                )
            elif operation == "poll":
                self._publish_latest(command.max_age_s)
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
            self.last_error = f"{type(exc).__name__}: {exc}"
            raise

    def _publish_latest(self, max_age_s=None):
        latest = self.worker.latest(max_age_s=max_age_s)
        if latest is None:
            return False
        if not isinstance(latest, (tuple, list)) or len(latest) < 4:
            raise TypeError("sign worker latest() returned an invalid result tuple")
        request_id = latest[0]
        if isinstance(request_id, bool) or not isinstance(request_id, int):
            raise TypeError("sign worker request id must be an integer")
        if request_id <= self._last_published_request_id:
            return False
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
        return True

    def take_debug_result(self, request_id):
        return self._debug_results.pop(request_id, None)

    def on_deactivate(self):
        self._debug_results.clear()

    def on_cleanup(self):
        self._debug_results.clear()
        self.result_publisher = None
        self._command_subscription = None


class SignDetectionClient:
    """Compatibility facade retaining the legacy sign worker API over topics."""

    def __init__(self, mode_node, detector_node, *, request_topic):
        self.mode_node = mode_node
        self.detector_node = detector_node
        self._request_topic = request_topic
        self._epoch = uuid.uuid4().hex
        self._sequence = 0
        self._lock = threading.RLock()
        self._latest = None
        self._request_publisher = create_schema_publisher(
            mode_node, request_topic, SignDetectionCommand, qos=SENSOR_LATEST
        )
        self._result_subscription = create_schema_subscription(
            mode_node, detector_node.result_topic, SignDetectionObservation,
            self._receive, qos=STATE_BOUNDED,
        )
        self._closed = False

    def _send(self, operation, **kwargs):
        if self._closed:
            raise RuntimeError("sign detection client is closed")
        self._sequence += 1
        command = SignDetectionCommand(
            header=_header(self.mode_node, self._sequence, self._epoch),
            operation=operation,
            **kwargs,
        )
        accepted = self._request_publisher.publish(command)
        if accepted < 1:
            raise RuntimeError("sign detector command was not accepted")
        self.mode_node.executor.spin_once(max_callbacks=32)

    def _receive(self, observation):
        debug_frame = self.detector_node.take_debug_result(observation.request_id)
        result = observation.to_result()
        if debug_frame is not None:
            result["debug_frame"] = debug_frame
        with self._lock:
            self._latest = (
                observation.request_id,
                result,
                observation.submitted_at,
                observation.completed_at,
                observation.frame_captured_at,
            )

    def set_worker(self, worker):
        self.detector_node.set_worker(worker)

    @property
    def multiprocess(self):
        return bool(getattr(self.detector_node.worker, "multiprocess", False))

    def submit(
        self, frame, debug_frame=None, confidence_threshold=None,
        target_sign_types=None, frame_captured_at=None,
    ):
        if frame is None:
            return None
        self.detector_node.last_submitted_id = None
        self._send(
            "submit",
            frame=frame,
            debug_frame=debug_frame,
            confidence_threshold=confidence_threshold,
            target_sign_types=target_sign_types,
            frame_captured_at=(
                float(frame_captured_at)
                if frame_captured_at is not None
                else time.monotonic()
            ),
        )
        return self.detector_node.last_submitted_id

    def latest(self, max_age_s=None):
        self._send("poll", max_age_s=max_age_s)
        with self._lock:
            latest = self._latest
        if latest is None or max_age_s is None:
            return latest
        age = max(0.0, time.monotonic() - latest[4])
        return latest if age < max(0.0, float(max_age_s)) else None

    def pause(self):
        self._send("pause")

    def resume(self):
        self._send("resume")

    def pause_requests(self):
        self._send("pause_requests")

    def resume_requests(self):
        self._send("resume_requests")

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
        self._closed = True
        worker = self.detector_node.worker
        if worker is None:
            return True
        close = getattr(worker, "close", None)
        if callable(close):
            # A previous close may have timed out while inference was still
            # running. Allow another call to wait for the worker to finish.
            return close()
        return True
