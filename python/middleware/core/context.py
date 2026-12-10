"""Composition root for the complete in-process robot runtime."""
from ..communication import ActionRegistry, ServiceRegistry, TopicBus
from ..diagnostics import Metrics
from ..journal import EventJournal
from ..runtime import Executor
from ..schema import SchemaRegistry
from ..state import StateStore
from ..supervisor import RuntimeSupervisor
from ..tf import TransformBuffer
from .clock import SystemClock
from .node import Node
from .parameters import ParameterStore
from .registry import NodeRegistry


class MiddlewareContext:
    """Owns shared registries, diagnostics, supervision, and execution."""

    def __init__(self, clock=None, *, max_timers=128, journal_capacity=4096):
        self.clock = clock if clock is not None else SystemClock()
        if not callable(getattr(self.clock, "now_ns", None)):
            raise TypeError("clock must provide now_ns()")
        self.journal = EventJournal(self.clock, capacity=journal_capacity)
        self.bus = TopicBus(clock=self.clock)
        self.bus.journal = self.journal
        self.services = ServiceRegistry()
        self.actions = ActionRegistry(clock=self.clock)
        self.parameters = ParameterStore()
        self.nodes = NodeRegistry()
        self.metrics = Metrics()
        self.state = StateStore()
        self.schemas = SchemaRegistry()
        self.transforms = TransformBuffer()
        self.supervisor = RuntimeSupervisor(
            self.nodes, self.clock, fault_handler=self._record_runtime_fault
        )
        self.parameters.add_listener(self._record_parameter_update)
        self.executor = Executor(
            self.bus, action_registry=self.actions, max_timers=max_timers,
            supervisor=self.supervisor,
        )
        self.closed = False
        self.shutdown_errors = []

    def _record_parameter_update(self, version, snapshot):
        self.journal.record(
            "parameter_update",
            config_version=version,
            details={"parameter_count": len(snapshot)},
        )

    def _record_runtime_fault(self, node_name, reason, affected):
        self.journal.record(
            "runtime_fault",
            node=node_name,
            details={"reason": reason, "affected_nodes": len(affected)},
        )

    def create_node(
        self, name, *, namespace="/", remappings=None, dependencies=(),
        heartbeat_timeout_ns=None, critical=False,
    ):
        if self.closed:
            raise RuntimeError("Middleware context is closed")
        node = Node(name, self.bus, namespace=namespace, remappings=remappings)
        node.attach_communication(services=self.services, actions=self.actions)
        node.context = self
        node.parameters = self.parameters
        node.state_store = self.state
        node.metrics = self.metrics
        self.nodes.add(node)
        try:
            self.supervisor.register(
                node, dependencies=dependencies,
                heartbeat_timeout_ns=heartbeat_timeout_ns, critical=critical,
            )
        except Exception:
            self.nodes.remove(node)
            raise
        return node

    def start(self):
        if self.closed:
            raise RuntimeError("Middleware context is closed")
        started = self.supervisor.start_all()
        self.journal.record(
            "runtime_started",
            details={"node_count": len(started)},
        )
        return started

    def stop(self):
        stopped = self.supervisor.stop_all()
        self.journal.record(
            "runtime_stopped",
            details={"node_count": len(stopped)},
        )
        return stopped

    def graph(self):
        return {
            "nodes": self.nodes.snapshot(),
            "topics": self.bus.describe(),
            "services": self.services.describe(),
            "actions": self.actions.describe(),
            "schemas": self.schemas.describe(),
            "transforms": self.transforms.describe(),
            "supervisor": self.supervisor.snapshot(),
            "journal": {
                "retained_events": len(self.journal.snapshot()),
                "dropped_events": self.journal.dropped,
            },
        }

    def shutdown(self):
        if self.closed:
            return tuple(self.shutdown_errors)
        if self.supervisor.snapshot()["started"]:
            try:
                self.stop()
            except Exception as exc:
                self.shutdown_errors.append(
                    f"supervisor: {type(exc).__name__}: {exc}"
                )
        for node in reversed(self.nodes.nodes()):
            try:
                node.shutdown()
            except Exception as exc:
                self.shutdown_errors.append(
                    f"node {node.fully_qualified_name}: {type(exc).__name__}: {exc}"
                )
            finally:
                self.nodes.remove(node)
        self.actions.cancel_all()
        self.executor.close()
        self.closed = True
        return tuple(self.shutdown_errors)
