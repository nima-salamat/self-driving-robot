"""Read-only bridge from the sole serial owner's bounded telemetry buffer."""
import math
import threading
import time
import uuid

from ..communication import OverflowPolicy, QoSProfile, ReliabilityPolicy
from ..core.node import Node
from ..messages import ArduinoTelemetry, MessageHeader
from ..messages.schemas import create_schema_publisher


HARDWARE_TELEMETRY_QOS = QoSProfile(
    depth=1, overflow=OverflowPolicy.DROP_OLDEST,
    max_queue_age_ns=500_000_000,
    lifespan_ns=1_000_000_000,
    reliability=ReliabilityPolicy.BEST_EFFORT,
)


class ArduinoTelemetryNode(Node):
    """Publish buffered serial records without opening or reading the port."""

    def __init__(self, name, bus, *, connection, parser, namespace="/", remappings=None):
        super().__init__(name, bus, namespace=namespace, remappings=remappings)
        if not callable(getattr(connection, "telemetry_records", None)):
            raise TypeError("connection must expose telemetry_records()")
        if not callable(parser):
            raise TypeError("parser must be callable")
        self.connection = connection
        self.parser = parser
        self.publisher = None
        self._epoch = uuid.uuid4().hex
        self._sequence = 0
        self._last_record_key = None
        self._publish_lock = threading.RLock()
        self._active = False

    def on_configure(self):
        latest = self.connection.telemetry_records(limit=1)
        if latest and isinstance(latest[-1], dict):
            line = latest[-1].get("line")
            received_at = latest[-1].get("received_at")
            if isinstance(line, str) and isinstance(received_at, (int, float)) and not isinstance(received_at, bool):
                self._last_record_key = (float(received_at), line)
        # Use the hardware namespace topic, not a node-private name:
        # the physical mode subscribes to /hardware/arduino/telemetry.
        self.publisher = create_schema_publisher(
            self, "telemetry", ArduinoTelemetry, qos=HARDWARE_TELEMETRY_QOS
        )
        self.create_timer(100_000_000, self._publish_new_records)

    def on_activate(self):
        with self._publish_lock:
            self._active = True

    def on_deactivate(self):
        # A timer callback can already be in progress on the Executor thread.
        # Wait for it to leave the serial-buffer/parser/publication section before
        # deactivation completes, then reject any late timer dispatch.
        with self._publish_lock:
            self._active = False

    def on_cleanup(self):
        self.on_deactivate()
        with self._publish_lock:
            self.publisher = None

    def on_shutdown(self):
        self.on_deactivate()

    def _publish_new_records(self, _event=None):
        with self._publish_lock:
            if not self._active or self.publisher is None:
                return
            self._publish_new_records_locked()

    def _publish_new_records_locked(self):
        records = self.connection.telemetry_records(limit=1)
        for record in records:
            if not isinstance(record, dict):
                continue
            line = record.get("line")
            received_at = record.get("received_at")
            if not isinstance(line, str) or not line:
                continue
            if (isinstance(received_at, bool) or not isinstance(received_at, (int, float))
                    or not math.isfinite(float(received_at)) or received_at < 0):
                continue
            key = (float(received_at), line)
            if self._last_record_key is not None and key <= self._last_record_key:
                continue
            received_at_ns = int(float(received_at) * 1_000_000_000)
            now_monotonic_ns = time.monotonic_ns()
            age_ns = now_monotonic_ns - received_at_ns
            if len(line) > 512 or age_ns < 0 or age_ns > 1_000_000_000:
                continue
            status = self.parser(line)
            if isinstance(status, dict):
                safe_status = all(
                    value is None or isinstance(value, (str, bool, int))
                    or (
                        isinstance(value, float)
                        and math.isfinite(value)
                    )
                    for value in status.values()
                )
                if not safe_status:
                    status = None
            # Convert the serial owner's monotonic receive time into the
            # middleware clock domain. With SystemClock this is the original
            # receive timestamp; injected clocks preserve the same measured age.
            middleware_now_ns = self.bus.clock.now_ns()
            source_timestamp_ns = max(0, middleware_now_ns - age_ns)
            header = MessageHeader(
                timestamp_ns=source_timestamp_ns,
                sequence=self._sequence,
                frame_id="",
                source_node=self.fully_qualified_name,
                valid=True,
                source_epoch=self._epoch,
            )
            message = ArduinoTelemetry(
                header=header,
                received_at_ns=received_at_ns,
                line=line,
                parsed_status=status if isinstance(status, dict) else None,
            )
            self.publisher.publish(message)
            self._sequence += 1
            self._last_record_key = key
        self.heartbeat()

