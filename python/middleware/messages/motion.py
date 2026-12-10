"""Expiring motion command contract; not yet connected to motor actuation."""
from dataclasses import dataclass

from .common import MessageHeader


@dataclass(frozen=True)
class MotionCommand:
    header: MessageHeader
    steering: float
    target_speed: float
    brake: float
    reason: str
    valid_until_ns: int

    def is_fresh(self, now_ns: int) -> bool:
        return now_ns <= self.valid_until_ns
