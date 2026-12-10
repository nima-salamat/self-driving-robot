"""Typed lane-perception observations published by the middleware."""
from collections.abc import Mapping
from dataclasses import dataclass, field
import math
from types import MappingProxyType

from .common import MessageHeader


_UNSUPPORTED = object()
_CORE_FIELDS = {
    "steering_angle", "error", "lane_type", "perception_valid",
    "crosswalk", "kp", "debug",
}


def _freeze(value):
    """Freeze bounded metadata; debug images and arrays stay out of topic messages."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else _UNSUPPORTED
    # Small NumPy arrays are used by the existing Race obstacle planner
    # (lane_segments_px). Preserve bounded numeric geometry as immutable
    # tuples, but never serialize arbitrary image/debug-sized arrays.
    array_size = getattr(value, "size", None)
    to_list = getattr(value, "tolist", None)
    if callable(to_list) and isinstance(array_size, int) and not isinstance(array_size, bool):
        if array_size > 4096:
            return _UNSUPPORTED
        try:
            return _freeze(to_list())
        except (TypeError, ValueError):
            return _UNSUPPORTED

    scalar_item = getattr(value, "item", None)
    if callable(scalar_item):
        try:
            return _freeze(scalar_item())
        except (TypeError, ValueError):
            return _UNSUPPORTED
    if isinstance(value, Mapping):
        frozen = {}
        for key, item in value.items():
            if not isinstance(key, str):
                continue
            frozen_item = _freeze(item)
            if frozen_item is not _UNSUPPORTED:
                frozen[key] = frozen_item
        return MappingProxyType(frozen)
    if isinstance(value, (list, tuple)):
        frozen_items = []
        for item in value:
            frozen_item = _freeze(item)
            if frozen_item is _UNSUPPORTED:
                return _UNSUPPORTED
            frozen_items.append(frozen_item)
        return tuple(frozen_items)
    return _UNSUPPORTED


def _thaw(value):
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return tuple(_thaw(item) for item in value)
    return value


@dataclass(frozen=True)
class LanePerception:
    """Control-relevant lane result plus immutable scalar metadata.

    Debug images and NumPy drawing arrays are excluded from this topic contract.
    The adapter keeps the legacy debug payload only until its control cycle
    consumes it.
    """

    header: MessageHeader
    steering_angle: float
    error: float
    lane_type: str
    perception_valid: bool
    crosswalk: bool = False
    kp: float = 0.0
    details: Mapping[str, object] = field(default_factory=dict, compare=False)

    def __post_init__(self):
        if not isinstance(self.header, MessageHeader):
            raise TypeError("header must be a MessageHeader")
        for name in ("steering_angle", "error", "kp"):
            value = getattr(self, name)
            scalar_item = getattr(value, "item", None)
            if callable(scalar_item):
                value = scalar_item()
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise TypeError(f"{name} must be a finite number")
            if not math.isfinite(float(value)):
                raise ValueError(f"{name} must be a finite number")
            object.__setattr__(self, name, float(value))
        if not isinstance(self.lane_type, str) or not self.lane_type:
            raise ValueError("lane_type must be a non-empty string")
        if not isinstance(self.perception_valid, bool):
            raise TypeError("perception_valid must be bool")
        if not isinstance(self.crosswalk, bool):
            raise TypeError("crosswalk must be bool")
        if not isinstance(self.details, Mapping):
            raise TypeError("details must be a mapping")
        frozen = {}
        for key, value in self.details.items():
            if not isinstance(key, str) or key in _CORE_FIELDS:
                continue
            item = _freeze(value)
            if item is not _UNSUPPORTED:
                frozen[key] = item
        object.__setattr__(self, "details", MappingProxyType(frozen))

    @classmethod
    def from_result(cls, header, result):
        if not isinstance(result, Mapping):
            raise TypeError("lane detector result must be a mapping")
        required = ("steering_angle", "error", "lane_type", "perception_valid")
        missing = [name for name in required if name not in result]
        if missing:
            raise ValueError(
                "lane detector result is missing required fields: "
                + ", ".join(missing)
            )
        crosswalk = result.get("crosswalk", False)
        if not isinstance(crosswalk, bool):
            crosswalk = bool(crosswalk)
        return cls(
            header=header,
            steering_angle=result["steering_angle"],
            error=result["error"],
            lane_type=result["lane_type"],
            perception_valid=bool(result["perception_valid"]),
            crosswalk=crosswalk,
            kp=result.get("kp", 0.0),
            details={
                key: value for key, value in result.items()
                if key not in _CORE_FIELDS
            },
        )

    def to_dict(self):
        """Return a fresh legacy-compatible dictionary without debug pixels."""
        result = {key: _thaw(value) for key, value in self.details.items()}
        result.update({
            "steering_angle": self.steering_angle,
            "error": self.error,
            "lane_type": self.lane_type,
            "perception_valid": self.perception_valid,
            "crosswalk": self.crosswalk,
            "kp": self.kp,
        })
        return result
