"""Atomic versioned state store for small world-model snapshots.

Large image/tensor payloads should remain in the sensor transport, not here.
"""
from copy import deepcopy
import threading


class StateConflict(RuntimeError):
    pass


class StateStore:
    def __init__(self):
        self._lock = threading.RLock()
        self._values = {}
        self._version = 0

    @property
    def version(self):
        with self._lock:
            return self._version

    def get(self, key, default=None):
        with self._lock:
            return deepcopy(self._values.get(key, default))

    def update(self, changes, *, expected_version=None):
        if not isinstance(changes, dict) or not changes:
            raise ValueError("changes must be a non-empty dictionary")
        prepared = deepcopy(changes)
        with self._lock:
            if expected_version is not None and (
                isinstance(expected_version, bool)
                or not isinstance(expected_version, int)
                or expected_version < 0
            ):
                raise ValueError("expected_version must be a non-negative integer or None")
            if expected_version is not None and expected_version != self._version:
                raise StateConflict(
                    f"State version changed: expected {expected_version}, current {self._version}"
                )
            self._values.update(prepared)
            self._version += 1
            return self._version

    def snapshot(self):
        with self._lock:
            return self._version, deepcopy(self._values)
