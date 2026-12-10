"""Bounded local queue policies; these are not DDS guarantees."""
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

    def __post_init__(self):
        if self.depth < 1:
            raise ValueError("QoS depth must be at least 1")
        if self.max_age_ns is not None and self.max_age_ns < 0:
            raise ValueError("max_age_ns cannot be negative")


SENSOR_LATEST = QoSProfile(depth=1)
PERCEPTION_LATEST = QoSProfile(depth=2)
STATE_BOUNDED = QoSProfile(depth=16)
