"""Core runtime primitives with lazy context export."""
from .clock import Clock, ManualClock, SystemClock
from .node import LifecycleEvent, LifecycleState, Node
from .parameters import ParameterDescriptor, ParameterEvent, ParameterStore
from .registry import NodeRegistry

__all__ = [
    "Clock", "LifecycleEvent", "LifecycleState", "ManualClock", "MiddlewareContext", "Node",
    "NodeRegistry", "ParameterDescriptor", "ParameterEvent", "ParameterStore", "SystemClock",
]


def __getattr__(name):
    if name == "MiddlewareContext":
        from .context import MiddlewareContext
        return MiddlewareContext
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
