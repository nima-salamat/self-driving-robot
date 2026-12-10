"""Expiring motion command contract; not connected to motor actuation."""
from dataclasses import dataclass
import math

from .common import MessageHeader


@dataclass(frozen=True)
class MotionCommand:
    header: MessageHeader
    steering: float
    target_speed: float
    brake: float
    reason: str
    valid_until_ns: int

    def __post_init__(self):
        if not isinstance(self.header, MessageHeader):
            raise TypeError("header must be a MessageHeader")
        for name in ("steering", "target_speed", "brake"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"{name} must be a finite number")
        if not isinstance(self.reason, str):
            raise TypeError("reason must be a string")
        if isinstance(self.valid_until_ns, bool) or not isinstance(self.valid_until_ns, int):
            raise ValueError("valid_until_ns must be an integer")
        if self.valid_until_ns < self.header.timestamp_ns:
            raise ValueError("valid_until_ns cannot precede message timestamp")

    def is_fresh(self, now_ns: int) -> bool:
        return self.header.valid and now_ns <= self.valid_until_ns
