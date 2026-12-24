"""Publish read-only snapshots from the existing odometry and safety owners."""
import logging
import math
import threading
import time

from ..communication import OverflowPolicy, QoSProfile, ReliabilityPolicy
from ..core.node import Node
from ..messages import MessageHeader, OdometrySnapshot, SafetyStatus
from ..messages.schemas import create_schema_publisher


logger = logging.getLogger(__name__)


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
        self._last_transform_timestamp_ns = None
        self._snapshot_lock = threading.RLock()
        self._snapshot_active = False
        self._inactive_state_reason = None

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

    def _update_odometry_transform(self, snapshot):
        """Publish a fresh calibrated odom -> base_link pose, or remove stale TF."""
        transforms = getattr(self.context, "transforms", None)
        if transforms is None:
            return False

        def invalidate():
            remove = getattr(transforms, "remove_dynamic_transform", None)
            if callable(remove):
                remove("odom", "base_link")
            self._last_transform_timestamp_ns = None
            if self.metrics is not None:
                self.metrics.try_increment("world_model.tf_invalidated")
            return False

        if not isinstance(snapshot, dict):
            return invalidate()

        valid = snapshot.get("valid") is True
        calibrated = snapshot.get("trajectory_available") is True
        age = snapshot.get("sample_age_s")
        timestamp_ns = snapshot.get("sample_timestamp_ns")
        pose = (snapshot.get("x_cm"), snapshot.get("y_cm"), snapshot.get("heading_rad"))
        if (
            not valid
            or not calibrated
            or isinstance(age, bool)
            or not isinstance(age, (int, float))
            or not math.isfinite(float(age))
            or age < 0
            or age > float(getattr(self.odometry, "max_sample_age_s", 0.5))
            or isinstance(timestamp_ns, bool)
            or not isinstance(timestamp_ns, int)
            or timestamp_ns < 0
            or any(
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
                for value in pose
            )
        ):
            return invalidate()

        now_ns = self.bus.clock.now_ns()
        if timestamp_ns > now_ns:
            return invalidate()
        if (
            self._last_transform_timestamp_ns is not None
            and timestamp_ns <= self._last_transform_timestamp_ns
        ):
            # A repeated snapshot does not constitute a new odometry sample.
            return False

        x_cm, y_cm, heading_rad = (float(value) for value in pose)
        half_heading = heading_rad * 0.5
        try:
            transforms.set_transform(
                "odom",
                "base_link",
                timestamp_ns,
                translation=(x_cm / 100.0, y_cm / 100.0, 0.0),
                rotation_xyzw=(0.0, 0.0, math.sin(half_heading), math.cos(half_heading)),
            )
        except Exception:
            logger.exception("Could not update odometry transform")
            return invalidate()

        self._last_transform_timestamp_ns = timestamp_ns
        if self.metrics is not None:
            self.metrics.try_increment("world_model.tf_updates")
            self.metrics.try_set_gauge(
                "world_model.odometry_age_ns", max(0, now_ns - timestamp_ns)
            )
        return True

    def _update_world_state(self, safety, odometry):
        """Atomically publish small safety and odometry snapshots to StateStore."""
        state_store = getattr(self, "state_store", None)
        if state_store is None:
            return None

        safety_state = {
            "valid": bool(safety.header.valid),
            "timestamp_ns": safety.header.timestamp_ns,
            "arduino_enabled": safety.arduino_enabled,
            "arduino_connected": safety.arduino_connected,
            "actuator_ready": safety.actuator_ready,
            "firmware_faults": tuple(safety.firmware_faults),
            "motion_inhibited": safety.motion_inhibited,
            "inhibit_reason": safety.inhibit_reason,
            "stop_acknowledged": safety.stop_acknowledged,
            "connection_generation": safety.connection_generation,
        }
        if odometry is None:
            odometry_state = {
                "available": False,
                "valid": False,
                "reason": "odometry_unavailable",
            }
        else:
            odometry_state = {
                "available": True,
                "valid": odometry.valid,
                "reason": odometry.reason,
                "timestamp_ns": odometry.header.timestamp_ns,
                "sample_timestamp_ns": getattr(
                    self, "_latest_odometry_sample_timestamp_ns", None
                ),
                "trajectory_available": odometry.trajectory_available,
                "signed_pulses": odometry.signed_pulses,
                "travel_cm": odometry.travel_cm,
                "signed_distance_cm": odometry.signed_distance_cm,
                "x_cm": odometry.x_cm,
                "y_cm": odometry.y_cm,
                "heading_rad": odometry.heading_rad,
                "sample_age_s": odometry.sample_age_s,
            }
        try:
            version = state_store.update({
                "safety/status": safety_state,
                "state/odometry": odometry_state,
            })
        except Exception:
            logger.exception("Could not update Middleware world state")
            if self.metrics is not None:
                self.metrics.try_increment("world_model.state_update_errors")
            return None

        if self.metrics is not None:
            self.metrics.try_increment("world_model.state_updates")
            self.metrics.try_set_gauge("world_model.state_version", version)
        return version

    def on_activate(self):
        with self._snapshot_lock:
            self._snapshot_active = True
            self._inactive_state_reason = None

    def _invalidate_retained_state(self, reason):
        """Mark retained snapshots unusable and remove the last dynamic pose."""
        now_ns = self.bus.clock.now_ns()
        transforms = getattr(self.context, "transforms", None)
        if transforms is not None:
            removed = transforms.remove_dynamic_transform("odom", "base_link")
            if removed and self.metrics is not None:
                self.metrics.try_increment("world_model.tf_invalidated")
        self._last_transform_timestamp_ns = None

        state_store = getattr(self, "state_store", None)
        changes = {}
        if state_store is not None:
            previous_safety = state_store.get("safety/status")
            if isinstance(previous_safety, dict):
                safety_state = dict(previous_safety)
                safety_state.update({
                    "valid": False,
                    "timestamp_ns": now_ns,
                    "actuator_ready": False,
                    "motion_inhibited": True,
                    "inhibit_reason": reason,
                    "stop_acknowledged": False,
                })
                changes["safety/status"] = safety_state

            previous_odometry = state_store.get("state/odometry")
            if isinstance(previous_odometry, dict):
                odometry_state = dict(previous_odometry)
                odometry_state.update({
                    "available": self.odometry is not None,
                    "valid": False,
                    "reason": reason,
                    "timestamp_ns": now_ns,
                    "sample_timestamp_ns": None,
                    "trajectory_available": False,
                    "sample_age_s": None,
                    "x_cm": None,
                    "y_cm": None,
                    "heading_rad": None,
                })
                changes["state/odometry"] = odometry_state

            if changes:
                try:
                    state_store.update(changes)
                except Exception:
                    logger.exception("Could not invalidate retained middleware world state")
                    if self.metrics is not None:
                        self.metrics.try_increment("world_model.state_invalidation_errors")

        self._inactive_state_reason = reason

    def _stop_snapshots(self, reason):
        # The same lock covers the full periodic read/publish/update operation.
        # Deactivation waits for an in-flight snapshot, then invalidates it;
        # callbacks arriving after that point are rejected.
        with self._snapshot_lock:
            was_active = self._snapshot_active
            self._snapshot_active = False
            if was_active:
                self._invalidate_retained_state(reason)

    def on_deactivate(self):
        self._stop_snapshots("runtime_state_node_inactive")

    def on_cleanup(self):
        self._stop_snapshots("runtime_state_node_cleaned")
        self.safety_publisher = None
        self.odometry_publisher = None

    def on_shutdown(self):
        self._stop_snapshots("runtime_state_node_shutdown")

    def _publish_snapshots(self, _event=None):
        with self._snapshot_lock:
            if not self._snapshot_active:
                return
            self._publish_snapshots_locked()

    def _publish_snapshots_locked(self):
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

        odometry_message = None
        odometry_source_timestamp_ns = None
        odometry_snapshot = None
        if self.odometry_publisher is not None:
            try:
                odometry_snapshot = self.odometry.snapshot()
                odometry_source_timestamp_ns = odometry_snapshot.get(
                    "sample_timestamp_ns"
                )
                odometry_message = OdometrySnapshot(
                    header=self._header(bool(odometry_snapshot.get("valid", False))),
                    valid=bool(odometry_snapshot.get("valid", False)),
                    reason=str(odometry_snapshot.get("reason") or "unknown"),
                    trajectory_available=bool(
                        odometry_snapshot.get("trajectory_available", False)
                    ),
                    signed_pulses=odometry_snapshot.get("signed_pulses"),
                    travel_cm=odometry_snapshot["travel_cm"],
                    signed_distance_cm=odometry_snapshot["signed_distance_cm"],
                    x_cm=odometry_snapshot.get("x_cm"),
                    y_cm=odometry_snapshot.get("y_cm"),
                    heading_rad=odometry_snapshot.get("heading_rad"),
                    sample_age_s=odometry_snapshot.get("sample_age_s"),
                    sample_timestamp_ns=odometry_source_timestamp_ns,
                )
                self.odometry_publisher.publish(odometry_message)
                self._update_odometry_transform(odometry_snapshot)
            except Exception:
                # State/TF publication is diagnostic and must not interfere with control.
                logger.exception("Could not publish odometry snapshot")
                self._update_odometry_transform(None)
                if self.metrics is not None:
                    self.metrics.try_increment("world_model.odometry_publish_errors")
                odometry_message = None

        self._latest_odometry_sample_timestamp_ns = odometry_source_timestamp_ns
        self._update_world_state(status, odometry_message)
        self.heartbeat()

