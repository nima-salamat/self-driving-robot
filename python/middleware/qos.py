"""Backward-compatible imports for communication QoS profiles."""
from .communication.qos import (
    PERCEPTION_LATEST, SENSOR_LATEST, STATE_BOUNDED, OverflowPolicy, QoSProfile,
)

__all__ = [
    "OverflowPolicy", "QoSProfile", "SENSOR_LATEST", "PERCEPTION_LATEST",
    "STATE_BOUNDED",
]
