"""Backward-compatible monotonic clock helper."""
from .core.clock import ManualClock, SystemClock

_default_clock = SystemClock()


def monotonic_time_ns():
    return _default_clock.now_ns()


__all__ = ["ManualClock", "SystemClock", "monotonic_time_ns"]
