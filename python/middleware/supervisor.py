"""Dependency-aware lifecycle supervision with conservative fault handling.

This supervisor intentionally does not auto-restart nodes. Hardware owners may
require an explicit firmware handshake or operator action before reactivation.
"""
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

    def __init__(self, node_registry, clock, *, fault_handler=None):
        if not callable(getattr(node_registry, "nodes", None)):
            raise TypeError("node_registry must provide nodes()")
        if not callable(getattr(clock, "now_ns", None)):
            raise TypeError("clock must provide now_ns()")
        if fault_handler is not None and not callable(fault_handler):
            raise TypeError("fault_handler must be callable or None")
        self.nodes = node_registry
        self.clock = clock
        self.fault_handler = fault_handler
        self._lock = threading.RLock()
        self._policies = {}
        self._heartbeats = {}
        self._faults = []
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
        with self._lock:
            if self._started:
                raise RuntimeError("cannot register supervision policy after startup")
            if node_key in self._policies:
                raise ValueError(f"node already supervised: {node_key}")
            self._policies[node_key] = (node, policy)
            self._heartbeats[node_key] = self.clock.now_ns()
        return policy

    def _display_name(self, key):
        node = self._policies[key][0]
        return key if getattr(node, "namespace", "/") != "/" else node.name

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
        with self._lock:
            if self._started:
                raise RuntimeError("supervisor is already started")
            order = self._ordered_names()
            started = []
            try:
                for name in order:
                    node = self._policies[name][0]
                    for dependency in self._policies[name][1].dependencies:
                        if self._policies[dependency][0].state != LifecycleState.ACTIVE:
                            raise RuntimeError(f"dependency {dependency} is not active for {name}")
                    if node.state == LifecycleState.UNCONFIGURED:
                        node.configure()
                    if node.state == LifecycleState.INACTIVE:
                        node.activate()
                    if node.state != LifecycleState.ACTIVE:
                        raise RuntimeError(f"node {name} did not become active")
                    self._heartbeats[name] = self.clock.now_ns()
                    started.append(name)
                    self._record("supervisor_node_started", name)
                self._started = True
                self._record("supervisor_started", details_count=len(started))
                return tuple(self._display_name(name) for name in started)
            except Exception as exc:
                for name in reversed(started):
                    node = self._policies[name][0]
                    try:
                        if node.state == LifecycleState.ACTIVE:
                            node.deactivate()
                    except Exception:
                        pass
                self._faults.append((self.clock.now_ns(), "startup_failed", str(exc)))
                self._record("supervisor_startup_failed", reason=str(exc))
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
            if node.state != LifecycleState.ACTIVE:
                raise RuntimeError(f"cannot heartbeat inactive node: {key}")
            self._heartbeats[key] = self.clock.now_ns()

    def check_health(self):
        now = self.clock.now_ns()
        with self._lock:
            expired = [
                name for name, (node, policy) in self._policies.items()
                if policy.heartbeat_timeout_ns is not None
                and node.state == LifecycleState.ACTIVE
                and now - self._heartbeats[name] >= policy.heartbeat_timeout_ns
            ]
            results = []
            for name in expired:
                if self._policies[name][0].state == LifecycleState.ACTIVE:
                    self._handle_fault_locked(name, "heartbeat_timeout")
                    results.append(self._display_name(name))
            return tuple(results)

    def report_fault(self, node_name, reason):
        if not isinstance(reason, str) or not reason:
            raise ValueError("reason must be a non-empty string")
        with self._lock:
            key = self._resolve_key(node_name)
            self._handle_fault_locked(key, reason)

    def _handle_fault_locked(self, node_name, reason):
        # A critical component failure invalidates the whole runtime, not only
        # its dependency subtree. Deactivate every node in reverse dependency
        # order so command-producing nodes stop before their dependencies.
        critical = self._policies[node_name][1].critical
        affected = set(self._policies) if critical else {node_name}
        changed = True
        while changed:
            changed = False
            for name, (_, policy) in self._policies.items():
                if name not in affected and affected.intersection(policy.dependencies):
                    affected.add(name)
                    changed = True
        order = self._ordered_names()
        for name in reversed(order):
            if name not in affected:
                continue
            node = self._policies[name][0]
            try:
                if node.state == LifecycleState.ACTIVE:
                    node.deactivate()
            except Exception as exc:
                self._faults.append((self.clock.now_ns(), "deactivation_failed", f"{name}: {exc}"))
        self._faults.append((self.clock.now_ns(), node_name, reason))
        self._record(
            "supervisor_fault",
            node_name,
            reason=reason,
            affected_nodes=len(affected),
            critical=critical,
        )
        if critical:
            # The complete runtime has been stopped; a later explicit start_all()
            # is the only supported way to bring the dependency graph back.
            self._started = False
        if self.fault_handler is not None:
            try:
                self.fault_handler(node_name, reason, tuple(name for name in reversed(order) if name in affected))
            except Exception as exc:
                self._faults.append((self.clock.now_ns(), "fault_handler_failed", str(exc)))

    def recover(self, node_name):
        with self._lock:
            node_key = self._resolve_key(node_name)
            node, policy = self._policies[node_key]
            if node.state != LifecycleState.INACTIVE:
                raise RuntimeError("only an inactive node can be manually reactivated")
            for dependency in policy.dependencies:
                if self._policies[dependency][0].state != LifecycleState.ACTIVE:
                    raise RuntimeError(f"dependency {dependency} is not active")
            node.activate()
            self._heartbeats[node_key] = self.clock.now_ns()
            self._record("supervisor_node_recovered", node_key)
            return node.state

    def stop_all(self):
        """Deactivate all managed nodes in reverse dependency order.

        Nodes remain INACTIVE so an operator can deliberately call start_all()
        again. Final resource destruction belongs to MiddlewareContext.shutdown().
        """
        with self._lock:
            order = self._ordered_names()
            stopped = []
            for name in reversed(order):
                node = self._policies[name][0]
                try:
                    if node.state == LifecycleState.ACTIVE:
                        node.deactivate()
                    if node.state == LifecycleState.INACTIVE:
                        stopped.append(name)
                except Exception as exc:
                    self._faults.append((self.clock.now_ns(), "shutdown_failed", f"{name}: {exc}"))
            self._started = False
            self._record("supervisor_stopped", details_count=len(stopped))
            return tuple(self._display_name(name) for name in stopped)

    def snapshot(self):
        with self._lock:
            return {
                "started": self._started,
                "nodes": {
                    name: {
                        "state": node.state.value,
                        "dependencies": policy.dependencies,
                        "heartbeat_ns": self._heartbeats[name],
                        "heartbeat_timeout_ns": policy.heartbeat_timeout_ns,
                        "critical": policy.critical,
                    }
                    for name, (node, policy) in self._policies.items()
                },
                "faults": tuple(self._faults),
            }
