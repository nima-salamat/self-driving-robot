"""Typed in-process pub/sub with bounded queues and explicit ownership."""
from collections import deque
from dataclasses import dataclass, field
import re
import threading
import time

from ..core.clock import SystemClock
from .qos import OverflowPolicy, QoSProfile

_TOPIC_RE = re.compile(r"^/(?:[A-Za-z_][A-Za-z0-9_]*)(?:/[A-Za-z_][A-Za-z0-9_]*)*$")


@dataclass
class Subscription:
    topic: str
    callback: object
    message_type: type
    qos: QoSProfile
    clock: object = field(default_factory=SystemClock, repr=False)
    enabled: bool = False
    _queue: object = field(default_factory=deque, init=False, repr=False)
    _lock: object = field(default_factory=threading.Lock, init=False, repr=False)
    dropped: int = 0
    delivered: int = 0
    callback_errors: int = 0
    consecutive_failures: int = 0
    last_error: str | None = None
    last_callback_duration_ns: int = 0
    closed: bool = False

    def enqueue(self, message, *, now_ns=None):
        if not isinstance(message, self.message_type):
            raise TypeError(f"{self.topic} expects {self.message_type.__name__}")
        with self._lock:
            if not self.enabled or self.closed:
                return False
            if len(self._queue) >= self.qos.depth:
                self.dropped += 1
                if self.qos.overflow == OverflowPolicy.DROP_NEWEST:
                    return False
                self._queue.popleft()
            stamp = self.clock.now_ns() if now_ns is None else now_ns
            self._queue.append((stamp, message))
            return True

    def take(self, *, now_ns=None):
        current = self.clock.now_ns() if now_ns is None else now_ns
        with self._lock:
            if not self.enabled or self.closed:
                return None
            while self._queue:
                enqueued_ns, message = self._queue.popleft()
                if self.qos.max_queue_age_ns is not None and current - enqueued_ns > self.qos.max_queue_age_ns:
                    self.dropped += 1
                    continue
                header = getattr(message, "header", None)
                source_ns = getattr(header, "timestamp_ns", None)
                if self.qos.max_age_ns is not None:
                    if (
                        isinstance(source_ns, bool)
                        or not isinstance(source_ns, int)
                    ):
                        self.dropped += 1
                        continue
                    age_ns = current - source_ns
                    if age_ns < 0 or age_ns > self.qos.max_age_ns:
                        self.dropped += 1
                        continue
                return message
        return None

    def dispatch_one(self):
        message = self.take()
        if message is None:
            return False
        started = time.monotonic_ns()
        try:
            self.callback(message)
        except Exception as exc:
            self.callback_errors += 1
            self.consecutive_failures += 1
            self.last_error = f"{type(exc).__name__}: {exc}"
            if self.qos.max_consecutive_failures is not None and self.consecutive_failures >= self.qos.max_consecutive_failures:
                self.enabled = False
            raise
        else:
            self.delivered += 1
            self.consecutive_failures = 0
            self.last_error = None
        finally:
            self.last_callback_duration_ns = time.monotonic_ns() - started
        return True

    def clear(self):
        with self._lock:
            count = len(self._queue)
            self._queue.clear()
            self.dropped += count
            return count

    def close(self):
        with self._lock:
            self.enabled = False
            self.closed = True
            self.dropped += len(self._queue)
            self._queue.clear()


class Publisher:
    def __init__(self, bus, topic, message_type):
        self._bus = bus
        self.topic = topic
        self.message_type = message_type
        self.enabled = False
        self.closed = False

    def publish(self, message):
        if not self.enabled:
            raise RuntimeError(f"Publisher for {self.topic} is not active")
        if not isinstance(message, self.message_type):
            raise TypeError(f"{self.topic} expects {self.message_type.__name__}, got {type(message).__name__}")
        if self.closed:
            raise RuntimeError(f"Publisher for {self.topic} is closed")
        return self._bus.publish(self.topic, message)

    def close(self):
        if not self.closed:
            self.enabled = False
            self.closed = True
            self._bus._unregister_publisher(self)


