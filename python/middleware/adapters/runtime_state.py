"""Publish read-only snapshots from the existing odometry and safety owners."""
import time

from ..communication import OverflowPolicy, QoSProfile, ReliabilityPolicy
from ..core.node import Node
from ..messages import MessageHeader, OdometrySnapshot, SafetyStatus
from ..messages.schemas import create_schema_publisher


SNAPSHOT_QOS = QoSProfile(
    depth=1, overflow=OverflowPolicy.DROP_OLDEST,
    max_queue_age_ns=500_000_000,
    reliability=ReliabilityPolicy.BEST_EFFORT,
)


class RuntimeStateSnapshotNode(Node):
    """Read current state owners; never mutates motion or odometry state."""

    def __init__(self, name, bus, *, controller, odometry=None, namespace="/", remappings=None):
        super().__init__(name, bus, namespace=namespace, remappings=remappings)
        self.controller = controller
        self.odometry = odometry
        self._sequence = 0
        self._epoch = f"{self.fully_qualified_name}:{time.monotonic_ns()}"

    def on_configure(self):
        self.safety_publisher = create_schema_publisher(
            self, "/safety/status", SafetyStatus, qos=SNAPSHOT_QOS
        )
        self.odometry_publisher = (
            create_schema_publisher(self, "/state/odometry", OdometrySnapshot, qos=SNAPSHOT_QOS)
            if self.odometry is not None else None
        )
        self.create_timer(100_000_000, self._publish_snapshots)

    def _header(self, valid):
        header = MessageHeader(
            timestamp_ns=self.bus.clock.now_ns(), sequence=self._sequence,
            source_node=self.fully_qualified_name, valid=valid, source_epoch=self._epoch,
        )
        self._sequence += 1
        return header

    def _publish_snapshots(self, _event=None):
        controller = self.controller
        connection = getattr(controller, "connection", None)
        try:
            connected = bool(getattr(connection, "connected", False))
            enabled = bool(getattr(connection, "enabled", False))
            generation = getattr(connection, "connection_generation", 0)
            generation = generation if isinstance(generation, int) and not isinstance(generation, bool) else 0
            faults = getattr(controller, "firmware_safety_faults", lambda: [])()
            faults = tuple(sorted(str(item) for item in faults))
            inhibited = bool(getattr(controller, "motion_inhibited", True))
            reason = getattr(controller, "motion_inhibit_reason", None)
            ready = enabled and bool(getattr(controller, "hardware_ready", lambda: False)())
            stop_ack = bool(getattr(connection, "last_stop_acknowledged", False))
            valid = connection is not None
        except Exception:
            connected, enabled, generation, faults = False, False, 0, ()
            inhibited, reason, ready, stop_ack, valid = True, "status_unavailable", False, False, False
        status = SafetyStatus(
            header=self._header(valid), arduino_enabled=enabled,
            arduino_connected=connected, actuator_ready=ready,
            firmware_faults=faults, motion_inhibited=inhibited,
            inhibit_reason=reason, stop_acknowledged=stop_ack,
            connection_generation=max(0, generation),
        )
        self.safety_publisher.publish(status)

        if self.odometry_publisher is not None:
            try:
                snapshot = self.odometry.snapshot()
                message = OdometrySnapshot(
                    header=self._header(bool(snapshot.get("valid", False))),
                    valid=bool(snapshot.get("valid", False)),
                    reason=str(snapshot.get("reason") or "unknown"),
                    trajectory_available=bool(snapshot.get("trajectory_available", False)),
                    signed_pulses=snapshot.get("signed_pulses"),
                    travel_cm=snapshot["travel_cm"],
                    signed_distance_cm=snapshot["signed_distance_cm"],
                    x_cm=snapshot.get("x_cm"), y_cm=snapshot.get("y_cm"),
                    heading_rad=snapshot.get("heading_rad"),
                    sample_age_s=snapshot.get("sample_age_s"),
                )
                self.odometry_publisher.publish(message)
            except Exception:
                # Invalid/unavailable odometry must not interfere with control.
                pass
        self.heartbeat()

    def on_cleanup(self):
        self.safety_publisher = None
        self.odometry_publisher = None
