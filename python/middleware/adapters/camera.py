"""Safe image publication adapter for existing camera capture pipelines.

The adapter does not open, configure, or own a camera. Existing City/Race
capture loops pass their frames here, so sensor setup and capture cadence stay
unchanged during migration.
"""
from dataclasses import dataclass
import uuid

import numpy as np

from ..communication import SENSOR_LATEST, QoSProfile
from ..core.node import LifecycleState
from ..messages import FrameLease, ImageFrame, MessageHeader
from ..messages.schemas import create_schema_publisher


@dataclass(frozen=True)
class CameraPublishReceipt:
    sequence: int
    timestamp_ns: int
    raw_subscribers: int
    resized_subscribers: int
    source_epoch: str | None = None


class CameraFramePublisher:
    """Publish raw/resized uint8 frames through a lifecycle-owned Node.

    Payloads are copied and marked read-only by default. This is deliberate:
    Picamera2/OpenCV normally return owned arrays, but the optional shared-memory
    capture path returns views into a reusable slot. A middleware subscriber
    must not observe that slot being overwritten while it still holds a frame.

    Set copy_payload=False only when the caller guarantees that the underlying
    frame memory remains unchanged until every subscriber has finished.
    """

    _DEFAULT_ENCODING = {1: "mono8", 3: "bgr8", 4: "bgra8"}
    _VALID_ENCODINGS = {
        1: {"mono8"},
        3: {"bgr8", "rgb8"},
        4: {"bgra8", "rgba8"},
    }

    def __init__(
        self,
        node,
        *,
        raw_topic="~/image_raw",
        resized_topic="~/image_resized",
        qos=SENSOR_LATEST,
        frame_id="camera_optical_frame",
        encoding=None,
        copy_payload=True,
        on_buffer_released=None,
        source_epoch=None,
        max_frame_bytes=32 * 1024 * 1024,
    ):
        if not callable(getattr(node, "create_publisher", None)):
            raise TypeError("node must provide create_publisher()")
        if not isinstance(qos, QoSProfile):
            raise TypeError("qos must be a QoSProfile")
        if not isinstance(frame_id, str) or not frame_id:
            raise ValueError("frame_id must be a non-empty string")
        if encoding is not None and not isinstance(encoding, str):
            raise TypeError("encoding must be a string or None")
        if not isinstance(copy_payload, bool):
            raise TypeError("copy_payload must be bool")
        if not copy_payload and not callable(on_buffer_released):
            raise ValueError(
                "copy_payload=False requires on_buffer_released so the producer "
                "can safely reuse the buffer after all subscribers release it"
            )
        if on_buffer_released is not None and not callable(on_buffer_released):
            raise TypeError("on_buffer_released must be callable or None")
        if (
            isinstance(max_frame_bytes, bool)
            or not isinstance(max_frame_bytes, int)
            or max_frame_bytes < 1
        ):
            raise ValueError("max_frame_bytes must be a positive integer")
        if source_epoch is None:
            source_epoch = uuid.uuid4().hex
        if not isinstance(source_epoch, str) or not source_epoch:
            raise ValueError("source_epoch must be a non-empty string")

        self.node = node
        self.raw_topic = raw_topic
        self.resized_topic = resized_topic
        self.qos = qos
        self.frame_id = frame_id
        self.encoding = encoding
        self.copy_payload = copy_payload
        self.on_buffer_released = on_buffer_released
        self.max_frame_bytes = max_frame_bytes
        self.source_epoch = source_epoch
        self._sequence = 0
        self._last_timestamp_ns = -1
        self._create_publishers()

    @property
    def next_sequence(self):
        """Sequence that the next accepted capture publication will receive."""
        return self._sequence + 1

    def _create_publishers(self):
        raw_publisher = create_schema_publisher(
            self.node, self.raw_topic, ImageFrame, qos=self.qos
        )
        try:
            resized_publisher = create_schema_publisher(
                self.node, self.resized_topic, ImageFrame, qos=self.qos
            )
        except Exception:
            # Endpoint creation is transactional: do not leave a raw publisher
            # behind if the resized endpoint cannot be registered.
            raw_publisher.close()
            if raw_publisher in self.node._publishers:
                self.node._publishers.remove(raw_publisher)
            raise
        self.raw_publisher = raw_publisher
        self.resized_publisher = resized_publisher

    def rebind(self):
        """Recreate endpoint handles after Node.cleanup(), before reconfigure."""
        if self.node.state not in (LifecycleState.UNCONFIGURED, LifecycleState.INACTIVE):
            raise RuntimeError("Camera publishers can only be rebound before node activation")
        raw_closed = self.raw_publisher.closed
        resized_closed = self.resized_publisher.closed
        if not raw_closed and not resized_closed:
            return False
        if raw_closed != resized_closed:
            raise RuntimeError("Camera publisher endpoints are in an inconsistent lifecycle state")
        self._create_publishers()
        return True

    def _on_buffer_lease_released(self, data):
        metrics = getattr(self.node, "metrics", None)
        try:
            self.on_buffer_released(data)
        except Exception:
            if metrics is not None:
                metrics.try_increment("camera.buffer_release_errors")
        else:
            if metrics is not None:
                metrics.try_increment("camera.buffer_leases_released")

    def _prepare_payload(self, frame):
        if frame is None:
            raise ValueError("camera frame cannot be None")
        array = np.asarray(frame)
        if array.dtype != np.uint8:
            raise TypeError("camera frames must use uint8 pixels")
        if array.ndim == 2:
            channels = 1
        elif array.ndim == 3 and array.shape[2] in (3, 4):
            channels = int(array.shape[2])
        else:
            raise ValueError("camera frame shape must be HxW, HxWx3, or HxWx4")
        height, width = array.shape[:2]
        if height < 1 or width < 1:
            raise ValueError("camera frame dimensions must be non-zero")
        if array.nbytes > self.max_frame_bytes:
            raise ValueError(
                f"camera frame exceeds max_frame_bytes ({array.nbytes} > {self.max_frame_bytes})"
            )

        encoding = self.encoding or self._DEFAULT_ENCODING[channels]
        if encoding not in self._VALID_ENCODINGS[channels]:
            raise ValueError(
                f"encoding {encoding!r} is invalid for {channels} channel(s)"
            )

        if self.copy_payload:
            array = np.array(array, copy=True, order="C")
        else:
            array = array.view()
        # The message contract is immutable. A consumer that needs to mutate
        # pixels must make its own working copy.
        array.flags.writeable = False
        return array, width, height, channels, encoding

    def publish_capture(self, raw_frame, resized_frame=None, *, timestamp_ns=None):
        """Publish one capture pair and return the number of matched subscribers."""
        if timestamp_ns is None:
            timestamp_ns = self.node.bus.clock.now_ns()
        if (
            isinstance(timestamp_ns, bool)
            or not isinstance(timestamp_ns, int)
            or timestamp_ns < 0
        ):
            raise ValueError("timestamp_ns must be a non-negative integer")
        if timestamp_ns < self._last_timestamp_ns:
            raise ValueError("camera timestamps must be monotonic")
        if timestamp_ns > self.node.bus.clock.now_ns():
            raise ValueError("camera timestamp cannot be in the future of the middleware clock")

        raw_data, raw_width, raw_height, raw_channels, raw_encoding = (
            self._prepare_payload(raw_frame)
        )
        if resized_frame is raw_frame:
            resized_data = raw_data
            resized_width, resized_height = raw_width, raw_height
            resized_channels, resized_encoding = raw_channels, raw_encoding
        elif resized_frame is not None:
            (
                resized_data,
                resized_width,
                resized_height,
                resized_channels,
                resized_encoding,
            ) = self._prepare_payload(resized_frame)
        else:
            resized_data = None

        sequence = self._sequence + 1
        raw_lease = None
        resized_lease = None
        try:
            if not self.copy_payload:
                raw_lease = FrameLease(
                    raw_data, self._on_buffer_lease_released,
                    release_value=raw_frame,
                )
                if resized_data is raw_data:
                    resized_lease = raw_lease
                elif resized_data is not None:
                    resized_lease = FrameLease(
                        resized_data, self._on_buffer_lease_released,
                        release_value=resized_frame,
                    )

            header = MessageHeader(
                timestamp_ns=timestamp_ns,
                sequence=sequence,
                frame_id=self.frame_id,
                source_node=self.node.fully_qualified_name,
                valid=True,
                source_epoch=self.source_epoch,
            )
            raw_message = ImageFrame(
                header, raw_width, raw_height, raw_channels, raw_encoding,
                raw_data, lease=raw_lease,
            )
            resized_message = None
            if resized_data is not None:
                resized_message = ImageFrame(
                    header,
                    resized_width,
                    resized_height,
                    resized_channels,
                    resized_encoding,
                    resized_data,
                    lease=resized_lease,
                )
                raw_count, resized_count = self.node.bus.publish_batch((
                    (self.raw_publisher, raw_message),
                    (self.resized_publisher, resized_message),
                ))
            else:
                raw_count = self.raw_publisher.publish(raw_message)
                resized_count = 0

            # Do not consume a sequence number or timestamp when a batch is rejected.
            self._sequence = sequence
            self._last_timestamp_ns = timestamp_ns
            metrics = getattr(self.node, "metrics", None)
            if metrics is not None:
                raw_bytes = int(getattr(raw_data, "nbytes", len(raw_data)))
                resized_bytes = (
                    int(getattr(resized_data, "nbytes", len(resized_data)))
                    if resized_data is not None else 0
                )
                metrics.try_increment("camera.frames_published")
                metrics.try_increment("camera.bytes_published", raw_bytes + resized_bytes)
                metrics.try_observe_ns(
                    "camera.capture_age_ns",
                    self.node.bus.clock.now_ns() - timestamp_ns,
                )
                if self.copy_payload:
                    metrics.try_increment("camera.copy_bytes", raw_bytes + resized_bytes)
            return CameraPublishReceipt(
                sequence, timestamp_ns, raw_count, resized_count,
                source_epoch=self.source_epoch,
            )
        finally:
            if resized_lease is not None and resized_lease is not raw_lease:
                resized_lease.release_owner()
            if raw_lease is not None:
                raw_lease.release_owner()
