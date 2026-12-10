"""Thread-safe in-process topic bus with bounded subscriber queues."""
from collections import deque
from dataclasses import dataclass
import threading

from .clock import monotonic_time_ns
from .qos import OverflowPolicy, QoSProfile


@dataclass
class Subscription:
    topic: str
    callback: object
    message_type: type
    qos: QoSProfile
    enabled: bool = False

    def __post_init__(self):
        self._queue = deque()
        self._lock = threading.Lock()
        self.dropped = 0
        self.delivered = 0

    def enqueue(self, message):
        if not isinstance(message, self.message_type):
            raise TypeError(f"{self.topic} expects {self.message_type.__name__}")
        if not self.enabled:
            return False
        with self._lock:
            if len(self._queue) >= self.qos.depth:
                self.dropped += 1
                if self.qos.overflow == OverflowPolicy.DROP_NEWEST:
                    return False
                self._queue.popleft()
            self._queue.append((monotonic_time_ns(), message))
            return True

    def take(self):
        if not self.enabled:
            return None
        with self._lock:
            while self._queue:
                enqueued_at, message = self._queue.popleft()
                max_age = self.qos.max_age_ns
                if max_age is not None and monotonic_time_ns() - enqueued_at > max_age:
                    self.dropped += 1
                    continue
                return message
        return None

    def dispatch_one(self):
        message = self.take()
        if message is None:
            return False
        self.callback(message)
        self.delivered += 1
        return True


class Publisher:
    def __init__(self, bus, topic, message_type):
        self._bus = bus
        self.topic = topic
        self.message_type = message_type
        self.enabled = False

    def publish(self, message):
        if not self.enabled:
            raise RuntimeError(f"Publisher for {self.topic} is not active")
        if not isinstance(message, self.message_type):
            raise TypeError(
                f"{self.topic} expects {self.message_type.__name__}, "
                f"got {type(message).__name__}"
            )
        return self._bus.publish(self.topic, message)


class TopicBus:
    """Callbacks run only when an Executor dispatches their subscriptions."""

    def __init__(self):
        self._lock = threading.RLock()
        self._subscriptions = {}
        self._topic_types = {}

    def create_publisher(self, topic, message_type):
        self._register_type(topic, message_type)
        return Publisher(self, topic, message_type)

    def subscribe(self, topic, message_type, callback, qos=None):
        if not callable(callback):
            raise TypeError("Subscription callback must be callable")
        self._register_type(topic, message_type)
        subscription = Subscription(topic, callback, message_type, qos or QoSProfile())
        with self._lock:
            self._subscriptions.setdefault(topic, []).append(subscription)
        return subscription

    def publish(self, topic, message):
        with self._lock:
            subscriptions = tuple(self._subscriptions.get(topic, ()))
        accepted = 0
        for subscription in subscriptions:
            accepted += bool(subscription.enqueue(message))
        return accepted

    def subscriptions(self):
        with self._lock:
            return tuple(sub for group in self._subscriptions.values() for sub in group)

    def _register_type(self, topic, message_type):
        if not topic or not topic.startswith("/") or "//" in topic:
            raise ValueError("Topic names must be absolute normalized paths")
        if not isinstance(message_type, type):
            raise TypeError("message_type must be a type")
        with self._lock:
            existing = self._topic_types.get(topic)
            if existing is not None and existing is not message_type:
                raise TypeError(f"Topic {topic} already uses {existing.__name__}")
            self._topic_types[topic] = message_type
