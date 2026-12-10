"""Bounded timestamped 3-D transform graph.

Transforms use the convention parent_frame <- child_frame. No extrapolation is
performed by default: a transform outside its sampled time range is unavailable.
"""
from collections import deque
from dataclasses import dataclass
import math
import re
import threading


_FRAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_./-]*$")


def _frame(value):
    if not isinstance(value, str) or not _FRAME_RE.fullmatch(value) or value.startswith("/") or value.endswith("/"):
        raise ValueError("frame names must be non-empty relative identifiers")
    return value


def _finite_vector(value, length, label):
    try:
        result = tuple(float(part) for part in value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} must contain {length} finite numbers") from None
    if len(result) != length or any(not math.isfinite(part) for part in result):
        raise ValueError(f"{label} must contain {length} finite numbers")
    return result


def _normalize_quaternion(value):
    q = _finite_vector(value, 4, "rotation_xyzw")
    norm = math.sqrt(sum(part * part for part in q))
    if norm < 1e-12:
        raise ValueError("rotation quaternion must have non-zero length")
    return tuple(part / norm for part in q)


def _qmul(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    )


def _rotate(q, vector):
    pure = (vector[0], vector[1], vector[2], 0.0)
    conjugate = (-q[0], -q[1], -q[2], q[3])
    return _qmul(_qmul(q, pure), conjugate)[:3]


def _slerp(a, b, ratio):
    dot = sum(x * y for x, y in zip(a, b))
    if dot < 0.0:
        b = tuple(-part for part in b)
        dot = -dot
    dot = max(-1.0, min(1.0, dot))
    if dot > 0.9995:
        return _normalize_quaternion(tuple(x + ratio * (y - x) for x, y in zip(a, b)))
    angle = math.acos(dot)
    scale = math.sin(angle)
    left = math.sin((1.0 - ratio) * angle) / scale
    right = math.sin(ratio * angle) / scale
    return _normalize_quaternion(tuple(left * x + right * y for x, y in zip(a, b)))


@dataclass(frozen=True)
class Transform3D:
    translation: tuple = (0.0, 0.0, 0.0)
    rotation_xyzw: tuple = (0.0, 0.0, 0.0, 1.0)

    def __post_init__(self):
        object.__setattr__(self, "translation", _finite_vector(self.translation, 3, "translation"))
        object.__setattr__(self, "rotation_xyzw", _normalize_quaternion(self.rotation_xyzw))

    def compose(self, other):
        """Return self(target<-middle) composed with other(middle<-source)."""
        rotated = _rotate(self.rotation_xyzw, other.translation)
        translation = tuple(a + b for a, b in zip(self.translation, rotated))
        return Transform3D(translation, _qmul(self.rotation_xyzw, other.rotation_xyzw))

    def inverse(self):
        q = self.rotation_xyzw
        inverse_q = (-q[0], -q[1], -q[2], q[3])
        inverse_t = _rotate(inverse_q, tuple(-part for part in self.translation))
        return Transform3D(inverse_t, inverse_q)


@dataclass(frozen=True)
class TransformStamped:
    parent_frame: str
    child_frame: str
    timestamp_ns: int
    transform: Transform3D
    static: bool = False


