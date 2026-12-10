"""Name validation and ROS 2-style node namespace resolution."""
import re

_ENDPOINT_RE = re.compile(
    r"^/(?:[A-Za-z_][A-Za-z0-9_]*)(?:/[A-Za-z_][A-Za-z0-9_]*)*$"
)
_NODE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def validate_endpoint_name(name, *, kind="endpoint"):
    if not isinstance(name, str) or not _ENDPOINT_RE.fullmatch(name):
        raise ValueError(
            f"{kind} name must be an absolute normalized path "
            "(for example /system/status)"
        )
    return name


def normalize_namespace(namespace):
    if not isinstance(namespace, str):
        raise TypeError("namespace must be a string")
    if namespace in ("", "/"):
        return "/"
    parts = namespace.strip("/").split("/")
    if any(not _NODE_RE.fullmatch(part) for part in parts):
        raise ValueError("namespace must contain normalized identifier segments")
    return "/" + "/".join(parts)


def resolve_name(name, node_name, namespace="/"):
    """Resolve absolute, relative and private endpoint names to an FQN."""
    if not isinstance(node_name, str) or not _NODE_RE.fullmatch(node_name):
        raise ValueError("node_name must be a simple identifier")
    namespace = normalize_namespace(namespace)
    if not isinstance(name, str) or not name:
        raise ValueError("endpoint name must be a non-empty string")
    if name.startswith("~/"):
        base = "" if namespace == "/" else namespace
        resolved = f"{base}/{node_name}/{name[2:]}"
    elif name.startswith("/"):
        resolved = name
    else:
        base = "" if namespace == "/" else namespace
        resolved = f"{base}/{name}"
    return validate_endpoint_name(resolved)
