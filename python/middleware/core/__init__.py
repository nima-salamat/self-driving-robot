"""Core runtime primitives with lazy context export."""
from .clock import Clock, ManualClock, SystemClock
from .node import LifecycleState, Node
from .parameters import ParameterStore
from .registry import NodeRegistry

__all__ = [
    "Clock", "LifecycleState", "ManualClock", "MiddlewareContext", "Node",
    "NodeRegistry", "ParameterStore", "SystemClock",
]


def __getattr__(name):
    if name == "MiddlewareContext":
        from .context import MiddlewareContext
        return MiddlewareContext
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
