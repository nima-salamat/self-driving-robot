"""Node lifecycle with deterministic rollback and resource ownership."""
from collections import deque
from dataclasses import dataclass
from enum import Enum
from functools import wraps
import math
import threading
import re
import time

from ..runtime.callback_gate import CallbackGate, CallbackQuiescenceTimeout
from .names import normalize_namespace, resolve_name


class LifecycleState(str, Enum):
    UNCONFIGURED = "unconfigured"
    INACTIVE = "inactive"
    ACTIVE = "active"
    FINALIZED = "finalized"
    ERROR = "error"


@dataclass(frozen=True)
class LifecycleEvent:
    sequence: int
    transition: str
    previous_state: LifecycleState
    current_state: LifecycleState
    success: bool
    timestamp_ns: int
    error: str | None = None


def _serialize_lifecycle_transition(method):
    """Serialize lifecycle methods without holding a lock through user work."""
    @wraps(method)
    def serialized(self, *args, **kwargs):
        ensure_safe = getattr(self, "_ensure_lifecycle_transition_safe", None)
        if callable(ensure_safe):
            ensure_safe()
        owner = threading.get_ident()
        with self._lifecycle_condition:
            if self._lifecycle_transition_owner == owner:
                raise RuntimeError("Lifecycle hooks cannot start nested transitions")
            while self._lifecycle_transition_owner is not None:
                self._lifecycle_condition.wait()
            self._lifecycle_transition_owner = owner
        try:
            return method(self, *args, **kwargs)
        finally:
            with self._lifecycle_condition:
                self._lifecycle_transition_owner = None
                self._lifecycle_condition.notify_all()
    return serialized


