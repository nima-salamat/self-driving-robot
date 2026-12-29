"""Injectable clocks for deterministic tests, simulation, and replay."""
from typing import Protocol
import threading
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
        if isinstance(initial_ns, bool) or not isinstance(initial_ns, int) or initial_ns < 0:
            raise ValueError("initial_ns must be a non-negative integer")
        self._now_ns = initial_ns
        self._lock = threading.Lock()

    def now_ns(self) -> int:
        with self._lock:
            return self._now_ns

    def advance_ns(self, delta_ns: int) -> int:
        if isinstance(delta_ns, bool) or not isinstance(delta_ns, int) or delta_ns < 0:
            raise ValueError("delta_ns must be a non-negative integer")
        with self._lock:
            self._now_ns += delta_ns
            return self._now_ns

    def set_ns(self, value_ns: int) -> int:
        if isinstance(value_ns, bool) or not isinstance(value_ns, int) or value_ns < 0:
            raise ValueError("value_ns must be a non-negative integer")
        with self._lock:
            if value_ns < self._now_ns:
                raise ValueError("A monotonic clock cannot move backwards")
            self._now_ns = value_ns
            return self._now_ns
