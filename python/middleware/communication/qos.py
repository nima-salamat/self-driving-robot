"""Bounded local delivery policies inspired by ROS 2 QoS.

These policies are enforced by the in-process transport; they are not DDS
wire-level guarantees.
"""
from dataclasses import dataclass
from enum import Enum


class OverflowPolicy(str, Enum):
    DROP_OLDEST = "drop_oldest"
    DROP_NEWEST = "drop_newest"


class ReliabilityPolicy(str, Enum):
    BEST_EFFORT = "best_effort"
    RELIABLE = "reliable"


class DurabilityPolicy(str, Enum):
    VOLATILE = "volatile"
    TRANSIENT_LOCAL = "transient_local"


class LivelinessPolicy(str, Enum):
    AUTOMATIC = "automatic"
    MANUAL_BY_TOPIC = "manual_by_topic"


class QoSIncompatibleError(ValueError):
    """Raised when offered and requested endpoint policies cannot connect."""


class BackpressureError(RuntimeError):
    """A reliable local publication cannot be admitted without dropping data."""


@dataclass(frozen=True)
class QoSProfile:
    depth: int = 1
    overflow: OverflowPolicy = OverflowPolicy.DROP_OLDEST
    max_age_ns: int | None = None
    max_queue_age_ns: int | None = None
    max_consecutive_failures: int | None = None
    enforce_sequence: bool = False
    max_sequence_sources: int = 64
    reliability: ReliabilityPolicy = ReliabilityPolicy.RELIABLE
    durability: DurabilityPolicy = DurabilityPolicy.VOLATILE
    deadline_ns: int | None = None
    lifespan_ns: int | None = None
    liveliness: LivelinessPolicy = LivelinessPolicy.AUTOMATIC
    liveliness_lease_duration_ns: int | None = None

    def __post_init__(self):
        if isinstance(self.depth, bool) or not isinstance(self.depth, int) or self.depth < 1:
            raise ValueError("QoS depth must be a positive integer")
        for name, enum_type in (
            ("overflow", OverflowPolicy),
            ("reliability", ReliabilityPolicy),
            ("durability", DurabilityPolicy),
            ("liveliness", LivelinessPolicy),
        ):
            value = getattr(self, name)
            if not isinstance(value, enum_type):
                try:
                    object.__setattr__(self, name, enum_type(value))
                except (TypeError, ValueError):
                    raise ValueError(f"Unsupported QoS {name} policy") from None
        for name in ("max_age_ns", "max_queue_age_ns"):
            value = getattr(self, name)
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 0
            ):
                raise ValueError(f"{name} must be a non-negative integer or None")
        for name in ("deadline_ns", "lifespan_ns", "liveliness_lease_duration_ns"):
            value = getattr(self, name)
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 1
            ):
                raise ValueError(f"{name} must be a positive integer or None")
        value = self.max_consecutive_failures
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, int) or value < 1
        ):
            raise ValueError("max_consecutive_failures must be a positive integer or None")
        if not isinstance(self.enforce_sequence, bool):
            raise TypeError("enforce_sequence must be bool")
        if (
            isinstance(self.max_sequence_sources, bool)
            or not isinstance(self.max_sequence_sources, int)
            or self.max_sequence_sources < 1
        ):
            raise ValueError("max_sequence_sources must be a positive integer")


def qos_compatibility(offered: QoSProfile, requested: QoSProfile):
    """Return (compatible, reasons) using the ROS 2 offered/requested model."""
    if not isinstance(offered, QoSProfile) or not isinstance(requested, QoSProfile):
        raise TypeError("offered and requested must be QoSProfile instances")
    reasons = []
    if (
        offered.reliability == ReliabilityPolicy.BEST_EFFORT
        and requested.reliability == ReliabilityPolicy.RELIABLE
    ):
        reasons.append("best-effort publisher cannot satisfy reliable subscription")
    if (
        offered.durability == DurabilityPolicy.VOLATILE
        and requested.durability == DurabilityPolicy.TRANSIENT_LOCAL
    ):
        reasons.append("volatile publisher cannot satisfy transient-local subscription")
    if requested.deadline_ns is not None and (
        offered.deadline_ns is None or offered.deadline_ns > requested.deadline_ns
    ):
        reasons.append("publisher deadline is slower than requested deadline")
    if (
        requested.liveliness == LivelinessPolicy.MANUAL_BY_TOPIC
        and offered.liveliness != LivelinessPolicy.MANUAL_BY_TOPIC
    ):
        reasons.append("automatic liveliness cannot satisfy manual-by-topic request")
    if requested.liveliness_lease_duration_ns is not None and (
        offered.liveliness_lease_duration_ns is None
        or offered.liveliness_lease_duration_ns > requested.liveliness_lease_duration_ns
    ):
        reasons.append("publisher liveliness lease exceeds requested lease")
    return not reasons, tuple(reasons)


# Image samples are disposable sensor data, not durable commands. Bound
# both source age and time spent waiting in a queue; QoS deadline/liveliness
# remain separate producer-health signals and are not freshness substitutes.
SENSOR_LATEST = QoSProfile(
    depth=1,
    max_age_ns=250_000_000,
    max_queue_age_ns=100_000_000,
    enforce_sequence=True,
    reliability=ReliabilityPolicy.BEST_EFFORT,
)
PERCEPTION_LATEST = QoSProfile(
    depth=2,
    max_age_ns=250_000_000,
    max_queue_age_ns=100_000_000,
    enforce_sequence=True,
    reliability=ReliabilityPolicy.BEST_EFFORT,
)
STATE_BOUNDED = QoSProfile(
    depth=16, reliability=ReliabilityPolicy.RELIABLE
)
