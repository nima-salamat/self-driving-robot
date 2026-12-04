"""Opt-in low-overhead timing helpers for vision pipeline stages."""

import time


def start_stage(metrics):
    """Start a stage timer only when performance collection is enabled."""
    if metrics is None:
        return None
    return time.perf_counter()


def record_stage(metrics, name, started_at):
    """Record an elapsed stage duration when a timer was started."""
    if metrics is None or started_at is None:
        return
    metrics.record_stage(name, (time.perf_counter() - started_at) * 1000.0)
