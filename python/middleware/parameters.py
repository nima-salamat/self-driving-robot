"""Thread-safe, validated, versioned parameter storage."""
from copy import deepcopy
from types import MappingProxyType
import threading


class ParameterStore:
    def __init__(self):
        self._lock = threading.RLock()
        self._values = {}
        self._validators = {}
        self._version = 0

    @property
    def version(self):
        with self._lock:
            return self._version

    def declare(self, name, default, validator=None):
        if not name or name.startswith("/") or "//" in name:
            raise ValueError("Parameter names must be non-empty relative paths")
        with self._lock:
            if name in self._values:
                raise KeyError(f"Parameter already declared: {name}")
            if validator is not None and not validator(default):
                raise ValueError(f"Invalid default for parameter: {name}")
            self._values[name] = deepcopy(default)
            self._validators[name] = validator
            self._version += 1

    def set(self, name, value):
        with self._lock:
            if name not in self._values:
                raise KeyError(f"Undeclared parameter: {name}")
            validator = self._validators[name]
            if validator is not None and not validator(value):
                raise ValueError(f"Invalid value for parameter: {name}")
            self._values[name] = deepcopy(value)
            self._version += 1
            return self._version

    def get(self, name):
        with self._lock:
            return deepcopy(self._values[name])

    def snapshot(self):
        with self._lock:
            return self._version, MappingProxyType(deepcopy(self._values))
