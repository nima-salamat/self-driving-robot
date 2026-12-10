"""Monotonic clock helpers for message age and deadline calculations."""
import time


def monotonic_time_ns():
    return time.monotonic_ns()
