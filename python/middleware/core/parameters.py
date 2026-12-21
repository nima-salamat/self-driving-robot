"""Thread-safe, validated, versioned parameter storage."""
from collections import deque
from copy import deepcopy
from types import MappingProxyType
import re
import threading
from dataclasses import dataclass


@dataclass(frozen=True)
class ParameterDescriptor:
    description: str = ""
    read_only: bool = False
    additional_constraints: str = ""
    requires_disarmed: bool = False

    def __post_init__(self):
        for name in ("description", "additional_constraints"):
            if not isinstance(getattr(self, name), str):
                raise TypeError(name + " must be a string")
        if not isinstance(self.read_only, bool):
            raise TypeError("read_only must be bool")
        if not isinstance(self.requires_disarmed, bool):
            raise TypeError("requires_disarmed must be bool")


@dataclass(frozen=True)
class ParameterEvent:
    version: int
    changed: object


class ParameterStore:
    def __init__(self, *, listener_error_limit=32, event_history_limit=128):
        if (
            isinstance(listener_error_limit, bool)
            or not isinstance(listener_error_limit, int)
            or listener_error_limit < 1
        ):
            raise ValueError("listener_error_limit must be a positive integer")
        if isinstance(event_history_limit, bool) or not isinstance(event_history_limit, int) or event_history_limit < 1:
            raise ValueError("event_history_limit must be a positive integer")
        self._lock = threading.RLock()
        self._values = {}
        self._validators = {}
        self._descriptors = {}
        self._listeners = []
        self._version = 0
        self.listener_errors = deque(maxlen=listener_error_limit)
        self._events = deque(maxlen=event_history_limit)
        self._safety_guard = None

    @property
    def version(self):
        with self._lock:
            return self._version

    def set_safety_guard(self, guard):
        """Install the runtime predicate for parameters marked requires_disarmed.

        The callback receives (name, proposed_value, descriptor) and must return
        exactly True only when the hardware is confirmed disarmed. A missing,
        failing, or non-True callback result rejects the entire parameter update.
        """
        if guard is not None and not callable(guard):
            raise TypeError("safety guard must be callable or None")
        with self._lock:
            self._safety_guard = guard

    def declare(self, name, default, validator=None, *, descriptor=None):
        self._validate_name(name)
        if descriptor is None:
            descriptor = ParameterDescriptor()
        if not isinstance(descriptor, ParameterDescriptor):
            raise TypeError("descriptor must be a ParameterDescriptor")
        with self._lock:
            if name in self._values:
                raise KeyError(f"Parameter already declared: {name}")
            if validator is not None and not callable(validator):
                raise TypeError("validator must be callable or None")
            if validator is not None and not validator(deepcopy(default)):
                raise ValueError(f"Invalid default for parameter: {name}")
            self._values[name] = deepcopy(default)
            self._validators[name] = validator
            self._descriptors[name] = descriptor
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
                descriptor = self._descriptors[name]
                if descriptor.read_only:
                    raise PermissionError(f"Parameter is read-only: {name}")
                if descriptor.requires_disarmed:
                    guard = self._safety_guard
                    if guard is None:
                        raise PermissionError(
                            f"Parameter requires a disarmed runtime: {name}"
                        )
                    try:
                        allowed = guard(name, deepcopy(value), descriptor)
                    except Exception as exc:
                        raise PermissionError(
                            f"Could not verify disarmed state for parameter: {name}"
                        ) from exc
                    if allowed is not True:
                        raise PermissionError(
                            f"Parameter can only change while hardware is disarmed: {name}"
                        )
                validator = self._validators[name]
                if validator is not None and not validator(deepcopy(value)):
                    raise ValueError(f"Invalid value for parameter: {name}")
            self._values.update(prepared)
            self._version += 1
            version = self._version
            snapshot = MappingProxyType(deepcopy(self._values))
            event = ParameterEvent(version, MappingProxyType(deepcopy(prepared)))
            self._events.append(event)
            listeners = tuple(self._listeners)
        for listener in listeners:
            try:
                listener(version, MappingProxyType(deepcopy(dict(snapshot))))
            except Exception as exc:
                with self._lock:
                    self.listener_errors.append(f"{type(exc).__name__}: {exc}")
        return version

    @property
    def events(self):
        with self._lock:
            return tuple(self._events)

    def get_descriptor(self, name):
        with self._lock:
            try:
                return self._descriptors[name]
            except KeyError:
                raise KeyError(f"Undeclared parameter: {name}") from None

    def describe(self):
        with self._lock:
            return MappingProxyType(dict(self._descriptors))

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
            not isinstance(name, str)
            or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(?:/[A-Za-z_][A-Za-z0-9_]*)*", name)
        ):
            raise ValueError("Parameter names must be normalized relative paths")
