"""Read-only snapshots of existing robot state owners."""
from dataclasses import dataclass
import math

from .common import MessageHeader


@dataclass(frozen=True)
class OdometrySnapshot:
    header: MessageHeader
    valid: bool
    reason: str
    trajectory_available: bool
    signed_pulses: int | None
    travel_cm: float
    signed_distance_cm: float
    x_cm: float | None
    y_cm: float | None
    heading_rad: float | None
    sample_age_s: float | None
    sample_timestamp_ns: int | None = None

    def __post_init__(self):
        if not isinstance(self.header, MessageHeader):
            raise TypeError("header must be a MessageHeader")
        if not isinstance(self.valid, bool) or not isinstance(self.trajectory_available, bool):
            raise TypeError("valid and trajectory_available must be bool")
        if not isinstance(self.reason, str):
            raise TypeError("reason must be a string")
        if self.signed_pulses is not None and (
            isinstance(self.signed_pulses, bool) or not isinstance(self.signed_pulses, int)
        ):
            raise TypeError("signed_pulses must be an integer or None")
        if self.sample_timestamp_ns is not None and (
            isinstance(self.sample_timestamp_ns, bool)
            or not isinstance(self.sample_timestamp_ns, int)
            or self.sample_timestamp_ns < 0
        ):
            raise ValueError("sample_timestamp_ns must be a non-negative integer or None")
        for name in ("travel_cm", "signed_distance_cm", "x_cm", "y_cm", "heading_rad", "sample_age_s"):
            value = getattr(self, name)
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
            ):
                raise ValueError(f"{name} must be finite or None")


@dataclass(frozen=True)
class SafetyStatus:
    header: MessageHeader
    arduino_enabled: bool
    arduino_connected: bool
    actuator_ready: bool
    firmware_faults: tuple[str, ...]
    motion_inhibited: bool
    inhibit_reason: str | None
    stop_acknowledged: bool
    connection_generation: int

    def __post_init__(self):
        if not isinstance(self.header, MessageHeader):
            raise TypeError("header must be a MessageHeader")
        for name in ("arduino_enabled", "arduino_connected", "actuator_ready", "motion_inhibited", "stop_acknowledged"):
            if not isinstance(getattr(self, name), bool):
                raise TypeError(f"{name} must be bool")
        if not isinstance(self.firmware_faults, tuple) or any(not isinstance(item, str) for item in self.firmware_faults):
            raise TypeError("firmware_faults must be a tuple of strings")
        if self.inhibit_reason is not None and not isinstance(self.inhibit_reason, str):
            raise TypeError("inhibit_reason must be a string or None")
        if isinstance(self.connection_generation, bool) or not isinstance(self.connection_generation, int) or self.connection_generation < 0:
            raise ValueError("connection_generation must be a non-negative integer")
