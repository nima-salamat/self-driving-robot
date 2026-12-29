"""Typed detector request and result contracts for physical perception nodes."""
from collections.abc import Mapping
from dataclasses import dataclass, field
import math
from types import MappingProxyType

from .common import MessageHeader


_UNSUPPORTED = object()
_BUDGET_EXHAUSTED = object()

# Metadata travels through request/result topics, so bound both total work and
# individual containers. Image arrays have their own stricter element-count cap.
_MAX_METADATA_NODES = 16_384
_MAX_METADATA_DEPTH = 16
_MAX_METADATA_COLLECTION_ITEMS = 4_096
_MAX_METADATA_STRING_LENGTH = 4_096
_MAX_METADATA_KEY_LENGTH = 256
_MAX_METADATA_INTEGER_BITS = 256


def freeze_metadata(value):
    """Freeze bounded metadata; reject image payloads and unbounded structures."""
    frozen = _freeze_metadata(value, [_MAX_METADATA_NODES], depth=0)
    return _UNSUPPORTED if frozen is _BUDGET_EXHAUSTED else frozen


def _freeze_metadata(value, budget, *, depth):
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

    size = getattr(value, "size", None)
    to_list = getattr(value, "tolist", None)
    if callable(to_list) and isinstance(size, int) and not isinstance(size, bool):
        if size < 0 or size > _MAX_METADATA_COLLECTION_ITEMS:
            return _UNSUPPORTED
        try:
            return _freeze_metadata(to_list(), budget, depth=depth + 1)
        except (TypeError, ValueError, OverflowError, RecursionError):
            return _UNSUPPORTED

    item = getattr(value, "item", None)
    if callable(item):
        try:
            return _freeze_metadata(item(), budget, depth=depth + 1)
        except (TypeError, ValueError, OverflowError, RecursionError):
            return _UNSUPPORTED

    if isinstance(value, Mapping):
        try:
            if len(value) > _MAX_METADATA_COLLECTION_ITEMS:
                return _UNSUPPORTED
            frozen = {}
            for key, entry in value.items():
                if not isinstance(key, str):
                    continue
                if len(key) > _MAX_METADATA_KEY_LENGTH:
                    return _UNSUPPORTED
                if budget[0] < 1:
                    return _BUDGET_EXHAUSTED
                budget[0] -= 1  # Mapping keys are part of the serialized contract.
                candidate = _freeze_metadata(entry, budget, depth=depth + 1)
                if candidate is _BUDGET_EXHAUSTED:
                    return _BUDGET_EXHAUSTED
                if candidate is not _UNSUPPORTED:
                    # Preserve the legacy contract: unsupported mapping values
                    # (for example debug arrays) are omitted, not transported.
                    frozen[key] = candidate
            return MappingProxyType(frozen)
        except (TypeError, ValueError, OverflowError, RecursionError):
            return _UNSUPPORTED

    if isinstance(value, (list, tuple)):
        if len(value) > _MAX_METADATA_COLLECTION_ITEMS:
            return _UNSUPPORTED
        result = []
        for entry in value:
            candidate = _freeze_metadata(entry, budget, depth=depth + 1)
            if candidate is _UNSUPPORTED or candidate is _BUDGET_EXHAUSTED:
                return candidate
            result.append(candidate)
        return tuple(result)
    return _UNSUPPORTED


def thaw_metadata(value):
    if isinstance(value, Mapping):
        return {key: thaw_metadata(entry) for key, entry in value.items()}
    if isinstance(value, tuple):
        return tuple(thaw_metadata(entry) for entry in value)
    return value


@dataclass(frozen=True)
class ImageDetectionRequest:
    """One synchronous image detector request; pixels remain process-local."""
    header: MessageHeader
    detector: str
    frame: object = field(repr=False, compare=False)
    debug_frame: object = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        if not isinstance(self.header, MessageHeader):
            raise TypeError("header must be a MessageHeader")
        if not isinstance(self.detector, str) or not self.detector:
            raise ValueError("detector must be a non-empty string")
        if self.frame is None:
            raise ValueError("frame cannot be None")


@dataclass(frozen=True)
class AprilTagObservation:
    header: MessageHeader
    tag_count: int
    tags: tuple = ()
    largest_tag: Mapping | None = None
    coordinate: tuple | None = None

    def __post_init__(self):
        if not isinstance(self.header, MessageHeader):
            raise TypeError("header must be a MessageHeader")
        if isinstance(self.tag_count, bool) or not isinstance(self.tag_count, int) or self.tag_count < 0:
            raise ValueError("tag_count must be a non-negative integer")
        frozen_tags = freeze_metadata(self.tags)
        frozen_largest = freeze_metadata(self.largest_tag)
        frozen_coordinate = freeze_metadata(self.coordinate)
        if frozen_tags is _UNSUPPORTED or not isinstance(frozen_tags, tuple):
            raise ValueError("tags must contain bounded serializable metadata")
        if frozen_largest is not None and not isinstance(frozen_largest, Mapping):
            raise ValueError("largest_tag must be a mapping or None")
        if frozen_coordinate is not None and not isinstance(frozen_coordinate, tuple):
            raise ValueError("coordinate must be a sequence or None")
        object.__setattr__(self, "tags", frozen_tags)
        object.__setattr__(self, "largest_tag", frozen_largest)
        object.__setattr__(self, "coordinate", frozen_coordinate)

    def to_legacy(self):
        tags = [thaw_metadata(tag) for tag in self.tags]
        largest = thaw_metadata(self.largest_tag) if self.largest_tag is not None else None
        coordinate = thaw_metadata(self.coordinate) if self.coordinate is not None else None
        return tags, largest, coordinate


