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
        self._handlers = {}

    def register(self, name, request_type, response_type, handler, *, enabled=True):
        validate_endpoint_name(name, kind="service")
        if not isinstance(request_type, type) or not isinstance(response_type, type):
            raise TypeError("Service request and response contracts must be types")
        if not callable(handler):
            raise TypeError("Service handler must be callable")
        if not isinstance(enabled, bool):
            raise TypeError("enabled must be bool")
        with self._lock:
            if name in self._handlers:
                raise ValueError(f"Service already registered: {name}")
            self._handlers[name] = (request_type, response_type, handler, enabled)

    def _set_enabled(self, name, enabled):
        if not isinstance(enabled, bool):
            raise TypeError("enabled must be bool")
        with self._lock:
            try:
                request_type, response_type, handler, _ = self._handlers[name]
            except KeyError:
                raise LookupError(f"Service unavailable: {name}") from None
            self._handlers[name] = (request_type, response_type, handler, enabled)

    def unregister(self, name):
        with self._lock:
            self._handlers.pop(name, None)

    def list_services(self):
        with self._lock:
            return tuple(sorted(self._handlers))

    def describe(self):
        with self._lock:
            return {
                name: {"enabled": enabled}
                for name, (_, _, _, enabled) in sorted(self._handlers.items())
            }

    def call(self, name, request, *, timeout_s=1.0):
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("timeout_s must be a finite positive number")
        with self._lock:
            try:
                request_type, response_type, handler, enabled = self._handlers[name]
            except KeyError:
                raise LookupError(f"Service unavailable: {name}") from None
            if not enabled:
                raise LookupError(f"Service inactive: {name}")
        if not isinstance(request, request_type):
            raise TypeError(f"{name} expects {request_type.__name__}")
        timeout_ns = max(1, int(timeout_s * 1_000_000_000))
        deadline_ns = self.clock.now_ns() + timeout_ns
        if self.clock.now_ns() >= deadline_ns:
            raise ServiceTimeout(f"Deadline expired before calling {name}")
        started_ns = time.monotonic_ns()
        if self.metrics is not None:
            self.metrics.try_increment("service.calls")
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
