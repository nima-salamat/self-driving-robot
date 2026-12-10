"""Thread-safe, validated, versioned parameter storage."""
from collections import deque
from copy import deepcopy
from types import MappingProxyType
import threading


class ParameterStore:
    def __init__(self, *, listener_error_limit=32):
        if (
            isinstance(listener_error_limit, bool)
            or not isinstance(listener_error_limit, int)
            or listener_error_limit < 1
        ):
            raise ValueError("listener_error_limit must be a positive integer")
        self._lock = threading.RLock()
        self._values = {}
        self._validators = {}
        self._listeners = []
        self._version = 0
        self.listener_errors = deque(maxlen=listener_error_limit)

    @property
    def version(self):
        with self._lock:
            return self._version

    def declare(self, name, default, validator=None):
        self._validate_name(name)
        with self._lock:
            if name in self._values:
                raise KeyError(f"Parameter already declared: {name}")
            if validator is not None and not callable(validator):
                raise TypeError("validator must be callable or None")
            if validator is not None and not validator(deepcopy(default)):
                raise ValueError(f"Invalid default for parameter: {name}")
            self._values[name] = deepcopy(default)
            self._validators[name] = validator
            self._version += 1

    def set(self, name, value):
        return self.set_many({name: value})

    def set_many(self, changes):
        if not isinstance(changes, dict) or not changes:
            raise ValueError("changes must be a non-empty dictionary")
        prepared = deepcopy(changes)
        with self._lock:
            for name, value in prepared.items():
                self._validate_name(name)
                if name not in self._values:
                    raise KeyError(f"Undeclared parameter: {name}")
                validator = self._validators[name]
                if validator is not None and not validator(value):
                    raise ValueError(f"Invalid value for parameter: {name}")
            self._values.update(prepared)
            self._version += 1
            version = self._version
            snapshot = MappingProxyType(deepcopy(self._values))
            listeners = tuple(self._listeners)
        for listener in listeners:
            try:
                listener(version, MappingProxyType(deepcopy(dict(snapshot))))
            except Exception as exc:
                with self._lock:
                    self.listener_errors.append(f"{type(exc).__name__}: {exc}")
        return version

    def add_listener(self, callback):
        if not callable(callback):
            raise TypeError("listener must be callable")
        with self._lock:
            self._listeners.append(callback)

    def get(self, name):
        with self._lock:
            return deepcopy(self._values[name])

    def snapshot(self):
        with self._lock:
            return self._version, MappingProxyType(deepcopy(self._values))

    @staticmethod
    def _validate_name(name):
        if (
            not isinstance(name, str) or not name
            or name.startswith("/") or name.endswith("/")
            or any(not part or part in (".", "..") for part in name.split("/"))
        ):
            raise ValueError("Parameter names must be normalized relative paths")