@dataclass(frozen=True)
class TrafficLightObservation:
    header: MessageHeader
    color: str | None
    detections: tuple = ()
    roi: tuple | None = None

    def __post_init__(self):
        if not isinstance(self.header, MessageHeader):
            raise TypeError("header must be a MessageHeader")
        if self.color not in (None, "RED", "GREEN"):
            raise ValueError("traffic-light color must be RED, GREEN or None")
        detections = freeze_metadata(self.detections)
        roi = freeze_metadata(self.roi)
        if detections is _UNSUPPORTED or not isinstance(detections, tuple):
            raise ValueError("detections must be bounded metadata")
        if roi is not None and not isinstance(roi, tuple):
            raise ValueError("roi must be a tuple or None")
        object.__setattr__(self, "detections", detections)
        object.__setattr__(self, "roi", roi)


@dataclass(frozen=True)
class ObjectDetectionObservation:
    header: MessageHeader
    detected: bool
    orange_percent: float
    component: Mapping | None = None

    def __post_init__(self):
        if not isinstance(self.header, MessageHeader):
            raise TypeError("header must be a MessageHeader")
        if not isinstance(self.detected, bool):
            raise TypeError("detected must be bool")
        if isinstance(self.orange_percent, bool) or not isinstance(self.orange_percent, (int, float)):
            raise TypeError("orange_percent must be a finite number")
        if not math.isfinite(float(self.orange_percent)) or not 0 <= self.orange_percent <= 100:
            raise ValueError("orange_percent must be between 0 and 100")
        component = freeze_metadata(self.component)
        if component is not None and not isinstance(component, Mapping):
            raise ValueError("component must be a mapping or None")
        object.__setattr__(self, "orange_percent", float(self.orange_percent))
        object.__setattr__(self, "component", component)

    def to_component(self):
        if self.component is None:
            return None
        component = thaw_metadata(self.component)
        # The legacy Race planner updates these ROI-local coordinates in place
        # when translating them into full-frame pixel space.
        for key in ("bbox_px", "centroid_px"):
            value = component.get(key)
            if isinstance(value, tuple):
                component[key] = list(value)
        return component


@dataclass(frozen=True)
class SignDetectionCommand:
    header: MessageHeader
    operation: str
    frame: object = field(default=None, repr=False, compare=False)
    debug_frame: object = field(default=None, repr=False, compare=False)
    confidence_threshold: float | None = None
    target_sign_types: tuple | None = None
    frame_captured_at: float | None = None
    max_age_s: float | None = None
    svm_rejection_threshold: float | None = None

    def __post_init__(self):
        if not isinstance(self.header, MessageHeader):
            raise TypeError("header must be a MessageHeader")
        if self.operation not in {
            "submit", "poll", "pause", "resume", "pause_requests", "resume_requests"
        }:
            raise ValueError("unsupported sign-detector operation")
        if self.operation == "submit" and self.frame is None:
            raise ValueError("submit command requires a frame")
        for name in (
            "confidence_threshold", "svm_rejection_threshold",
            "frame_captured_at", "max_age_s",
        ):
            value = getattr(self, name)
            if value is not None:
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                    raise ValueError(f"{name} must be a finite number or None")
        if self.max_age_s is not None and self.max_age_s < 0:
            raise ValueError("max_age_s cannot be negative")
        if (
            self.svm_rejection_threshold is not None
            and not 0.25 <= float(self.svm_rejection_threshold) <= 2.0
        ):
            raise ValueError("svm_rejection_threshold must be between 0.25 and 2.0")
        if self.target_sign_types is not None:
            object.__setattr__(self, "target_sign_types", tuple(self.target_sign_types))


@dataclass(frozen=True)
class SignDetectionObservation:
    header: MessageHeader
    request_id: int
    result: Mapping
    submitted_at: float
    completed_at: float
    frame_captured_at: float

    def __post_init__(self):
        if not isinstance(self.header, MessageHeader):
            raise TypeError("header must be a MessageHeader")
        if isinstance(self.request_id, bool) or not isinstance(self.request_id, int) or self.request_id < 1:
            raise ValueError("request_id must be a positive integer")
        result = freeze_metadata(self.result)
        if not isinstance(result, Mapping):
            raise ValueError("sign result must be bounded metadata")
        for name in ("submitted_at", "completed_at", "frame_captured_at"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                raise ValueError(f"{name} must be a finite timestamp")
        if self.completed_at < self.submitted_at:
            raise ValueError("completed_at cannot precede submitted_at")
        object.__setattr__(self, "result", result)

    def to_result(self):
        return thaw_metadata(self.result)
