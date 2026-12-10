"""Publisher lifecycle, transient history, and publication endpoint."""
from collections import deque

from .qos import DurabilityPolicy


class Publisher:
    """Publisher state changes and publish admission are serialized by its bus."""

    def __init__(self, bus, topic, message_type, qos, schema_name=None, schema_version=None):
        self._bus = bus
        self.topic = topic
        self.message_type = message_type
        self.qos = qos
        self.schema_name = schema_name
        self.schema_version = schema_version
        self._enabled = False
        self._closed = False
        self._history = (
            deque()
            if qos.durability == DurabilityPolicy.TRANSIENT_LOCAL else None
        )
        self._last_assert_ns = None
        self._liveliness_alive = False
        self.liveliness_lost_count = 0
        self._next_deadline_ns = None
        self.deadline_misses = 0

    def _append_history(self, timestamp_ns, message, expires_at_ns):
        if self._history is None:
            return
        if len(self._history) >= self.qos.depth:
            _, _, _, old_handle = self._history.popleft()
            if old_handle is not None:
                old_handle.release()
        acquire = getattr(message, "_acquire_queue_lease", None)
        history_handle = acquire() if callable(acquire) else None
        self._history.append((timestamp_ns, message, expires_at_ns, history_handle))

    def _clear_history(self):
        if self._history is not None:
            while self._history:
                _, _, _, handle = self._history.popleft()
                if handle is not None:
                    handle.release()

    @property
    def enabled(self):
        with self._bus._lock:
            return self._enabled

    def _set_enabled(self, value):
        if not isinstance(value, bool):
            raise TypeError("publisher enabled state must be bool")
        with self._bus._lock:
            if self._closed and value:
                raise RuntimeError("A closed publisher cannot be reactivated")
            self._enabled = value
            if value:
                now_ns = self._bus.clock.now_ns()
                self._last_assert_ns = now_ns
                self._liveliness_alive = True
                self._next_deadline_ns = (
                    now_ns + self.qos.deadline_ns
                    if self.qos.deadline_ns is not None else None
                )
            else:
                self._liveliness_alive = False
                self._next_deadline_ns = None

    @property
    def liveliness_alive(self):
        with self._bus._lock:
            return self._liveliness_alive

    def assert_liveliness(self):
        with self._bus._lock:
            if self._closed or not self._enabled:
                raise RuntimeError("Cannot assert liveliness for an inactive publisher")
            restored = not self._liveliness_alive
            self._last_assert_ns = self._bus.clock.now_ns()
            self._liveliness_alive = True
            return restored

    @property
    def closed(self):
        with self._bus._lock:
            return self._closed

    def publish(self, message):
        return self._bus.publish(self.topic, message, publisher=self)

    def close(self):
        self._bus._unregister_publisher(self)
