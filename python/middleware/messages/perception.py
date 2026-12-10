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
_BUDGET_EXHAUSTED = object()

# Match detector-message bounds so lane details cannot monopolize the control
# cycle while being copied into an immutable topic observation.
_MAX_METADATA_NODES = 16_384
_MAX_METADATA_DEPTH = 16
_MAX_METADATA_COLLECTION_ITEMS = 4_096
_MAX_METADATA_STRING_LENGTH = 4_096
_MAX_METADATA_KEY_LENGTH = 256
_MAX_METADATA_INTEGER_BITS = 256


def _freeze(value, budget=None, *, depth=0):
    """Freeze bounded metadata; keep pixels and oversized structures local."""
    if budget is None:
        budget = [_MAX_METADATA_NODES]
    if depth > _MAX_METADATA_DEPTH:
        return _UNSUPPORTED
    if budget[0] < 1:
        return _BUDGET_EXHAUSTED
    budget[0] -= 1

    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value if value.bit_length() <= _MAX_METADATA_INTEGER_BITS else _UNSUPPORTED
    if isinstance(value, str):
        return value if len(value) <= _MAX_METADATA_STRING_LENGTH else _UNSUPPORTED
    if isinstance(value, float):
        return value if math.isfinite(value) else _UNSUPPORTED

    array_size = getattr(value, "size", None)
    to_list = getattr(value, "tolist", None)
    if callable(to_list) and isinstance(array_size, int) and not isinstance(array_size, bool):
        if array_size < 0 or array_size > _MAX_METADATA_COLLECTION_ITEMS:
            return _UNSUPPORTED
        try:
            return _freeze(to_list(), budget, depth=depth + 1)
        except (TypeError, ValueError, OverflowError, RecursionError):
            return _UNSUPPORTED

    scalar_item = getattr(value, "item", None)
    if callable(scalar_item):
        try:
            return _freeze(scalar_item(), budget, depth=depth + 1)
        except (TypeError, ValueError, OverflowError, RecursionError):
            return _UNSUPPORTED

    if isinstance(value, Mapping):
        try:
            if len(value) > _MAX_METADATA_COLLECTION_ITEMS:
                return _UNSUPPORTED
            frozen = {}
            for key, item in value.items():
                if not isinstance(key, str):
                    continue
                if len(key) > _MAX_METADATA_KEY_LENGTH:
                    return _UNSUPPORTED
                if budget[0] < 1:
                    return _BUDGET_EXHAUSTED
                budget[0] -= 1
                frozen_item = _freeze(item, budget, depth=depth + 1)
                if frozen_item is _BUDGET_EXHAUSTED:
                    return _BUDGET_EXHAUSTED
                if frozen_item is not _UNSUPPORTED:
                    frozen[key] = frozen_item
            return MappingProxyType(frozen)
        except (TypeError, ValueError, OverflowError, RecursionError):
            return _UNSUPPORTED

    if isinstance(value, (list, tuple)):
        if len(value) > _MAX_METADATA_COLLECTION_ITEMS:
            return _UNSUPPORTED
        frozen_items = []
        for item in value:
            frozen_item = _freeze(item, budget, depth=depth + 1)
            if frozen_item is _UNSUPPORTED or frozen_item is _BUDGET_EXHAUSTED:
                return frozen_item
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
        if len(self.details) > _MAX_METADATA_COLLECTION_ITEMS:
            frozen = MappingProxyType({})
        else:
            filtered = {
                key: value for key, value in self.details.items()
                if isinstance(key, str) and key not in _CORE_FIELDS
            }
            candidate = _freeze(filtered)
            frozen = (
                candidate
                if isinstance(candidate, Mapping)
                else MappingProxyType({})
            )
        object.__setattr__(self, "details", frozen)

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
