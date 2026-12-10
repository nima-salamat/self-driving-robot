"""Thread-safe counters and bounded latency samples."""
from collections import deque
import math
import threading


class Metrics:
    def __init__(self, sample_window=256):
        if isinstance(sample_window, bool) or not isinstance(sample_window, int) or sample_window < 1:
            raise ValueError("sample_window must be a positive integer")
        self._lock = threading.Lock()
        self._counters = {}
        self._samples = {}
        self._sample_window = sample_window

    def increment(self, name, amount=1):
        if not isinstance(name, str) or not name:
            raise ValueError("metric name must be a non-empty string")
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
            raise ValueError("counter increment must be a non-negative integer")
        with self._lock:
            self._counters[name] = self._counters.get(name, 0) + amount

    def observe_ns(self, name, value_ns):
        if not isinstance(name, str) or not name:
            raise ValueError("metric name must be a non-empty string")
        if (
            isinstance(value_ns, bool)
            or not isinstance(value_ns, (int, float))
            or not math.isfinite(value_ns)
            or value_ns < 0
        ):
            raise ValueError("latency sample must be a finite non-negative number")
        with self._lock:
            samples = self._samples.setdefault(name, deque(maxlen=self._sample_window))
            samples.append(int(value_ns))

    def snapshot(self):
        with self._lock:
            return {
                "counters": dict(self._counters),
                "samples_ns": {key: tuple(values) for key, values in self._samples.items()},
            }