class Node:
    def __init__(
        self, name, bus, *, namespace="/", remappings=None,
        callback_quiescence_timeout_s=5.0,
    ):
        try:
            timeout_s = float(callback_quiescence_timeout_s)
        except (OverflowError, TypeError, ValueError):
            timeout_s = math.nan
        if (
            isinstance(callback_quiescence_timeout_s, bool)
            or not isinstance(callback_quiescence_timeout_s, (int, float))
            or not math.isfinite(timeout_s)
            or timeout_s < 0
        ):
            raise ValueError("callback_quiescence_timeout_s must be a finite non-negative number")
        self.callback_quiescence_timeout_s = timeout_s
        self._callback_gate = CallbackGate()
        self._lifecycle_condition = threading.Condition(threading.RLock())
        self._lifecycle_transition_owner = None
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            raise ValueError("Node name must be a simple identifier (letters, digits and underscores)")
        self.name = name
        self.namespace = normalize_namespace(namespace)
        if remappings is None:
            remappings = {}
        if not isinstance(remappings, dict):
            raise TypeError("remappings must be a dictionary")
        self.remappings = {}
        for source, target in remappings.items():
            resolved_source = resolve_name(source, self.name, self.namespace)
            resolved_target = resolve_name(target, self.name, self.namespace)
            if resolved_source in self.remappings:
                raise ValueError(f"Duplicate remapping source: {resolved_source}")
            self.remappings[resolved_source] = resolved_target
        self.bus = bus
        self.state = LifecycleState.UNCONFIGURED
        self._subscriptions = []
        self._publishers = []
        self._timers = []
        self.executor = None
        self.services = None
        self.actions = None
        self.context = None
        self.parameters = None
        self.state_store = None
        self.metrics = None
        self._service_names = []
        self._action_names = []
        self._shutdown_called = False
        self._error_recovery_safe = False
        self._deferred_cleanup_required = False
        self.cleanup_errors = []
        self._transition_sequence = 0
        self._transition_history = deque(maxlen=64)

    @property
    def transition_history(self):
        return tuple(self._transition_history)

    def _record_transition(self, transition, previous_state, success, error=None):
        self._transition_sequence += 1
        clock = getattr(self.context, "clock", None)
        timestamp_ns = clock.now_ns() if clock is not None else time.monotonic_ns()
        message = None if error is None else type(error).__name__ + ": " + str(error)
        self._transition_history.append(LifecycleEvent(
            sequence=self._transition_sequence,
            transition=transition,
            previous_state=previous_state,
            current_state=self.state,
            success=bool(success),
            timestamp_ns=timestamp_ns,
            error=message,
        ))
        journal = getattr(self.context, "journal", None)
        if journal is not None:
            try:
                journal.record(
                    "lifecycle_transition",
                    timestamp_ns=timestamp_ns,
                    node=self.fully_qualified_name,
                    details={
                        "transition": transition,
                        "from": previous_state.value,
                        "to": self.state.value,
                        "success": bool(success),
                        "error": message or "",
                    },
                )
            except Exception as exc:
                self.cleanup_errors.append(
                    f"journal lifecycle event: {type(exc).__name__}: {exc}"
                )

    @property
    def fully_qualified_name(self):
        prefix = "" if self.namespace == "/" else self.namespace
        return f"{prefix}/{self.name}"

    def resolve_name(self, name):
        """Resolve a name including this node's remapping rules."""
        return self._resolve_endpoint_name(name)

    def heartbeat(self):
        if self.context is None:
            raise RuntimeError("Node is not attached to a MiddlewareContext")
        return self.context.supervisor.heartbeat(self.fully_qualified_name)

    @property
    def subscriptions(self):
        return tuple(self._subscriptions)

    @property
    def publishers(self):
        return tuple(self._publishers)

    @property
    def service_names(self):
        return tuple(self._service_names)

    @property
    def action_names(self):
        return tuple(self._action_names)

    def create_publisher(
        self, topic, message_type, qos=None, *, schema_name=None, schema_version=None,
    ):
        if self.state not in (LifecycleState.UNCONFIGURED, LifecycleState.INACTIVE):
            raise RuntimeError("Publishers can only be created before node activation")
        topic = self._resolve_endpoint_name(topic)
        publisher = self.bus.create_publisher(
            topic, message_type, qos=qos,
            schema_name=schema_name, schema_version=schema_version,
        )
        self._publishers.append(publisher)
        return publisher

    def create_subscription(
        self, topic, message_type, callback, qos=None, *,
        schema_name=None, schema_version=None,
    ):
        if self.state not in (LifecycleState.UNCONFIGURED, LifecycleState.INACTIVE):
            raise RuntimeError("Subscriptions can only be created before node activation")
        topic = self._resolve_endpoint_name(topic)
        subscription = self.bus.subscribe(
            topic, message_type, callback, qos,
            schema_name=schema_name, schema_version=schema_version,
        )
        subscription._callback_gate = self._callback_gate
        self._subscriptions.append(subscription)
        return subscription

    def create_timer(
        self, period_ns, callback, *, start_immediately=False,
        max_consecutive_failures=None,
    ):
        if self.state not in (LifecycleState.UNCONFIGURED, LifecycleState.INACTIVE):
            raise RuntimeError("Timers can only be created before node activation")
        if self.executor is None:
            raise RuntimeError("No Executor is attached to this node")
        timer = self.executor.add_timer(
            period_ns,
            callback,
            start_immediately=start_immediately,
            max_consecutive_failures=max_consecutive_failures,
            initially_enabled=False,
            _callback_gate=self._callback_gate,
        )
        self._timers.append(timer)
        return timer

    def attach_communication(self, *, services=None, actions=None):
        if self.state != LifecycleState.UNCONFIGURED:
            raise RuntimeError("Communication registries must be attached before configuration")
        if services is not None:
            self.services = services
        if actions is not None:
            self.actions = actions

    def declare_parameter(self, name, default, validator=None, *, descriptor=None):
        if self.parameters is None:
            raise RuntimeError("No ParameterStore is attached to this node")
        if self.state not in (LifecycleState.UNCONFIGURED, LifecycleState.INACTIVE):
            raise RuntimeError("Parameters can only be declared before node activation")
        key = self._parameter_key(name)
        self.parameters.declare(key, default, validator, descriptor=descriptor)
        return key

    def get_parameter(self, name):
        if self.parameters is None:
            raise RuntimeError("No ParameterStore is attached to this node")
        return self.parameters.get(self._parameter_key(name))

    def set_parameter(self, name, value):
        if self.parameters is None:
            raise RuntimeError("No ParameterStore is attached to this node")
        if self.state not in (LifecycleState.UNCONFIGURED, LifecycleState.INACTIVE):
            raise RuntimeError("Runtime parameter changes are disabled while node is active")
        return self.parameters.set(self._parameter_key(name), value)

    def set_parameters(self, changes):
        if self.parameters is None:
            raise RuntimeError("No ParameterStore is attached to this node")
        if self.state not in (LifecycleState.UNCONFIGURED, LifecycleState.INACTIVE):
            raise RuntimeError("Runtime parameter changes are disabled while node is active")
        if not isinstance(changes, dict) or not changes:
            raise ValueError("changes must be a non-empty dictionary")
        namespaced = {self._parameter_key(name): value for name, value in changes.items()}
        return self.parameters.set_many(namespaced)

    def _resolve_endpoint_name(self, name):
        resolved = resolve_name(name, self.name, self.namespace)
        return self.remappings.get(resolved, resolved)

    def _parameter_key(self, name):
        if not isinstance(name, str) or not name:
            raise ValueError("parameter name must be a non-empty string")
        prefix = f"{self.fully_qualified_name.strip('/')}/"
        if name.startswith(prefix):
            return name
        return f"{prefix}{name}"

    def create_service(self, name, request_type, response_type, handler):
        if self.state not in (LifecycleState.UNCONFIGURED, LifecycleState.INACTIVE):
            raise RuntimeError("Services can only be created before node activation")
        if self.services is None:
            raise RuntimeError("No ServiceRegistry is attached to this node")
        name = self._resolve_endpoint_name(name)
        resolved = name
        self.services.register(
            resolved, request_type, response_type, handler,
            enabled=False, callback_gate=self._callback_gate,
        )
        self._service_names.append(resolved)
        return resolved

    def create_action(self, name, goal_type, feedback_type, result_type, handler):
        if self.state not in (LifecycleState.UNCONFIGURED, LifecycleState.INACTIVE):
            raise RuntimeError("Actions can only be created before node activation")
        if self.actions is None:
            raise RuntimeError("No ActionRegistry is attached to this node")
        name = self._resolve_endpoint_name(name)
        resolved = name
        self.actions.register(
            resolved, goal_type, feedback_type, result_type, handler,
            enabled=False, callback_gate=self._callback_gate,
        )
        self._action_names.append(resolved)
        return resolved

    @_serialize_lifecycle_transition
    def configure(self):
        previous = self.state
        self._require(LifecycleState.UNCONFIGURED)
        try:
            self.on_configure()
            self.state = LifecycleState.INACTIVE
        except Exception as exc:
            self._fail_and_cleanup(exc)
            self._record_transition("configure", previous, False, exc)
            raise
        self._record_transition("configure", previous, True)

    @_serialize_lifecycle_transition
    def activate(self):
        previous = self.state
        self._require(LifecycleState.INACTIVE)
        try:
            self.on_activate()
            for publisher in self._publishers:
                publisher._set_enabled(True)
            for subscription in self._subscriptions:
                subscription._set_enabled(True)
            for name in self._service_names:
                self.services._set_enabled(name, True)
            for name in self._action_names:
                self.actions._set_enabled(name, True)
            self._set_timers_enabled(True)
            self.state = LifecycleState.ACTIVE
            self._callback_gate.open()
            # Hooks that require an actually ACTIVE node must run after the
            # lifecycle state and callback admission gate have both changed.
            self.on_activated()
        except Exception as exc:
            self._fail_and_cleanup(exc)
            self._record_transition("activate", previous, False, exc)
            raise
        self._record_transition("activate", previous, True)

    @_serialize_lifecycle_transition
    def deactivate(self):
        previous = self.state
        self._require(LifecycleState.ACTIVE)
        self._callback_gate.close()
        self._set_timers_enabled(False)
        for subscription in self._subscriptions:
            subscription._set_enabled(False)
            subscription.clear()
        self._set_communication_enabled(False)
        try:
            self._wait_for_callback_quiescence()
            self.on_deactivate()
        except CallbackQuiescenceTimeout as exc:
            self._fail_quiescence_transition("deactivate", previous, exc)
        except Exception as exc:
            self._fail_and_cleanup(exc)
            self._record_transition("deactivate", previous, False, exc)
            raise
        self._disable_entities(clear=True)
        self.state = LifecycleState.INACTIVE
        self._record_transition("deactivate", previous, True)

    @_serialize_lifecycle_transition
    def cleanup(self):
        """Release configured resources and return an inactive node to unconfigured."""
        previous = self.state
        self._require(LifecycleState.INACTIVE)
        self._disable_entities(clear=True)
        try:
            self._wait_for_callback_quiescence()
            self.on_cleanup()
        except CallbackQuiescenceTimeout as exc:
            self._fail_quiescence_transition("cleanup", previous, exc)
        except Exception as exc:
            self._fail_and_cleanup(exc)
            self._record_transition("cleanup", previous, False, exc)
            raise
        self._close_entities()
        self.state = LifecycleState.UNCONFIGURED
        self._record_transition("cleanup", previous, True)

    @_serialize_lifecycle_transition
    def shutdown(self):
        if self.state == LifecycleState.FINALIZED:
            return
        previous = self.state
        self._disable_entities(clear=True)
        try:
            self._wait_for_callback_quiescence()
        except CallbackQuiescenceTimeout as exc:
            self._fail_quiescence_transition("shutdown", previous, exc)
        error = None
        try:
            if self._deferred_cleanup_required:
                # A previous lifecycle transition could not run cleanup because
                # a callback was still executing. Once the common barrier is
                # idle, finish that deferred cleanup before the shutdown hook.
                self.on_cleanup()
                self._deferred_cleanup_required = False
        except Exception as exc:
            error = exc
            self.cleanup_errors.append(
                "deferred on_cleanup during shutdown: "
                + type(exc).__name__ + ": " + str(exc)
            )
        try:
            if not self._shutdown_called:
                self._shutdown_called = True
                self.on_shutdown()
        except Exception as exc:
            if error is None:
                error = exc
            self.cleanup_errors.append("on_shutdown: " + type(exc).__name__ + ": " + str(exc))
        finally:
            self._close_entities()
            self.state = LifecycleState.FINALIZED
            self._record_transition("shutdown", previous, error is None, error)
        if error is not None:
            raise error

    @_serialize_lifecycle_transition
    def reset_error(self):
        """Return a safely-cleaned error node to UNCONFIGURED for explicit retry."""
        previous = self.state
        self._require(LifecycleState.ERROR)
        if not self._error_recovery_safe:
            raise RuntimeError(
                f"Node {self.name} cannot be reset: error cleanup was not confirmed"
            )
        self.state = LifecycleState.UNCONFIGURED
        self._error_recovery_safe = False
        # A recovered node starts a new lifecycle generation.
        self._shutdown_called = False
        self._record_transition("reset_error", previous, True)

    def on_configure(self):
        pass

    def on_activate(self):
        pass

    def on_activated(self):
        """Optional hook called after state=ACTIVE and callbacks are admitted."""
        pass

    def on_deactivate(self):
        pass

    def on_cleanup(self):
        pass

    def on_error(self, error):
        """Optional hook for recording or escalating a lifecycle failure."""

    def on_shutdown(self):
        pass

    def _ensure_lifecycle_transition_safe(self):
        """Reject direct lifecycle transitions from this Node's callbacks."""
        self._callback_gate.ensure_not_in_callback()

    def _wait_for_callback_quiescence(self):
        """Wait until every admitted subscription/timer callback has returned."""
        return self._callback_gate.wait_for_idle(
            self.callback_quiescence_timeout_s
        )

    def _fail_quiescence_transition(self, transition, previous_state, error):
        """Fail closed without releasing resources still reachable by a callback."""
        for publisher in self._publishers:
            try:
                publisher._set_enabled(False)
            except Exception as exc:
                self.cleanup_errors.append(
                    f"disable publisher {publisher.topic}: {type(exc).__name__}: {exc}"
                )
        self.state = LifecycleState.ERROR
        self._error_recovery_safe = False
        self._deferred_cleanup_required = True
        self._record_transition(transition, previous_state, False, error)
        raise error

    def _fail_and_cleanup(self, error):
        self.state = LifecycleState.ERROR
        cleanup_error_count = len(self.cleanup_errors)
        self._disable_entities(clear=True)
        try:
            self._wait_for_callback_quiescence()
        except CallbackQuiescenceTimeout as exc:
            self.cleanup_errors.append(
                f"callback quiescence before error cleanup: {type(exc).__name__}: {exc}"
            )
            self._error_recovery_safe = False
            self._deferred_cleanup_required = True
            return
        try:
            self.on_error(error)
        except Exception as exc:
            self.cleanup_errors.append(f"on_error: {type(exc).__name__}: {exc}")

        cleanup_succeeded = True
        try:
            self.on_cleanup()
        except Exception as exc:
            cleanup_succeeded = False
            self.cleanup_errors.append(f"on_cleanup after error: {type(exc).__name__}: {exc}")
        try:
            # Preserve the established failure contract: on_shutdown is invoked
            # once when rollback fails. reset_error() starts a new generation
            # and permits the terminal hook to run again at final shutdown.
            if not self._shutdown_called:
                self.on_shutdown()
                self._shutdown_called = True
        except Exception as exc:
            cleanup_succeeded = False
            self.cleanup_errors.append(f"on_shutdown after error: {type(exc).__name__}: {exc}")
            self._shutdown_called = True
        finally:
            self._close_entities()

        self._error_recovery_safe = (
            cleanup_succeeded and len(self.cleanup_errors) == cleanup_error_count
        )

    def _close_entities(self):
        for timer in tuple(self._timers):
            try:
                if self.executor is not None:
                    self.executor.remove_timer(timer)
                timer.close()
            except Exception as exc:
                self.cleanup_errors.append(
                    f"close timer: {type(exc).__name__}: {exc}"
                )
        self._timers.clear()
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
        for name in tuple(self._service_names):
            try:
                self.services.unregister(name)
            except Exception as exc:
                self.cleanup_errors.append(
                    f"unregister service {name}: {type(exc).__name__}: {exc}"
                )
        for name in tuple(self._action_names):
            try:
                self.actions.unregister(name)
            except Exception as exc:
                self.cleanup_errors.append(
                    f"unregister action {name}: {type(exc).__name__}: {exc}"
                )
        self._service_names.clear()
        self._action_names.clear()

    def _disable_entities(self, *, clear):
        self._callback_gate.close()
        self._set_timers_enabled(False)
        for publisher in self._publishers:
            try:
                publisher._set_enabled(False)
            except Exception as exc:
                self.cleanup_errors.append(
                    f"disable publisher {publisher.topic}: {type(exc).__name__}: {exc}"
                )
        for subscription in self._subscriptions:
            try:
                subscription._set_enabled(False)
                if clear:
                    subscription.clear()
            except Exception as exc:
                self.cleanup_errors.append(
                    f"disable subscription {subscription.topic}: {type(exc).__name__}: {exc}"
                )
        self._set_communication_enabled(False)

    def _set_timers_enabled(self, enabled):
        for timer in tuple(self._timers):
            try:
                timer._set_enabled(enabled)
            except Exception as exc:
                self.cleanup_errors.append(
                    f"set timer state: {type(exc).__name__}: {exc}"
                )

    def _set_communication_enabled(self, enabled):
        if self.services is not None:
            for name in self._service_names:
                try:
                    self.services._set_enabled(name, enabled)
                except Exception as exc:
                    self.cleanup_errors.append(
                        f"set service {name} enabled={enabled}: {type(exc).__name__}: {exc}"
                    )
        if self.actions is not None:
            for name in self._action_names:
                try:
                    self.actions._set_enabled(name, enabled)
                except Exception as exc:
                    self.cleanup_errors.append(
                        f"set action {name} enabled={enabled}: {type(exc).__name__}: {exc}"
                    )

    def _require(self, expected):
        if self.state != expected:
            raise RuntimeError(
                f"Node {self.name} is {self.state.value}; expected {expected.value}"
            )
