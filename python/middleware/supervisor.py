"""Dependency-aware lifecycle supervision with conservative fault handling.

This supervisor intentionally does not auto-restart nodes. Hardware owners may
require an explicit firmware handshake or operator action before reactivation.
"""
from collections import deque
from dataclasses import dataclass
import threading

from .core.node import LifecycleState


@dataclass(frozen=True)
class NodePolicy:
    dependencies: tuple = ()
    heartbeat_timeout_ns: int | None = None
    critical: bool = False

    def __post_init__(self):
        if not isinstance(self.dependencies, tuple) or any(
            not isinstance(name, str) or not name for name in self.dependencies
        ):
            raise TypeError("dependencies must be a tuple of node names")
        if len(set(self.dependencies)) != len(self.dependencies):
            raise ValueError("node dependencies must be unique")
        if self.heartbeat_timeout_ns is not None and (
            isinstance(self.heartbeat_timeout_ns, bool)
            or not isinstance(self.heartbeat_timeout_ns, int)
            or self.heartbeat_timeout_ns < 1
        ):
            raise ValueError("heartbeat_timeout_ns must be a positive integer or None")
        if not isinstance(self.critical, bool):
            raise TypeError("critical must be bool")


class RuntimeSupervisor:
    """Orders node startup, checks leases, and deactivates dependent components."""

    def __init__(
        self, node_registry, clock, *, fault_handler=None, fault_history_limit=256
    ):
        if not callable(getattr(node_registry, "nodes", None)):
            raise TypeError("node_registry must provide nodes()")
        if not callable(getattr(clock, "now_ns", None)):
            raise TypeError("clock must provide now_ns()")
        if fault_handler is not None and not callable(fault_handler):
            raise TypeError("fault_handler must be callable or None")
        if (
            isinstance(fault_history_limit, bool)
            or not isinstance(fault_history_limit, int)
            or fault_history_limit < 1
        ):
            raise ValueError("fault_history_limit must be a positive integer")
        self.nodes = node_registry
        self.clock = clock
        self.fault_handler = fault_handler
        self._lock = threading.RLock()
        self._transition_lock = threading.RLock()
        self._policies = {}
        self._heartbeats = {}
        self._faults = deque(maxlen=fault_history_limit)
        self._faults_dropped = 0
        self._faulting = set()
        self._started = False
        self.journal = None

    def _record(self, event_type, node_name="", **details):
        if self.journal is None:
            return
        try:
            self.journal.record(
                event_type,
                node=node_name,
                details=details,
            )
        except Exception:
            pass

    def _append_fault_locked(self, event):
        if len(self._faults) == self._faults.maxlen:
            self._faults_dropped += 1
        self._faults.append(event)

    def _ensure_current_thread_outside_callbacks(self):
        """Fail fast before taking the transition lock from callback context.

        This prevents a callback from blocking on a Supervisor transition that
        is itself waiting for that callback to leave its Node.
        """
        with self._lock:
            nodes = tuple(node for node, _policy in self._policies.values())
        for node in nodes:
            ensure_safe = getattr(node, "_ensure_lifecycle_transition_safe", None)
            if callable(ensure_safe):
                ensure_safe()

    def _ensure_nodes_transition_safe(self, node_names):
        """Preflight affected nodes before mutating Supervisor fault state."""
        for name in node_names:
            node = self._policies[name][0]
            ensure_safe = getattr(node, "_ensure_lifecycle_transition_safe", None)
            if callable(ensure_safe):
                ensure_safe()

    def register(self, node, *, dependencies=(), heartbeat_timeout_ns=None, critical=False):
        if not hasattr(node, "name") or not hasattr(node, "state"):
            raise TypeError("node must provide name and lifecycle state")
        if isinstance(dependencies, str):
            raise TypeError("dependencies must be a sequence of node names, not a string")
        try:
            dependency_names = tuple(dependencies)
        except TypeError:
            raise TypeError("dependencies must be an iterable of node names") from None
        if any(not isinstance(dependency, str) or not dependency for dependency in dependency_names):
            raise TypeError("dependencies must contain non-empty node names")
        node_key = getattr(node, "fully_qualified_name", node.name)
        namespace = getattr(node, "namespace", "/")
        dependency_names = tuple(
            dependency if dependency.startswith("/")
            else (f"{namespace.rstrip('/')}/{dependency}" if namespace != "/" else f"/{dependency}")
            for dependency in dependency_names
        )
        if node_key in dependency_names:
            raise ValueError("a node cannot depend on itself")
        policy = NodePolicy(dependency_names, heartbeat_timeout_ns, critical)
        with self._transition_lock:
            with self._lock:
                if self._started:
                    raise RuntimeError("cannot register supervision policy after startup")
                if node_key in self._policies:
                    raise ValueError(f"node already supervised: {node_key}")
                self._policies[node_key] = (node, policy)
                self._heartbeats[node_key] = self.clock.now_ns()
        return policy

    def _display_name(self, key):
        # Always expose canonical fully-qualified names, including the root namespace.
        return key

    @staticmethod
    def _callbacks_accepting(node):
        gate = getattr(node, "_callback_gate", None)
        return bool(getattr(gate, "accepting", True))

    @staticmethod
    def _node_transitioning(node):
        condition = getattr(node, "_lifecycle_condition", None)
        if condition is None:
            return False
        with condition:
            return getattr(node, "_lifecycle_transition_owner", None) is not None

    @classmethod
    def _node_operational(cls, node):
        return (
            node.state == LifecycleState.ACTIVE
            and cls._callbacks_accepting(node)
            and not cls._node_transitioning(node)
        )

    def _graph_operational_locked(self):
        return all(
            self._node_operational(node)
            for node, _policy in self._policies.values()
        )

    def _ordered_names(self):
        names = set(self._policies)
        for name, (_, policy) in self._policies.items():
            missing = set(policy.dependencies) - names
            if missing:
                raise ValueError(f"{name} has unknown dependencies: {sorted(missing)}")
        ordered, temporary, permanent = [], set(), set()

        def visit(name):
            if name in permanent:
                return
            if name in temporary:
                raise ValueError("supervised node dependency cycle detected")
            temporary.add(name)
            for dependency in self._policies[name][1].dependencies:
                visit(dependency)
            temporary.remove(name)
            permanent.add(name)
            ordered.append(name)

        for name in self._policies:
            visit(name)
        return tuple(ordered)

    def start_all(self):
        self._ensure_current_thread_outside_callbacks()
        with self._transition_lock:
            with self._lock:
                self._started = self._graph_operational_locked()
                if self._started:
                    raise RuntimeError("supervisor is already started")
                order = self._ordered_names()
                policies = {name: self._policies[name] for name in order}

            started = []
            try:
                for name in order:
                    node, policy = policies[name]
                    with self._lock:
                        inactive_dependencies = [
                            dependency for dependency in policy.dependencies
                            if not self._node_operational(policies[dependency][0])
                        ]
                    if inactive_dependencies:
                        raise RuntimeError(
                            f"dependencies {inactive_dependencies} are not active for {name}"
                        )
                    if node.state == LifecycleState.UNCONFIGURED:
                        node.configure()
                    if node.state == LifecycleState.INACTIVE:
                        node.activate()
                    if node.state != LifecycleState.ACTIVE:
                        raise RuntimeError(f"node {name} did not become active")
                    if not self._callbacks_accepting(node):
                        raise RuntimeError(
                            f"node {name} is ACTIVE but its callback gate is closed"
                        )
                    with self._lock:
                        self._heartbeats[name] = self.clock.now_ns()
                    started.append(name)
                    self._record("supervisor_node_started", name)

                with self._lock:
                    self._started = self._graph_operational_locked()
                    if not self._started:
                        raise RuntimeError(
                            "supervisor startup finished without an operational graph"
                        )
                self._record("supervisor_started", details_count=len(started))
                return tuple(self._display_name(name) for name in started)
            except Exception as exc:
                rollback_failures = []
                for name in reversed(started):
                    node = policies[name][0]
                    try:
                        if node.state == LifecycleState.ACTIVE:
                            node.deactivate()
                    except Exception as rollback_exc:
                        detail = (
                            f"{name}: {type(rollback_exc).__name__}: {rollback_exc}"
                        )
                        rollback_failures.append(detail)
                        with self._lock:
                            self._append_fault_locked(
                                (
                                    self.clock.now_ns(),
                                    "startup_rollback_failed",
                                    detail,
                                )
                            )
                with self._lock:
                    self._started = False
                    self._append_fault_locked(
                        (self.clock.now_ns(), "startup_failed", str(exc))
                    )
                self._record(
                    "supervisor_startup_failed",
                    reason=str(exc),
                    rollback_failures=len(rollback_failures),
                )
                raise

    def _resolve_key(self, node_name):
        if not isinstance(node_name, str) or not node_name:
            raise TypeError("node_name must be a non-empty string")
        if node_name in self._policies:
            return node_name
        matches = [
            key for key, (node, _) in self._policies.items()
            if node.name == node_name
        ]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise LookupError(f"ambiguous supervised node name: {node_name}")
        raise LookupError(f"unknown supervised node: {node_name}")

    def heartbeat(self, node_name):
        with self._lock:
            key = self._resolve_key(node_name)
            node = self._policies[key][0]
            if key in self._faulting:
                raise RuntimeError(f"node is undergoing fault handling: {key}")
            if node.state != LifecycleState.ACTIVE:
                raise RuntimeError(f"cannot heartbeat inactive node: {key}")
            self._heartbeats[key] = self.clock.now_ns()

    def _prepare_fault_locked(self, node_name, reason, *, heartbeat_cutoff_ns=None):
        if node_name in self._faulting:
            return None
        node, policy = self._policies[node_name]
        if heartbeat_cutoff_ns is not None:
            if node.state != LifecycleState.ACTIVE:
                return None
            if self._heartbeats[node_name] > heartbeat_cutoff_ns:
                return None

        # A critical component failure invalidates the whole runtime. A
        # non-critical failure invalidates only its dependency subtree.
        critical = policy.critical
        affected = set(self._policies) if critical else {node_name}
        changed = True
        while changed:
            changed = False
            for name, (_, candidate_policy) in self._policies.items():
                if (
                    name not in affected
                    and affected.intersection(candidate_policy.dependencies)
                ):
                    affected.add(name)
                    changed = True
        order = self._ordered_names()
        # Do not mark a fault in progress if its lifecycle transition would
        # synchronously wait for a callback on the current thread.
        self._ensure_nodes_transition_safe(affected)
        self._faulting.update(affected)
        return node_name, reason, critical, affected, order

    def _apply_fault_plan(self, plan):
        node_name, reason, critical, affected, order = plan
        affected_order = tuple(name for name in reversed(order) if name in affected)
        try:
            for name in affected_order:
                node = self._policies[name][0]
                try:
                    if node.state == LifecycleState.ACTIVE:
                        # User lifecycle hooks and thread joins must never run
                        # while the supervisor registry lock is held.
                        node.deactivate()
                except Exception as exc:
                    with self._lock:
                        self._append_fault_locked(
                            (self.clock.now_ns(), "deactivation_failed", f"{name}: {exc}")
                        )
        finally:
            with self._lock:
                self._append_fault_locked((self.clock.now_ns(), node_name, reason))
                # "started" means the complete registered graph is active, not
                # merely that a critical node has avoided failing. A non-critical
                # node can still deactivate a dependent subtree (including the
                # mode bridge), so recompute from lifecycle truth after every fault.
                self._started = self._graph_operational_locked()
                self._faulting.difference_update(affected)
            self._record(
                "supervisor_fault",
                node_name,
                reason=reason,
                affected_nodes=len(affected),
                critical=critical,
            )

        if self.fault_handler is not None:
            try:
                self.fault_handler(node_name, reason, affected_order)
            except Exception as exc:
                with self._lock:
                    self._append_fault_locked(
                        (self.clock.now_ns(), "fault_handler_failed", str(exc))
                    )

    def check_health(self):
        self._ensure_current_thread_outside_callbacks()
        with self._transition_lock:
            now = self.clock.now_ns()
            with self._lock:
                candidates = []
                for name, (node, policy) in self._policies.items():
                    if (
                        node.state != LifecycleState.ACTIVE
                        or self._node_transitioning(node)
                    ):
                        continue
                    if not self._callbacks_accepting(node):
                        candidates.append((name, "callback_gate_closed", None))
                        continue

                    dependency_nodes = [
                        self._policies[dependency][0]
                        for dependency in policy.dependencies
                    ]
                    if any(self._node_transitioning(dependency) for dependency in dependency_nodes):
                        # A dependency may be in the middle of a serialized
                        # activation/deactivation. Re-check on the next health
                        # cycle instead of faulting its consumer on a transient state.
                        continue
                    unavailable_dependencies = [
                        dependency for dependency in policy.dependencies
                        if not self._node_operational(self._policies[dependency][0])
                    ]
                    if unavailable_dependencies:
                        candidates.append((
                            name,
                            "dependency_inactive:"
                            + ",".join(sorted(unavailable_dependencies)),
                            None,
                        ))
                    elif (
                        policy.heartbeat_timeout_ns is not None
                        and now - self._heartbeats[name] >= policy.heartbeat_timeout_ns
                    ):
                        candidates.append((
                            name,
                            "heartbeat_timeout",
                            now - policy.heartbeat_timeout_ns,
                        ))

            results = []
            for name, reason, heartbeat_cutoff_ns in candidates:
                with self._lock:
                    node = self._policies[name][0]
                    if (
                        node.state != LifecycleState.ACTIVE
                        or self._node_transitioning(node)
                    ):
                        plan = None
                    elif reason.startswith("dependency_inactive:") and all(
                        self._node_operational(self._policies[dependency][0])
                        for dependency in self._policies[name][1].dependencies
                    ):
                        # Dependency recovered while candidates were being built.
                        plan = None
                    elif reason == "callback_gate_closed" and self._callbacks_accepting(node):
                        plan = None
                    else:
                        plan = self._prepare_fault_locked(
                            name,
                            reason,
                            heartbeat_cutoff_ns=heartbeat_cutoff_ns,
                        )
                if plan is not None:
                    self._apply_fault_plan(plan)
                    results.append(self._display_name(name))
            return tuple(results)

    def report_fault(self, node_name, reason):
        if not isinstance(reason, str) or not reason:
            raise ValueError("reason must be a non-empty string")
        self._ensure_current_thread_outside_callbacks()
        with self._transition_lock:
            with self._lock:
                key = self._resolve_key(node_name)
                plan = self._prepare_fault_locked(key, reason)
            if plan is None:
                return False
            self._apply_fault_plan(plan)
            return True

    def recover(self, node_name):
        self._ensure_current_thread_outside_callbacks()
        with self._transition_lock:
            with self._lock:
                node_key = self._resolve_key(node_name)
                node, policy = self._policies[node_key]
                if node_key in self._faulting:
                    raise RuntimeError("node fault handling has not completed")
                for dependency in policy.dependencies:
                    if self._policies[dependency][0].state != LifecycleState.ACTIVE:
                        raise RuntimeError(f"dependency {dependency} is not active")

            if node.state not in (
                LifecycleState.ERROR,
                LifecycleState.UNCONFIGURED,
                LifecycleState.INACTIVE,
            ):
                raise RuntimeError(
                    "only inactive, unconfigured, or safely-resettable error nodes can recover"
                )

            try:
                if node.state == LifecycleState.ERROR:
                    node.reset_error()
                if node.state == LifecycleState.UNCONFIGURED:
                    node.configure()

                with self._lock:
                    self._faulting.discard(node_key)
                node.activate()
                with self._lock:
                    self._heartbeats[node_key] = self.clock.now_ns()
                    self._started = self._graph_operational_locked()
            except Exception as exc:
                # A failed lifecycle transition must remain visible as a fault.
                # If activation completed before a later bookkeeping failure,
                # return the node to its safe inactive/error state as well.
                if node.state == LifecycleState.ACTIVE:
                    try:
                        node.deactivate()
                    except Exception:
                        pass
                with self._lock:
                    self._faulting.add(node_key)
                    self._append_fault_locked(
                        (self.clock.now_ns(), "recovery_failed", f"{node_key}: {exc}")
                    )
                    self._started = False
                self._record("supervisor_recovery_failed", node_key, reason=str(exc))
                raise

            self._record("supervisor_node_recovered", node_key)
            return node.state

    def recover_subtree(self, node_name):
        """Explicitly reconfigure and reactivate a failed node and its dependents."""
        self._ensure_current_thread_outside_callbacks()
        with self._transition_lock:
            with self._lock:
                root = self._resolve_key(node_name)
                affected = {root}
                changed = True
                while changed:
                    changed = False
                    for name, (_, policy) in self._policies.items():
                        if name not in affected and affected.intersection(policy.dependencies):
                            affected.add(name)
                            changed = True
                order = self._ordered_names()
                policies = {name: self._policies[name] for name in order}
                external_dependencies = {
                    dependency
                    for name in affected
                    for dependency in policies[name][1].dependencies
                    if dependency not in affected
                }
                inactive_dependencies = [
                    name for name in external_dependencies
                    if not self._node_operational(policies[name][0])
                ]
                blocked_active_nodes = [
                    name for name in affected
                    if policies[name][0].state == LifecycleState.ACTIVE
                    and not self._callbacks_accepting(policies[name][0])
                ]
                if blocked_active_nodes:
                    raise RuntimeError(
                        "active nodes have closed callback gates and must be "
                        f"faulted before recovery: {sorted(blocked_active_nodes)}"
                    )
                if inactive_dependencies:
                    raise RuntimeError(
                        f"dependencies outside the recovery subtree are inactive: "
                        f"{sorted(inactive_dependencies)}"
                    )

            newly_active = []
            try:
                for name in order:
                    if name not in affected:
                        continue
                    node = policies[name][0]
                    if node.state == LifecycleState.ERROR:
                        node.reset_error()
                    if node.state == LifecycleState.UNCONFIGURED:
                        node.configure()
                    if node.state == LifecycleState.INACTIVE:
                        with self._lock:
                            self._faulting.discard(name)
                        node.activate()
                        newly_active.append(name)
                    elif node.state == LifecycleState.ACTIVE:
                        with self._lock:
                            self._faulting.discard(name)
                    else:
                        raise RuntimeError(
                            f"node {name} cannot be recovered from {node.state.value}"
                        )
                    with self._lock:
                        self._heartbeats[name] = self.clock.now_ns()

                with self._lock:
                    self._faulting.difference_update(affected)
                    self._started = self._graph_operational_locked()
                self._record(
                    "supervisor_subtree_recovered",
                    root,
                    recovered_nodes=len(affected),
                )
                return tuple(self._display_name(name) for name in order if name in affected)
            except Exception as exc:
                for name in reversed(newly_active):
                    node = policies[name][0]
                    try:
                        if node.state == LifecycleState.ACTIVE:
                            node.deactivate()
                    except Exception:
                        pass
                with self._lock:
                    self._faulting.update(affected)
                    self._append_fault_locked(
                        (self.clock.now_ns(), "recovery_failed", f"{root}: {exc}")
                    )
                    self._started = False
                raise

    def stop_all(self):
        """Deactivate all managed nodes in reverse dependency order.

        Nodes remain INACTIVE so an operator can deliberately call start_all()
        again. Final resource destruction belongs to MiddlewareContext.shutdown().
        """
        self._ensure_current_thread_outside_callbacks()
        with self._transition_lock:
            with self._lock:
                order = self._ordered_names()
                policies = {name: self._policies[name] for name in order}
                self._ensure_nodes_transition_safe(order)
                self._faulting.update(order)
            stopped = []
            for name in reversed(order):
                node = policies[name][0]
                try:
                    if node.state == LifecycleState.ACTIVE:
                        node.deactivate()
                    if node.state == LifecycleState.INACTIVE:
                        stopped.append(name)
                except Exception as exc:
                    with self._lock:
                        self._append_fault_locked(
                            (self.clock.now_ns(), "shutdown_failed", f"{name}: {exc}")
                        )
            with self._lock:
                self._started = False
                self._faulting.clear()
            self._record("supervisor_stopped", details_count=len(stopped))
            return tuple(self._display_name(name) for name in stopped)

    def snapshot(self):
        with self._lock:
            return {
                "started": self._started and self._graph_operational_locked(),
                "nodes": {
                    name: {
                        "state": node.state.value,
                        "callbacks_accepting": self._callbacks_accepting(node),
                        "callbacks_in_flight": getattr(
                            getattr(node, "_callback_gate", None), "in_flight", 0
                        ),
                        "lifecycle_transition_in_progress": self._node_transitioning(node),
                        "dependencies": policy.dependencies,
                        "heartbeat_ns": self._heartbeats[name],
                        "heartbeat_timeout_ns": policy.heartbeat_timeout_ns,
                        "critical": policy.critical,
                    }
                    for name, (node, policy) in self._policies.items()
                },
                "faults": tuple(self._faults),
                "faults_dropped": self._faults_dropped,
            }
