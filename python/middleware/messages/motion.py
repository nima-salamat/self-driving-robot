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
    is_stop: bool = False

    def __post_init__(self):
        if not isinstance(self.header, MessageHeader):
            raise TypeError("header must be a MessageHeader")
        for name in ("steering", "target_speed", "brake"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"{name} must be a finite number")
        if not isinstance(self.reason, str):
            raise TypeError("reason must be a string")
        if not isinstance(self.is_stop, bool):
            raise TypeError("is_stop must be bool")
        if isinstance(self.valid_until_ns, bool) or not isinstance(self.valid_until_ns, int):
            raise ValueError("valid_until_ns must be an integer")
        if self.valid_until_ns < 0:
            raise ValueError("valid_until_ns must be non-negative")
        if self.valid_until_ns < self.header.timestamp_ns:
            raise ValueError("valid_until_ns cannot precede message timestamp")

    def is_fresh(self, now_ns: int) -> bool:
        if isinstance(now_ns, bool) or not isinstance(now_ns, int) or now_ns < 0:
            raise ValueError("now_ns must be a non-negative integer")
        return (
            self.header.valid
            and self.header.timestamp_ns <= now_ns < self.valid_until_ns
        )
