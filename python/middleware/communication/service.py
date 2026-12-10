"""In-process request/response services with bounded caller deadlines.

Handlers are synchronous and cannot be forcibly interrupted by Python. A
handler timeout is checked before and after invocation; long-running work
belongs in an Action or worker process.
"""
import math
import threading
import time


class ServiceTimeout(TimeoutError):
    pass


class ServiceRegistry:
    def __init__(self):
        self._lock = threading.RLock()
        self._handlers = {}

    def register(self, name, request_type, response_type, handler):
        if not isinstance(name, str) or not name.startswith("/") or "//" in name:
            raise ValueError("Service names must be absolute normalized paths")
        if not isinstance(request_type, type) or not isinstance(response_type, type):
            raise TypeError("Service request and response contracts must be types")
        if not callable(handler):
            raise TypeError("Service handler must be callable")
        with self._lock:
            if name in self._handlers:
                raise ValueError(f"Service already registered: {name}")
            self._handlers[name] = (request_type, response_type, handler)

    def unregister(self, name):
        with self._lock:
            self._handlers.pop(name, None)

    def list_services(self):
        with self._lock:
            return tuple(sorted(self._handlers))

    def call(self, name, request, *, timeout_s=1.0):
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("timeout_s must be a finite positive number")
        with self._lock:
            try:
                request_type, response_type, handler = self._handlers[name]
            except KeyError:
                raise LookupError(f"Service unavailable: {name}") from None
        if not isinstance(request, request_type):
            raise TypeError(f"{name} expects {request_type.__name__}")
        deadline = time.monotonic() + timeout_s
        if time.monotonic() >= deadline:
            raise ServiceTimeout(f"Deadline expired before calling {name}")
        response = handler(request)
        if time.monotonic() > deadline:
            raise ServiceTimeout(
                f"{name} handler exceeded its deadline; synchronous work was not preempted"
            )
        if not isinstance(response, response_type):
            raise TypeError(f"{name} handler returned {type(response).__name__}")
        return response
