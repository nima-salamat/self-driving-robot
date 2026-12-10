"""Thread-safe counters and bounded latency samples."""
from collections import deque
import threading


class Metrics:
    def __init__(self, sample_window=256):
        if sample_window < 1:
            raise ValueError("sample_window must be at least 1")
        self._lock = threading.Lock()
        self._counters = {}
        self._samples = {}
        self._sample_window = sample_window

    def increment(self, name, amount=1):
        with self._lock:
            self._counters[name] = self._counters.get(name, 0) + amount

    def observe_ns(self, name, value_ns):
        if value_ns < 0:
            return
        with self._lock:
            samples = self._samples.setdefault(name, deque(maxlen=self._sample_window))
            samples.append(int(value_ns))

    def snapshot(self):
        with self._lock:
            return {
                "counters": dict(self._counters),
                "samples_ns": {key: tuple(values) for key, values in self._samples.items()},
            }
