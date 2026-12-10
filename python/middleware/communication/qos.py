"""Bounded local delivery policies; these are not DDS guarantees."""
from dataclasses import dataclass
from enum import Enum


class OverflowPolicy(str, Enum):
    DROP_OLDEST = "drop_oldest"
    DROP_NEWEST = "drop_newest"


@dataclass(frozen=True)
class QoSProfile:
    depth: int = 1
    overflow: OverflowPolicy = OverflowPolicy.DROP_OLDEST
    max_age_ns: int | None = None
    max_queue_age_ns: int | None = None
    max_consecutive_failures: int | None = None
    enforce_sequence: bool = False
    max_sequence_sources: int = 64

    def __post_init__(self):
        if isinstance(self.depth, bool) or not isinstance(self.depth, int) or self.depth < 1:
            raise ValueError("QoS depth must be a positive integer")
        if not isinstance(self.overflow, OverflowPolicy):
            try:
                object.__setattr__(self, "overflow", OverflowPolicy(self.overflow))
            except (TypeError, ValueError):
                raise ValueError("Unsupported QoS overflow policy") from None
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


SENSOR_LATEST = QoSProfile(depth=1, enforce_sequence=True)
PERCEPTION_LATEST = QoSProfile(
    depth=2, max_age_ns=250_000_000, enforce_sequence=True
)
STATE_BOUNDED = QoSProfile(depth=16)
