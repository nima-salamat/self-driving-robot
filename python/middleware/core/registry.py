"""Runtime node registry and graph snapshots."""
import threading


class NodeRegistry:
    def __init__(self):
        self._lock = threading.RLock()
        self._nodes = {}

    def add(self, node):
        if not isinstance(getattr(node, "name", None), str) or not node.name:
            raise TypeError("node must expose a non-empty string name")
        if not hasattr(node, "state") or not hasattr(node, "publishers") or not hasattr(node, "subscriptions"):
            raise TypeError("node does not implement the lifecycle resource contract")
        with self._lock:
            if node.name in self._nodes and self._nodes[node.name] is not node:
                raise ValueError(f"Duplicate node name: {node.name}")
            self._nodes[node.name] = node

    def remove(self, node):
        with self._lock:
            if self._nodes.get(node.name) is node:
                del self._nodes[node.name]

    def get(self, name):
        with self._lock:
            return self._nodes.get(name)

    def nodes(self):
        with self._lock:
            return tuple(self._nodes.values())

    def snapshot(self):
        with self._lock:
            return tuple({
                "name": node.name,
                "state": node.state.value,
                "publishers": tuple(pub.topic for pub in node.publishers),
                "subscriptions": tuple(sub.topic for sub in node.subscriptions),
                "services": tuple(getattr(node, "service_names", ())),
                "actions": tuple(getattr(node, "action_names", ())),
            } for node in self._nodes.values())
