"""In-process request/response services with bounded caller deadlines.

Handlers are synchronous and cannot be forcibly interrupted by Python. A
handler timeout is checked before and after invocation; long-running work
belongs in an Action or worker process.
"""
import math
import threading
import time
from ..core.clock import SystemClock
from ..core.names import validate_endpoint_name


class ServiceTimeout(TimeoutError):
    pass


class ServiceRegistry:
    def __init__(self, clock=None, *, metrics=None):
        self.clock = clock if clock is not None else SystemClock()
        self.metrics = metrics
        if not callable(getattr(self.clock, "now_ns", None)):
            raise TypeError("clock must provide now_ns()")
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._lifecycle_lock = threading.RLock()
        self._handlers = {}
        self._active_calls = {}
        self._callback_gates = {}

    def register(
        self, name, request_type, response_type, handler, *,
        enabled=True, callback_gate=None,
    ):
        validate_endpoint_name(name, kind="service")
        if not isinstance(request_type, type) or not isinstance(response_type, type):
            raise TypeError("Service request and response contracts must be types")
        if not callable(handler):
            raise TypeError("Service handler must be callable")
        if not isinstance(enabled, bool):
            raise TypeError("enabled must be bool")
        if callback_gate is not None and not all(
            callable(getattr(callback_gate, method, None))
            for method in ("enter", "leave", "ensure_not_in_callback")
        ):
            raise TypeError("callback_gate must provide enter(), leave() and ensure_not_in_callback()")
        with self._lifecycle_lock:
            with self._condition:
                if name in self._handlers:
                    raise ValueError(f"Service already registered: {name}")
                self._handlers[name] = (request_type, response_type, handler, enabled)
                self._active_calls[name] = 0
                if callback_gate is not None:
                    self._callback_gates[name] = callback_gate

    def _set_enabled(self, name, enabled):
        if not isinstance(enabled, bool):
            raise TypeError("enabled must be bool")
        with self._lifecycle_lock:
            with self._condition:
                try:
                    request_type, response_type, handler, _ = self._handlers[name]
                except KeyError:
                    raise LookupError(f"Service unavailable: {name}") from None
                callback_gate = self._callback_gates.get(name)
                if callback_gate is not None:
                    callback_gate.ensure_not_in_callback()
                self._handlers[name] = (request_type, response_type, handler, enabled)
                # Node-owned handlers are drained by the Node's common
                # quiescence gate after every endpoint has stopped admission.
                # Standalone ServiceRegistry users retain synchronous draining.
                if not enabled and callback_gate is None:
                    while self._active_calls.get(name, 0) > 0:
                        self._condition.wait()

    def unregister(self, name):
        with self._lifecycle_lock:
            with self._condition:
                if name not in self._handlers:
                    return
                callback_gate = self._callback_gates.get(name)
                if callback_gate is not None:
                    callback_gate.ensure_not_in_callback()
                request_type, response_type, handler, _ = self._handlers[name]
                self._handlers[name] = (request_type, response_type, handler, False)
                while self._active_calls.get(name, 0) > 0:
                    self._condition.wait()
                self._handlers.pop(name, None)
                self._active_calls.pop(name, None)
                self._callback_gates.pop(name, None)

    def list_services(self):
        with self._lock:
            return tuple(sorted(self._handlers))

    def describe(self):
        with self._condition:
            return {
                name: {
                    "enabled": enabled,
                    "active_calls": self._active_calls.get(name, 0),
                }
                for name, (_, _, _, enabled) in sorted(self._handlers.items())
            }

    def call(self, name, request, *, timeout_s=1.0):
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("timeout_s must be a finite positive number")
        timeout_ns = max(1, int(timeout_s * 1_000_000_000))
        callback_gate = None
        with self._condition:
            try:
                request_type, response_type, handler, enabled = self._handlers[name]
            except KeyError:
                raise LookupError(f"Service unavailable: {name}") from None
            if not enabled:
                raise LookupError(f"Service inactive: {name}")
            if not isinstance(request, request_type):
                raise TypeError(f"{name} expects {request_type.__name__}")
            deadline_ns = self.clock.now_ns() + timeout_ns
            if self.clock.now_ns() >= deadline_ns:
                raise ServiceTimeout(f"Deadline expired before calling {name}")
            callback_gate = self._callback_gates.get(name)
            if callback_gate is not None and not callback_gate.enter():
                raise LookupError(f"Service inactive: {name}")
            # The gate admission and active-call count are claimed while the
            # registry lock is held, so deactivation cannot miss this handler.
            self._active_calls[name] = self._active_calls.get(name, 0) + 1

        started_ns = time.monotonic_ns()
        if self.metrics is not None:
            self.metrics.try_increment("service.calls")
        try:
            try:
                response = handler(request)
            except Exception:
                if self.metrics is not None:
                    self.metrics.try_increment("service.errors")
                raise
            finally:
                if self.metrics is not None:
                    self.metrics.try_observe_ns(
                        "service.handler_duration_ns", time.monotonic_ns() - started_ns
                    )
            if self.clock.now_ns() > deadline_ns:
                if self.metrics is not None:
                    self.metrics.try_increment("service.deadline_exceeded")
                    self.metrics.try_increment("service.errors")
                raise ServiceTimeout(
                    f"{name} handler exceeded its deadline; synchronous work was not preempted"
                )
            if not isinstance(response, response_type):
                if self.metrics is not None:
                    self.metrics.try_increment("service.errors")
                raise TypeError(f"{name} handler returned {type(response).__name__}")
            return response
        finally:
            with self._condition:
                self._active_calls[name] = max(
                    0, self._active_calls.get(name, 1) - 1
                )
                self._condition.notify_all()
            if callback_gate is not None:
                callback_gate.leave()
