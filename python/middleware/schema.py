"""Explicit message contracts and schema-version compatibility.

The registry deliberately avoids guessing compatibility from Python annotations.
A consumer must opt in to each producer schema version it accepts.
"""
from collections.abc import Mapping
from dataclasses import dataclass
import re
import threading


_VERSION_RE = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
_SCHEMA_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$")


def _version(value):
    if isinstance(value, str):
        match = _VERSION_RE.fullmatch(value)
        if match is None:
            raise ValueError("schema version must use MAJOR.MINOR format")
        return int(match.group(1)), int(match.group(2))
    if (
        not isinstance(value, tuple) or len(value) != 2
        or any(isinstance(part, bool) or not isinstance(part, int) or part < 0 for part in value)
    ):
        raise ValueError("schema version must be a (major, minor) tuple or MAJOR.MINOR string")
    return value


@dataclass(frozen=True)
class MessageSchema:
    name: str
    version: tuple
    message_type: type
    fields: tuple = ()
    units: str = ""
    frame_semantics: str = ""
    compatible_versions: tuple = ()

    def __post_init__(self):
        if not isinstance(self.name, str) or not _SCHEMA_RE.fullmatch(self.name):
            raise ValueError("schema name must be a dotted lowercase identifier")
        object.__setattr__(self, "version", _version(self.version))
        if not isinstance(self.message_type, type):
            raise TypeError("message_type must be a type")
        if not isinstance(self.fields, tuple) or any(not isinstance(x, str) or not x for x in self.fields):
            raise TypeError("fields must be a tuple of non-empty strings")
        if len(set(self.fields)) != len(self.fields):
            raise ValueError("schema fields must be unique")
        if not isinstance(self.units, str) or not isinstance(self.frame_semantics, str):
            raise TypeError("units and frame_semantics must be strings")
        compatible = tuple(_version(item) for item in self.compatible_versions)
        if len(set(compatible)) != len(compatible):
            raise ValueError("compatible_versions must be unique")
        object.__setattr__(self, "compatible_versions", compatible)

    @property
    def version_string(self):
        return f"{self.version[0]}.{self.version[1]}"


class SchemaRegistry:
    """Thread-safe registry keyed by stable schema name and explicit version."""

    def __init__(self, *, max_schemas=512):
        if isinstance(max_schemas, bool) or not isinstance(max_schemas, int) or max_schemas < 1:
            raise ValueError("max_schemas must be a positive integer")
        self._lock = threading.RLock()
        self._max_schemas = max_schemas
        self._schemas = {}

    def register(
        self, name, version, message_type, *, fields=(), units="",
        frame_semantics="", compatible_versions=(),
    ):
        if isinstance(fields, str) or not isinstance(fields, (tuple, list)):
            raise TypeError("fields must be a tuple or list of field names")
        if isinstance(compatible_versions, str) or not isinstance(compatible_versions, (tuple, list)):
            raise TypeError("compatible_versions must be a tuple or list of versions")
        schema = MessageSchema(
            name, _version(version), message_type, tuple(fields), units,
            frame_semantics, tuple(compatible_versions),
        )
        key = (schema.name, schema.version)
        with self._lock:
            existing = self._schemas.get(key)
            if existing is not None:
                if existing != schema:
                    raise ValueError(f"Conflicting schema registration: {name}@{schema.version_string}")
                return existing
            if len(self._schemas) >= self._max_schemas:
                raise RuntimeError("Maximum number of message schemas reached")
            self._schemas[key] = schema
        return schema

    def get(self, name, version):
        key = (name, _version(version))
        with self._lock:
            try:
                return self._schemas[key]
            except KeyError:
                raise LookupError(f"Unknown message schema: {name}@{key[1][0]}.{key[1][1]}") from None

    def accepts(self, consumer_name, consumer_version, producer_name, producer_version):
        consumer = self.get(consumer_name, consumer_version)
        producer = self.get(producer_name, producer_version)
        if consumer.name != producer.name or consumer.message_type is not producer.message_type:
            return False
        return producer.version == consumer.version or producer.version in consumer.compatible_versions

    def validate(self, name, version, message):
        schema = self.get(name, version)
        if not isinstance(message, schema.message_type):
            raise TypeError(
                f"{name}@{schema.version_string} expects {schema.message_type.__name__}, "
                f"got {type(message).__name__}"
            )
        if schema.fields:
            if isinstance(message, Mapping):
                missing = [field for field in schema.fields if field not in message]
            else:
                missing = [field for field in schema.fields if not hasattr(message, field)]
            if missing:
                raise TypeError(
                    f"{name}@{schema.version_string} is missing required fields: "
                    + ", ".join(missing)
                )
        return message

    def describe(self):
        with self._lock:
            return tuple(
                {
                    "name": item.name,
                    "version": item.version_string,
                    "type": item.message_type.__name__,
                    "fields": item.fields,
                    "units": item.units,
                    "frame_semantics": item.frame_semantics,
                    "compatible_versions": tuple(
                        f"{major}.{minor}" for major, minor in item.compatible_versions
                    ),
                }
                for _, item in sorted(self._schemas.items())
            )
