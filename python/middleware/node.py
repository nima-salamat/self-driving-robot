"""Node lifecycle and ownership of publishers/subscriptions."""
from enum import Enum


class LifecycleState(str, Enum):
    UNCONFIGURED = "unconfigured"
    INACTIVE = "inactive"
    ACTIVE = "active"
    FINALIZED = "finalized"
    ERROR = "error"


class Node:
    def __init__(self, name, bus):
        if not name:
            raise ValueError("Node name cannot be empty")
        self.name = name
        self.bus = bus
        self.state = LifecycleState.UNCONFIGURED
        self._subscriptions = []
        self._publishers = []

    def create_publisher(self, topic, message_type):
        publisher = self.bus.create_publisher(topic, message_type)
        self._publishers.append(publisher)
        return publisher

    def create_subscription(self, topic, message_type, callback, qos=None):
        subscription = self.bus.subscribe(topic, message_type, callback, qos)
        self._subscriptions.append(subscription)
        return subscription

    def configure(self):
        self._require(LifecycleState.UNCONFIGURED)
        try:
            self.on_configure()
            self.state = LifecycleState.INACTIVE
        except Exception:
            self.state = LifecycleState.ERROR
            raise

    def activate(self):
        self._require(LifecycleState.INACTIVE)
        try:
            self.on_activate()
            for publisher in self._publishers:
                publisher.enabled = True
            for subscription in self._subscriptions:
                subscription.enabled = True
            self.state = LifecycleState.ACTIVE
        except Exception:
            self.state = LifecycleState.ERROR
            raise

    def deactivate(self):
        self._require(LifecycleState.ACTIVE)
        for publisher in self._publishers:
            publisher.enabled = False
        for subscription in self._subscriptions:
            subscription.enabled = False
        try:
            self.on_deactivate()
            self.state = LifecycleState.INACTIVE
        except Exception:
            self.state = LifecycleState.ERROR
            raise

    def shutdown(self):
        if self.state == LifecycleState.FINALIZED:
            return
        for publisher in self._publishers:
            publisher.enabled = False
        for subscription in self._subscriptions:
            subscription.enabled = False
        try:
            self.on_shutdown()
        finally:
            self.state = LifecycleState.FINALIZED

    def on_configure(self):
        pass

    def on_activate(self):
        pass

    def on_deactivate(self):
        pass

    def on_shutdown(self):
        pass

    def _require(self, expected):
        if self.state != expected:
            raise RuntimeError(
                f"Node {self.name} is {self.state.value}; expected {expected.value}"
            )
