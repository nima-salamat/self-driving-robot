"""Bounded event metadata journal for diagnosis and deterministic replay indexes.

Payload blobs (especially camera frames) are intentionally not retained here.
"""
from collections import deque
from dataclasses import dataclass
import math
import re
import threading


_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.:/-]{1,160}$")


def _token(value, name, *, optional=False):
    if optional and value == "":
        return value
    if not isinstance(value, str) or not _TOKEN_RE.fullmatch(value):
        raise ValueError(f"{name} must be a non-empty bounded identifier")
    return value


@dataclass(frozen=True)
class JournalEvent:
    sequence: int
    timestamp_ns: int
    event_type: str
    node: str = ""
    topic: str = ""
    schema: str = ""
    schema_version: str = ""
    source_sequence: int | None = None
    config_version: int | str | None = None
    trace_id: str = ""
    details: tuple = ()


class EventJournal:
    """Thread-safe ring journal containing metadata only, never message payloads."""

    def __init__(self, clock, *, capacity=4096, max_details=16):
        if not callable(getattr(clock, "now_ns", None)):
            raise TypeError("clock must provide now_ns()")
        for name, value in (("capacity", capacity), ("max_details", max_details)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        self.clock = clock
        self.capacity = capacity
        self.max_details = max_details
        self._lock = threading.Lock()
        self._events = deque(maxlen=capacity)
        self._next_sequence = 1
        self._dropped = 0

    @property
    def dropped(self):
        with self._lock:
            return self._dropped

    def record(
        self, event_type, *, timestamp_ns=None, node="", topic="", schema="",
        schema_version="", source_sequence=None, config_version=None,
        trace_id="", details=None,
    ):
        event_type = _token(event_type, "event_type")
        for value, name in ((node, "node"), (topic, "topic"), (schema, "schema"),
                            (schema_version, "schema_version"), (trace_id, "trace_id")):
            if value:
                _token(value, name)
        if timestamp_ns is None:
            timestamp_ns = self.clock.now_ns()
        if isinstance(timestamp_ns, bool) or not isinstance(timestamp_ns, int) or timestamp_ns < 0:
            raise ValueError("timestamp_ns must be a non-negative integer")
        if source_sequence is not None and (
            isinstance(source_sequence, bool) or not isinstance(source_sequence, int) or source_sequence < 0
        ):
            raise ValueError("source_sequence must be a non-negative integer or None")
        if config_version is not None and (
            isinstance(config_version, bool) or not isinstance(config_version, (int, str))
        ):
            raise TypeError("config_version must be an integer, string, or None")
        if details is None:
            details = ()
        if isinstance(details, dict):
            details = tuple(sorted(details.items()))
        else:
            details = tuple(details)
        if len(details) > self.max_details:
            raise ValueError("too many event detail fields")
        safe_details = []
        for item in details:
            if not isinstance(item, tuple) or len(item) != 2 or not isinstance(item[0], str):
                raise TypeError("details must contain (string, value) pairs")
            value = item[1]
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError("event detail floats must be finite")
            if not isinstance(value, (str, int, float, bool, type(None))):
                raise TypeError("event details must be scalar metadata; payloads are forbidden")
            safe_details.append((item[0], value))
        with self._lock:
            if len(self._events) == self.capacity:
                self._dropped += 1
            event = JournalEvent(
                self._next_sequence, timestamp_ns, event_type, node, topic, schema,
                schema_version, source_sequence, config_version, trace_id,
                tuple(safe_details),
            )
            self._next_sequence += 1
            self._events.append(event)
            return event

    @property
    def latest_sequence(self):
        """Highest event sequence allocated so far, including dropped-old entries."""
        with self._lock:
            return self._next_sequence - 1

    def tail(self, *, limit=64):
        """Return the newest bounded metadata events for live diagnostics."""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer")
        with self._lock:
            return tuple(list(self._events)[-limit:])

    def snapshot(self, *, after_sequence=0, limit=None):
        if isinstance(after_sequence, bool) or not isinstance(after_sequence, int) or after_sequence < 0:
            raise ValueError("after_sequence must be a non-negative integer")
        if limit is not None and (
            isinstance(limit, bool) or not isinstance(limit, int) or limit < 1
        ):
            raise ValueError("limit must be a positive integer or None")
        with self._lock:
            events = tuple(event for event in self._events if event.sequence > after_sequence)
        return events if limit is None else events[:limit]

    def clear(self):
        with self._lock:
            count = len(self._events)
            self._events.clear()
            return count
