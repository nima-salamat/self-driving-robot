"""Composition root for the complete process-local robot runtime."""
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
    """Owns shared middleware services and their deterministic shutdown order."""

    def __init__(self, clock=None, *, max_timers=128):
        self.clock = clock if clock is not None else SystemClock()
        if not callable(getattr(self.clock, "now_ns", None)):
            raise TypeError("clock must provide now_ns()")

        self.bus = TopicBus(clock=self.clock)
        self.services = ServiceRegistry()
        self.actions = ActionRegistry(clock=self.clock)
        self.parameters = ParameterStore()
        self.nodes = NodeRegistry()
        self.metrics = Metrics()
        self.state = StateStore()
        self.schemas = SchemaRegistry()
        self.transforms = TransformBuffer()
        self.journal = EventJournal(self.clock)
        self.supervisor = RuntimeSupervisor(self.nodes, self.clock)
        self.executor = Executor(
            self.bus, action_registry=self.actions, max_timers=max_timers
        )
        self.closed = False
        self.shutdown_errors = []

    def create_node(
        self,
        name,
        *,
        namespace="/",
        remappings=None,
        dependencies=(),
        heartbeat_timeout_ns=None,
        critical=False,
    ):
        if self.closed:
            raise RuntimeError("Middleware context is closed")

        node = Node(
            name,
            self.bus,
            namespace=namespace,
            remappings=remappings,
        )
        node.attach_communication(services=self.services, actions=self.actions)
        node.context = self
        node.parameters = self.parameters
        node.state_store = self.state
        node.metrics = self.metrics

        self.nodes.add(node)
        try:
            self.supervisor.register(
                node,
                dependencies=dependencies,
                heartbeat_timeout_ns=heartbeat_timeout_ns,
                critical=critical,
            )
        except Exception:
            self.nodes.remove(node)
            raise
        return node

    def graph(self):
        return {
            "nodes": self.nodes.snapshot(),
            "topics": self.bus.describe(),
            "services": self.services.describe(),
            "actions": self.actions.describe(),
            "parameter_version": self.parameters.version,
            "parameter_descriptors": dict(self.parameters.describe()),
            "metrics": self.metrics.snapshot(),
            "schemas": self.schemas.describe(),
            "transforms": self.transforms.describe(),
            "transform_frames": self.transforms.frames(),
            "frames": self.transforms.frames(),
            "supervisor": self.supervisor.snapshot(),
            "journal": self.journal.snapshot(limit=256),
            "journal_dropped": self.journal.dropped,
        }

    def shutdown(self):
        if self.closed:
            return tuple(self.shutdown_errors)

        if self.supervisor.snapshot()["started"]:
            try:
                self.supervisor.stop_all()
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

        try:
            self.actions.cancel_all()
        except Exception as exc:
            self.shutdown_errors.append(
                f"actions: {type(exc).__name__}: {exc}"
            )
        try:
            self.executor.close()
        except Exception as exc:
            self.shutdown_errors.append(
                f"executor: {type(exc).__name__}: {exc}"
            )
        self.closed = True
        return tuple(self.shutdown_errors)
