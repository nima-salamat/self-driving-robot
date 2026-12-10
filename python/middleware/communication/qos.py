"""Bounded local delivery policies with ROS 2-inspired compatibility rules.

These policies are enforced by this process-local transport; they are not DDS
or network-delivery guarantees.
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

    def __post_init__(self):
        if isinstance(self.depth, bool) or not isinstance(self.depth, int) or self.depth < 1:
            raise ValueError("QoS depth must be a positive integer")
        for name, enum_type in (
            ("overflow", OverflowPolicy),
            ("reliability", ReliabilityPolicy),
            ("durability", DurabilityPolicy),
        ):
            value = getattr(self, name)
            if not isinstance(value, enum_type):
                try:
                    object.__setattr__(self, name, enum_type(value))
                except (TypeError, ValueError):
                    raise ValueError(f"Unsupported QoS {name}: {value!r}") from None
        for name in ("max_age_ns", "max_queue_age_ns"):
            value = getattr(self, name)
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 0
            ):
                raise ValueError(f"{name} must be a non-negative integer or None")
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
    """Return (compatible, reason) using the ROS 2 request-vs-offer model."""
    if not isinstance(offered, QoSProfile) or not isinstance(requested, QoSProfile):
        raise TypeError("offered and requested must be QoSProfile instances")
    if (
        offered.reliability == ReliabilityPolicy.BEST_EFFORT
        and requested.reliability == ReliabilityPolicy.RELIABLE
    ):
        return False, "best-effort publisher cannot satisfy reliable subscription"
    if (
        offered.durability == DurabilityPolicy.VOLATILE
        and requested.durability == DurabilityPolicy.TRANSIENT_LOCAL
    ):
        return False, "volatile publisher cannot satisfy transient-local subscription"
    return True, None


SENSOR_LATEST = QoSProfile(
    depth=1,
    reliability=ReliabilityPolicy.BEST_EFFORT,
    enforce_sequence=True,
)
PERCEPTION_LATEST = QoSProfile(
    depth=2,
    max_age_ns=250_000_000,
    reliability=ReliabilityPolicy.BEST_EFFORT,
    enforce_sequence=True,
)
STATE_BOUNDED = QoSProfile(depth=16)
