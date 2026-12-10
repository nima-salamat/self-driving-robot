"""Node lifecycle with deterministic rollback and resource ownership."""
from enum import Enum
import re


class LifecycleState(str, Enum):
    UNCONFIGURED = "unconfigured"
    INACTIVE = "inactive"
    ACTIVE = "active"
    FINALIZED = "finalized"
    ERROR = "error"


class Node:
    def __init__(self, name, bus):
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            raise ValueError("Node name must be a simple identifier (letters, digits and underscores)")
        self.name = name
        self.bus = bus
        self.state = LifecycleState.UNCONFIGURED
        self._subscriptions = []
        self._publishers = []
        self._shutdown_called = False
        self.cleanup_errors = []

    @property
    def subscriptions(self):
        return tuple(self._subscriptions)

    @property
    def publishers(self):
        return tuple(self._publishers)

    def create_publisher(self, topic, message_type):
        if self.state not in (LifecycleState.UNCONFIGURED, LifecycleState.INACTIVE):
            raise RuntimeError("Publishers can only be created before node activation")
        publisher = self.bus.create_publisher(topic, message_type)
        self._publishers.append(publisher)
        return publisher

    def create_subscription(self, topic, message_type, callback, qos=None):
        if self.state not in (LifecycleState.UNCONFIGURED, LifecycleState.INACTIVE):
            raise RuntimeError("Subscriptions can only be created before node activation")
        subscription = self.bus.subscribe(topic, message_type, callback, qos)
        self._subscriptions.append(subscription)
        return subscription

    def configure(self):
        self._require(LifecycleState.UNCONFIGURED)
        try:
            self.on_configure()
            self.state = LifecycleState.INACTIVE
        except Exception as exc:
            self._fail_and_cleanup(exc)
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
        except Exception as exc:
            self._fail_and_cleanup(exc)
            raise

    def deactivate(self):
        self._require(LifecycleState.ACTIVE)
        for subscription in self._subscriptions:
            subscription.enabled = False
            subscription.clear()
        try:
            # Publishers remain enabled during the hook so a node can publish
            # a final safe-state/status message after inbound work is stopped.
            self.on_deactivate()
        except Exception as exc:
            self._fail_and_cleanup(exc)
            raise
        self._disable_entities(clear=True)
        self.state = LifecycleState.INACTIVE

    def shutdown(self):
        if self.state == LifecycleState.FINALIZED:
            return
        self._disable_entities(clear=True)
        try:
            if not self._shutdown_called:
                self.on_shutdown()
                self._shutdown_called = True
        finally:
            self._close_entities()
            self.state = LifecycleState.FINALIZED

    def on_configure(self):
        pass

    def on_activate(self):
        pass

    def on_deactivate(self):
        pass

    def on_error(self, error):
        """Optional hook for recording or escalating a lifecycle failure."""

    def on_shutdown(self):
        pass

    def _fail_and_cleanup(self, error):
        self.state = LifecycleState.ERROR
        self._disable_entities(clear=True)
        try:
            self.on_error(error)
        except Exception as exc:
            self.cleanup_errors.append(f"on_error: {type(exc).__name__}: {exc}")
        try:
            if not self._shutdown_called:
                self.on_shutdown()
                self._shutdown_called = True
        except Exception as exc:
            self.cleanup_errors.append(f"on_shutdown: {type(exc).__name__}: {exc}")
            self._shutdown_called = True
        finally:
            self._close_entities()

    def _close_entities(self):
        for subscription in tuple(self._subscriptions):
            try:
                self.bus.unsubscribe(subscription)
            except Exception as exc:
                self.cleanup_errors.append(
                    f"unsubscribe {subscription.topic}: {type(exc).__name__}: {exc}"
                )
        for publisher in tuple(self._publishers):
            try:
                publisher.close()
            except Exception as exc:
                self.cleanup_errors.append(
                    f"close publisher {publisher.topic}: {type(exc).__name__}: {exc}"
                )
        self._subscriptions.clear()
        self._publishers.clear()

    def _disable_entities(self, *, clear):
        for publisher in self._publishers:
            publisher.enabled = False
        for subscription in self._subscriptions:
            subscription.enabled = False
            if clear:
                subscription.clear()

    def _require(self, expected):
        if self.state != expected:
            raise RuntimeError(
                f"Node {self.name} is {self.state.value}; expected {expected.value}"
            )