class TopicBus:
    """Callbacks are dispatched by an Executor, never from publish()."""

    def __init__(self, clock=None):
        self._lock = threading.RLock()
        self.clock = clock or SystemClock()
        self._subscriptions = {}
        self._publishers = {}
        self._topic_types = {}

    @staticmethod
    def _validate_topic(topic):
        if not isinstance(topic, str) or not _TOPIC_RE.fullmatch(topic):
            raise ValueError("Topic must be an absolute normalized path (e.g. /sensors/camera)")

    def _register_type(self, topic, message_type):
        self._validate_topic(topic)
        if not isinstance(message_type, type):
            raise TypeError("message_type must be a type")
        with self._lock:
            existing = self._topic_types.get(topic)
            if existing is not None and existing is not message_type:
                raise TypeError(f"Topic {topic} already uses {existing.__name__}")
            self._topic_types[topic] = message_type

    def create_publisher(self, topic, message_type):
        self._register_type(topic, message_type)
        publisher = Publisher(self, topic, message_type)
        with self._lock:
            self._publishers.setdefault(topic, []).append(publisher)
        return publisher

    def subscribe(self, topic, message_type, callback, qos=None):
        self._register_type(topic, message_type)
        if not callable(callback):
            raise TypeError("Subscription callback must be callable")
        if qos is None:
            qos = QoSProfile()
        if not isinstance(qos, QoSProfile):
            raise TypeError("qos must be a QoSProfile")
        sub = Subscription(topic, callback, message_type, qos, clock=self.clock)
        with self._lock:
            self._subscriptions.setdefault(topic, []).append(sub)
        return sub

    def publish(self, topic, message):
        with self._lock:
            expected = self._topic_types.get(topic)
            if expected is None:
                raise LookupError(f"Topic has no registered type: {topic}")
            if not isinstance(message, expected):
                raise TypeError(f"{topic} expects {expected.__name__}")
            subscriptions = tuple(self._subscriptions.get(topic, ()))
        return sum(bool(sub.enqueue(message)) for sub in subscriptions)

    def unsubscribe(self, subscription):
        with self._lock:
            group = self._subscriptions.get(subscription.topic, [])
            if subscription in group:
                group.remove(subscription)
            if not group:
                self._subscriptions.pop(subscription.topic, None)
        subscription.close()
        with self._lock:
            self._cleanup_topic(subscription.topic)

    def _unregister_publisher(self, publisher):
        with self._lock:
            group = self._publishers.get(publisher.topic, [])
            if publisher in group:
                group.remove(publisher)
            if not group:
                self._publishers.pop(publisher.topic, None)
            self._cleanup_topic(publisher.topic)

    def _cleanup_topic(self, topic):
        if not self._subscriptions.get(topic) and not self._publishers.get(topic):
            self._topic_types.pop(topic, None)

    def subscriptions(self):
        with self._lock:
            return tuple(sub for group in self._subscriptions.values() for sub in group)

    def describe(self):
        with self._lock:
            return {
                topic: {
                    "message_type": message_type.__name__,
                    "publishers": len(self._publishers.get(topic, ())),
                    "active_publishers": sum(pub.enabled and not pub.closed for pub in self._publishers.get(topic, ())),
                    "subscriptions": len(self._subscriptions.get(topic, ())),
                    "active_subscriptions": sum(
                        sub.enabled and not sub.closed for sub in self._subscriptions.get(topic, ())
                    ),
                    "queued_messages": sum(
                        len(sub._queue) for sub in self._subscriptions.get(topic, ())
                    ),
                    "dropped": sum(
                        sub.dropped for sub in self._subscriptions.get(topic, ())
                    ),
                    "callback_errors": sum(
                        sub.callback_errors for sub in self._subscriptions.get(topic, ())
                    ),
                }
                for topic, message_type in self._topic_types.items()
            }
