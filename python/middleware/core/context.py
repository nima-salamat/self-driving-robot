"""Composition root for a complete in-process middleware runtime."""
from ..communication import ActionRegistry, ServiceRegistry, TopicBus
from ..diagnostics import Metrics
from ..journal import EventJournal
from ..runtime import Executor
from ..schema import SchemaRegistry
from ..state import StateStore
from ..schema import SchemaRegistry
from ..tf import TransformBuffer
from ..supervisor import RuntimeSupervisor
from ..tf import TransformBuffer
from .clock import SystemClock
from .node import Node
from .parameters import ParameterStore
from .registry import NodeRegistry


class MiddlewareContext:
    """Owns shared registries and wires nodes, actions, and the executor."""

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
        self, name, *, dependencies=(), heartbeat_timeout_ns=None, critical=False,
    ):
        if self.closed:
            raise RuntimeError("Middleware context is closed")
        node = Node(name, self.bus, namespace=namespace)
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

    def graph(self):
        return {
            "nodes": self.nodes.snapshot(),
            "topics": self.bus.describe(),
            "services": self.services.describe(),
            "actions": self.actions.describe(),
            "schemas": self.schemas.describe(),
            "transform_frames": self.transforms.frames(),
            "schemas": self.schemas.describe(),
            "frames": self.transforms.frames(),
            "supervisor": self.supervisor.snapshot(),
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
                    f"node {node.name}: {type(exc).__name__}: {exc}"
                )
            finally:
                self.nodes.remove(node)
        self.actions.cancel_all()
        self.executor.close()
        self.closed = True
        return tuple(self.shutdown_errors)
