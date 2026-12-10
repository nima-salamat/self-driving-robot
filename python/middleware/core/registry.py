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
            key = getattr(node, "fully_qualified_name", node.name)
            if key in self._nodes and self._nodes[key] is not node:
                raise ValueError(f"Duplicate node name: {key}")
            self._nodes[key] = node

    def remove(self, node):
        with self._lock:
            key = getattr(node, "fully_qualified_name", node.name)
            if self._nodes.get(key) is node:
                del self._nodes[key]

    def get(self, name):
        with self._lock:
            exact = self._nodes.get(name)
            if exact is not None:
                return exact
            matches = [node for node in self._nodes.values() if node.name == name]
            return matches[0] if len(matches) == 1 else None

    def nodes(self):
        with self._lock:
            return tuple(self._nodes.values())

    def snapshot(self):
        with self._lock:
            return tuple({
                "name": node.name,
                "namespace": getattr(node, "namespace", "/"),
                "fully_qualified_name": getattr(node, "fully_qualified_name", node.name),
                "state": node.state.value,
                "publishers": tuple(pub.topic for pub in node.publishers),
                "subscriptions": tuple(sub.topic for sub in node.subscriptions),
                "services": tuple(getattr(node, "service_names", ())),
                "actions": tuple(getattr(node, "action_names", ())),
            } for node in self._nodes.values())
