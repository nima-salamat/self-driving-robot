"""Shared validation for absolute middleware endpoint names."""
import re

_ENDPOINT_RE = re.compile(
    r"^/(?:[A-Za-z_][A-Za-z0-9_]*)(?:/[A-Za-z_][A-Za-z0-9_]*)*$"
)


def validate_endpoint_name(name, *, kind="endpoint"):
    if not isinstance(name, str) or not _ENDPOINT_RE.fullmatch(name):
        raise ValueError(
            f"{kind} name must be an absolute normalized path "
            "(for example /system/status)"
        )
    return name
