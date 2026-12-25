"""Composition root for the complete process-local robot runtime."""
from ..communication import ActionRegistry, ServiceRegistry, TopicBus
from ..diagnostics import Metrics, TraceRecorder
from ..journal import EventJournal
from ..messages.schemas import register_message_schemas
from ..runtime import Executor, ExecutorRunner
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

    def __init__(
        self, clock=None, *, max_timers=128, fault_history_limit=256,
        trace_mode="off", trace_capacity=2048,
    ):
        self.clock = clock if clock is not None else SystemClock()
        if not callable(getattr(self.clock, "now_ns", None)):
            raise TypeError("clock must provide now_ns()")

        self.journal = EventJournal(self.clock)
        self.schemas = SchemaRegistry()
        register_message_schemas(self.schemas)
        self.metrics = Metrics()
        self.trace = TraceRecorder(
            trace_mode, capacity=trace_capacity, clock=self.clock
        )
        self.bus = TopicBus(
            clock=self.clock, schema_registry=self.schemas, metrics=self.metrics
        )
        self.bus.journal = self.journal
        self.services = ServiceRegistry(clock=self.clock, metrics=self.metrics)
        self.actions = ActionRegistry(clock=self.clock, metrics=self.metrics)
        self.parameters = ParameterStore()
        self.nodes = NodeRegistry()
        self.state = StateStore()
        self.transforms = TransformBuffer()
        self.supervisor = RuntimeSupervisor(
            self.nodes,
            self.clock,
            fault_handler=self._record_runtime_fault,
            fault_history_limit=fault_history_limit,
        )
        self.supervisor.journal = self.journal
        self.parameters.add_listener(self._record_parameter_update)
        self.executor = Executor(
            self.bus, action_registry=self.actions, max_timers=max_timers,
            supervisor=self.supervisor,
            metrics=self.metrics,
        )
        self.runner = None
        self.closed = False
        self.shutdown_errors = []

    def _record_parameter_update(self, version, snapshot):
        self.journal.record(
            "parameters_changed",
            config_version=version,
            details={"parameter_count": len(snapshot)},
        )

    def _record_runtime_fault(self, node_name, reason, affected):
        self.journal.record(
            "runtime_fault",
            node=node_name,
            details={"reason": reason, "affected_nodes": len(affected)},
        )

    def start(self):
        if self.closed:
            raise RuntimeError("Middleware context is closed")
        started = self.supervisor.start_all()
        self.journal.record("runtime_started", details={"node_count": len(started)})
        return started

    def start_runner(self, **runner_options):
        """Start the single managed dispatcher after nodes are active."""
        if self.closed:
            raise RuntimeError("Middleware context is closed")
        if not self.supervisor.snapshot()["started"]:
            raise RuntimeError("Start the middleware context before its executor runner")
        if self.runner is None:
            self.runner = ExecutorRunner(
                self.executor, clock=self.clock, **runner_options
            )
        self.runner.start()
        return self.runner

    def stop(self):
        stopped = self.supervisor.stop_all()
        self.journal.record("runtime_stopped", details={"node_count": len(stopped)})
        return stopped

    def create_node(
        self,
        name,
        *,
        namespace="/",
        remappings=None,
        dependencies=(),
        heartbeat_timeout_ns=None,
        critical=False,
        node_class=Node,
        node_options=None,
    ):
        if self.closed:
            raise RuntimeError("Middleware context is closed")

        if not isinstance(node_class, type) or not issubclass(node_class, Node):
            raise TypeError("node_class must be a Node subclass")
        if node_options is None:
            node_options = {}
        if not isinstance(node_options, dict):
            raise TypeError("node_options must be a dictionary")
        reserved = {"namespace", "remappings"}
        if reserved.intersection(node_options):
            raise ValueError("node_options cannot override namespace or remappings")

        node = node_class(
            name,
            self.bus,
            namespace=namespace,
            remappings=remappings,
            **node_options,
        )
        node.attach_communication(services=self.services, actions=self.actions)
        node.context = self
        node.executor = self.executor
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
        state_version, state_values = self.state.snapshot()
        # The diagnostics graph exposes only the two middleware-owned world
        # snapshots. Arbitrary application state is deliberately not serialized.
        world_state_values = {
            key: state_values[key]
            for key in ("safety/status", "state/odometry")
            if key in state_values
        }
        return {
            "nodes": self.nodes.snapshot(),
            "topics": self.bus.describe(),
            "services": self.services.describe(),
            "actions": self.actions.describe(),
            "parameter_version": self.parameters.version,
            "parameter_descriptors": dict(self.parameters.describe()),
            "state": {
                "version": state_version,
                "key_count": len(state_values),
                "values": world_state_values,
            },
            "metrics": self.metrics.snapshot(),
            "trace": self.trace.snapshot(limit=32),
            "schemas": self.schemas.describe(),
            "transforms": self.transforms.describe(),
            "transform_frames": self.transforms.frames(),
            "frames": self.transforms.frames(),
            "supervisor": self.supervisor.snapshot(),
            "journal": self.journal.snapshot(limit=256),
            "journal_dropped": self.journal.dropped,
            "runner": self.runner.snapshot() if self.runner is not None else {
                "running": False, "thread_alive": False,
                "callback_executing": False, "dispatch_count": 0,
                "callback_count": 0, "dispatch_errors": 0,
                "last_dispatch_at_ns": None, "last_callback_at_ns": None,
                "last_error": None, "shutdown_timed_out": False,
                "last_idle_duration_ns": 0, "shutdown_errors": (),
            },
        }

    def shutdown(self):
        if self.closed:
            return tuple(self.shutdown_errors)

        if self.runner is not None:
            runner_errors = self.runner.stop()
            for error in runner_errors:
                if error not in self.shutdown_errors:
                    self.shutdown_errors.append(error)
            if self.runner.snapshot()["thread_alive"]:
                return tuple(self.shutdown_errors)

        if self.supervisor.snapshot()["started"]:
            try:
                self.supervisor.stop_all()
            except Exception as exc:
                self.shutdown_errors.append(
                    f"supervisor: {type(exc).__name__}: {exc}"
                )

        callbacks_still_active = []
        for node in reversed(self.nodes.nodes()):
            try:
                node.shutdown()
            except Exception as exc:
                self.shutdown_errors.append(
                    f"node {node.fully_qualified_name}: {type(exc).__name__}: {exc}"
                )

            # A Node may deliberately time out while user code is still inside
            # one of its callbacks. Keep that Node registered and do not close
            # shared registries or the Executor underneath the running code.
            gate = getattr(node, "_callback_gate", None)
            active_callbacks = getattr(gate, "in_flight", 0)
            if isinstance(active_callbacks, int) and active_callbacks > 0:
                callbacks_still_active.append((node, active_callbacks))
            else:
                self.nodes.remove(node)

        if callbacks_still_active:
            for node, active_callbacks in callbacks_still_active:
                message = (
                    f"shutdown deferred: {node.fully_qualified_name} still has "
                    f"{active_callbacks} callback(s) in flight; Executor and "
                    "shared middleware resources remain open"
                )
                if message not in self.shutdown_errors:
                    self.shutdown_errors.append(message)
            return tuple(self.shutdown_errors)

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