class TransformBuffer:
    """Thread-safe transform tree with bounded histories and interpolation."""

    def __init__(
        self, *, cache_time_ns=10_000_000_000, max_samples_per_edge=256,
        max_interpolation_gap_ns=500_000_000, max_extrapolation_ns=0,
    ):
        for name, value, minimum in (
            ("cache_time_ns", cache_time_ns, 1),
            ("max_samples_per_edge", max_samples_per_edge, 2),
            ("max_interpolation_gap_ns", max_interpolation_gap_ns, 0),
            ("max_extrapolation_ns", max_extrapolation_ns, 0),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
                raise ValueError(f"{name} must be an integer >= {minimum}")
        self.cache_time_ns = cache_time_ns
        self.max_samples_per_edge = max_samples_per_edge
        self.max_interpolation_gap_ns = max_interpolation_gap_ns
        self.max_extrapolation_ns = max_extrapolation_ns
        self._lock = threading.RLock()
        self._static = {}
        self._dynamic = {}

    def set_transform(
        self, parent_frame, child_frame, timestamp_ns, translation=(0, 0, 0),
        rotation_xyzw=(0, 0, 0, 1), *, static=False,
    ):
        parent = _frame(parent_frame)
        child = _frame(child_frame)
        if parent == child:
            raise ValueError("parent and child frames must differ")
        if not isinstance(static, bool):
            raise TypeError("static must be bool")
        if isinstance(timestamp_ns, bool) or not isinstance(timestamp_ns, int) or timestamp_ns < 0:
            raise ValueError("timestamp_ns must be a non-negative integer")
        stamped = TransformStamped(
            parent, child, timestamp_ns,
            Transform3D(translation, rotation_xyzw), static,
        )
        key = (parent, child)
        with self._lock:
            if static:
                if key in self._dynamic:
                    raise ValueError("cannot replace a dynamic edge with a static transform")
                self._static[key] = stamped
                return stamped
            if key in self._static:
                raise ValueError("cannot replace a static edge with a dynamic transform")
            history = self._dynamic.setdefault(key, deque())
            if history and timestamp_ns <= history[-1].timestamp_ns:
                raise ValueError("dynamic transform timestamps must be strictly increasing")
            history.append(stamped)
            cutoff = timestamp_ns - self.cache_time_ns
            while len(history) > 1 and history[1].timestamp_ns < cutoff:
                history.popleft()
            while len(history) > self.max_samples_per_edge:
                history.popleft()
        return stamped

    def _sample(self, key, timestamp_ns):
        if key in self._static:
            return self._static[key].transform
        history = self._dynamic.get(key)
        if not history:
            return None
        if timestamp_ns is None:
            return history[-1].transform
        if timestamp_ns < history[0].timestamp_ns:
            if history[0].timestamp_ns - timestamp_ns <= self.max_extrapolation_ns:
                return history[0].transform
            return None
        if timestamp_ns > history[-1].timestamp_ns:
            if timestamp_ns - history[-1].timestamp_ns <= self.max_extrapolation_ns:
                return history[-1].transform
            return None
        previous = None
        for current in history:
            if current.timestamp_ns == timestamp_ns:
                return current.transform
            if current.timestamp_ns > timestamp_ns:
                if previous is None:
                    return None
                gap = current.timestamp_ns - previous.timestamp_ns
                if gap > self.max_interpolation_gap_ns:
                    return None
                ratio = (timestamp_ns - previous.timestamp_ns) / gap
                translation = tuple(
                    a + ratio * (b - a)
                    for a, b in zip(previous.transform.translation, current.transform.translation)
                )
                rotation = _slerp(
                    previous.transform.rotation_xyzw, current.transform.rotation_xyzw, ratio
                )
                return Transform3D(translation, rotation)
            previous = current
        return None

    def lookup(self, target_frame, source_frame, timestamp_ns=None):
        """Return target_frame <- source_frame at timestamp_ns."""
        target = _frame(target_frame)
        source = _frame(source_frame)
        if timestamp_ns is not None and (
            isinstance(timestamp_ns, bool) or not isinstance(timestamp_ns, int) or timestamp_ns < 0
        ):
            raise ValueError("timestamp_ns must be a non-negative integer or None")
        if target == source:
            return Transform3D()
        with self._lock:
            edges = {}
            for key in set(self._static) | set(self._dynamic):
                sample = self._sample(key, timestamp_ns)
                if sample is not None:
                    parent, child = key
                    edges.setdefault(child, []).append((parent, sample))
                    edges.setdefault(parent, []).append((child, sample.inverse()))
            pending = [(source, Transform3D())]
            visited = {source}
            while pending:
                frame, source_to_frame = pending.pop(0)
                for neighbor, neighbor_from_frame in edges.get(frame, ()):
                    if neighbor in visited:
                        continue
                    neighbor_from_source = neighbor_from_frame.compose(source_to_frame)
                    if neighbor == target:
                        return neighbor_from_source
                    visited.add(neighbor)
                    pending.append((neighbor, neighbor_from_source))
        raise LookupError(f"No transform from {source!r} to {target!r} at requested time")

    def frames(self):
        with self._lock:
            return tuple(sorted({frame for pair in (*self._static.keys(), *self._dynamic.keys()) for frame in pair}))

    def clear_dynamic(self):
        with self._lock:
            count = sum(len(history) for history in self._dynamic.values())
            self._dynamic.clear()
            return count
