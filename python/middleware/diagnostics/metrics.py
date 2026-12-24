"""Thread-safe counters, gauges and bounded latency samples.

The public increment/observe methods retain their strict validation contract.
Middleware instrumentation uses the non-throwing try_* variants so diagnostics
never change the behavior of the robot data plane.
"""
from collections import deque
import math
import threading


class Metrics:
    def __init__(self, sample_window=256, *, max_series=256):
        if isinstance(sample_window, bool) or not isinstance(sample_window, int) or sample_window < 1:
            raise ValueError("sample_window must be a positive integer")
        if isinstance(max_series, bool) or not isinstance(max_series, int) or max_series < 1:
            raise ValueError("max_series must be a positive integer")
        self._lock = threading.Lock()
        self._counters = {}
        self._gauges = {}
        self._samples = {}
        self._sample_window = sample_window
        self._max_series = max_series
        self._dropped_measurements = 0

    @staticmethod
    def _is_finite_number(value):
        try:
            return math.isfinite(value)
        except (OverflowError, TypeError, ValueError):
            return False

    def _ensure_series(self, name):
        if name not in self._counters and name not in self._samples and name not in self._gauges:
            series = set(self._counters) | set(self._samples) | set(self._gauges)
            if len(series) >= self._max_series:
                raise RuntimeError("Maximum number of diagnostic metric series reached")

    def increment(self, name, amount=1):
        if not isinstance(name, str) or not name:
            raise ValueError("metric name must be a non-empty string")
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
            raise ValueError("counter increment must be a non-negative integer")
        with self._lock:
            self._ensure_series(name)
            self._counters[name] = self._counters.get(name, 0) + amount

    def observe_ns(self, name, value_ns):
        if not isinstance(name, str) or not name:
            raise ValueError("metric name must be a non-empty string")
        if (
            isinstance(value_ns, bool)
            or not isinstance(value_ns, (int, float))
            or not self._is_finite_number(value_ns)
            or value_ns < 0
        ):
            raise ValueError("latency sample must be a finite non-negative number")
        with self._lock:
            self._ensure_series(name)
            self._samples.setdefault(name, deque(maxlen=self._sample_window)).append(int(value_ns))

    def set_gauge(self, name, value):
        if not isinstance(name, str) or not name:
            raise ValueError("metric name must be a non-empty string")
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not self._is_finite_number(value)
        ):
            raise ValueError("gauge value must be a finite number")
        with self._lock:
            self._ensure_series(name)
            self._gauges[name] = value

    def set_gauge_max(self, name, value):
        if not isinstance(name, str) or not name:
            raise ValueError("metric name must be a non-empty string")
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not self._is_finite_number(value)
        ):
            raise ValueError("gauge value must be a finite number")
        with self._lock:
            self._ensure_series(name)
            self._gauges[name] = max(value, self._gauges.get(name, value))

    def _try(self, method, *args, **kwargs):
        try:
            method(*args, **kwargs)
            return True
        except (TypeError, ValueError, RuntimeError, OverflowError):
            with self._lock:
                self._dropped_measurements += 1
            return False

    def try_increment(self, name, amount=1):
        return self._try(self.increment, name, amount)

    def try_observe_ns(self, name, value_ns):
        return self._try(self.observe_ns, name, value_ns)

    def try_set_gauge(self, name, value):
        return self._try(self.set_gauge, name, value)

    def try_set_gauge_max(self, name, value):
        return self._try(self.set_gauge_max, name, value)

    @staticmethod
    def _percentile(samples, percentile):
        if not samples:
            return 0
        ordered = sorted(samples)
        index = max(0, math.ceil((percentile / 100.0) * len(ordered)) - 1)
        return ordered[index]

    def snapshot(self):
        with self._lock:
            samples = {key: tuple(values) for key, values in self._samples.items()}
            summaries = {}
            for key, values in samples.items():
                if not values:
                    continue
                summaries[key] = {
                    "count": len(values),
                    "min_ns": min(values),
                    "max_ns": max(values),
                    "mean_ns": sum(values) / len(values),
                    "p50_ns": self._percentile(values, 50),
                    "p95_ns": self._percentile(values, 95),
                    "p99_ns": self._percentile(values, 99),
                }
            return {
                "counters": dict(self._counters),
                "gauges": dict(self._gauges),
                "samples_ns": samples,
                "summaries_ns": summaries,
                "sample_window": self._sample_window,
                "series_count": len(set(self._counters) | set(self._gauges) | set(self._samples)),
                "max_series": self._max_series,
                "dropped_measurements": self._dropped_measurements,
            }
