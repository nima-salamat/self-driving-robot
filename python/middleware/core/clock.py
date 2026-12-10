"""Injectable clocks for deterministic tests, simulation, and replay."""
from typing import Protocol
import time


class Clock(Protocol):
    def now_ns(self) -> int:
        ...


class SystemClock:
    def now_ns(self) -> int:
        return time.monotonic_ns()


class ManualClock:
    """A manually advanced monotonic clock; useful for deterministic replay."""

    def __init__(self, initial_ns: int = 0):
        if initial_ns < 0:
            raise ValueError("initial_ns cannot be negative")
        self._now_ns = int(initial_ns)

    def now_ns(self) -> int:
        return self._now_ns

    def advance_ns(self, delta_ns: int) -> int:
        if delta_ns < 0:
            raise ValueError("A monotonic clock cannot move backwards")
        self._now_ns += int(delta_ns)
        return self._now_ns

    def set_ns(self, value_ns: int) -> int:
        if value_ns < self._now_ns:
            raise ValueError("A monotonic clock cannot move backwards")
        self._now_ns = int(value_ns)
        return self._now_ns
