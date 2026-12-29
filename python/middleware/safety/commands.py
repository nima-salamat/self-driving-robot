"""Fail-closed, side-effect-free motion-command validation.

This module is a validation boundary, not a motor driver. The caller must
provide hardware-derived physical limits and a fresh safety-state snapshot.
A successful result only means the command passed this gate; it does not
replace an MCU watchdog, interlock, E-stop, or hardware command limiter.
"""
from dataclasses import dataclass
import math
import threading

from ..messages import MotionCommand


def _finite_number(name, value):
    try:
        finite = (
            not isinstance(value, bool)
            and isinstance(value, (int, float))
            and math.isfinite(value)
        )
    except (OverflowError, TypeError, ValueError):
        finite = False
    if not finite:
        raise ValueError(f"{name} must be a finite number")


@dataclass(frozen=True)
class MotionCommandLimits:
    """Explicit physical/configuration limits; values use project-defined units."""

    steering_min: float
    steering_max: float
    target_speed_min: float
    target_speed_max: float
    brake_min: float
    brake_max: float
    stop_target_speed: float
    minimum_stop_brake: float
    max_validity_ns: int
    max_source_age_ns: int
    max_safety_state_age_ns: int

    def __post_init__(self):
        for name in (
            "steering_min", "steering_max",
            "target_speed_min", "target_speed_max",
            "brake_min", "brake_max",
            "stop_target_speed", "minimum_stop_brake",
        ):
            _finite_number(name, getattr(self, name))
        for low_name, high_name in (
            ("steering_min", "steering_max"),
            ("target_speed_min", "target_speed_max"),
            ("brake_min", "brake_max"),
        ):
            if getattr(self, low_name) > getattr(self, high_name):
                raise ValueError(f"{low_name} cannot exceed {high_name}")
        if not self.target_speed_min <= self.stop_target_speed <= self.target_speed_max:
            raise ValueError("stop_target_speed must be within target speed limits")
        if not self.brake_min <= self.minimum_stop_brake <= self.brake_max:
            raise ValueError("minimum_stop_brake must be within brake limits")
        for name in (
            "max_validity_ns", "max_source_age_ns", "max_safety_state_age_ns"
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")


@dataclass(frozen=True)
class CommandSafetyState:
    """Snapshot of the safety interlocks at the command acceptance boundary."""

    mode: str
    timestamp_ns: int
    valid_until_ns: int
    armed: bool
    motion_inhibited: bool = False
    emergency_stop_latched: bool = False
    actuator_ready: bool = False

    def __post_init__(self):
        if self.mode not in ("physical", "simulation"):
            raise ValueError("mode must be 'physical' or 'simulation'")
        for name in ("timestamp_ns", "valid_until_ns"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if self.valid_until_ns <= self.timestamp_ns:
            raise ValueError("valid_until_ns must be later than timestamp_ns")
        for name in (
            "armed", "motion_inhibited", "emergency_stop_latched", "actuator_ready"
        ):
            if not isinstance(getattr(self, name), bool):
                raise TypeError(f"{name} must be bool")


@dataclass(frozen=True)
class CommandValidationResult:
    accepted: bool
    reason: str
    is_stop: bool
    sequence: int | None = None


class MotionCommandValidator:
    """Validate freshness, authority, mode, ranges, sequence and safety latches.

    Source epochs are installed explicitly after the caller has established the
    producer's current generation (for example after a reconnect/handshake).
    A new epoch resets that source's sequence window; old epochs are rejected.
    """

    def __init__(
        self,
        limits: MotionCommandLimits,
        *,
        allowed_sources,
        mode="physical",
    ):
        if not isinstance(limits, MotionCommandLimits):
            raise TypeError("limits must be MotionCommandLimits")
        if mode not in ("physical", "simulation"):
            raise ValueError("mode must be 'physical' or 'simulation'")
        if isinstance(allowed_sources, str):
            raise TypeError("allowed_sources must be a sequence, not a string")
        try:
            sources = tuple(allowed_sources)
        except TypeError:
            raise TypeError("allowed_sources must be an iterable of source names") from None
        if not sources or len(sources) > 64:
            raise ValueError("allowed_sources must contain between 1 and 64 sources")
        if any(not isinstance(source, str) or not source for source in sources):
            raise ValueError("allowed_sources must contain non-empty strings")
        if len(set(sources)) != len(sources):
            raise ValueError("allowed_sources must be unique")

        self.limits = limits
        self.allowed_sources = frozenset(sources)
        self.mode = mode
        self._lock = threading.RLock()
        self._source_epochs = {}
        self._last_sequences = {source: -1 for source in sources}

    def register_source_epoch(self, source, epoch):
        """Install a producer generation after an explicit trusted handshake."""
        if source not in self.allowed_sources:
            raise ValueError(f"source is not allowlisted: {source!r}")
        if not isinstance(epoch, str) or not epoch:
            raise ValueError("epoch must be a non-empty string")
        with self._lock:
            if self._source_epochs.get(source) == epoch:
                return False
            self._source_epochs[source] = epoch
            self._last_sequences[source] = -1
            return True

    @staticmethod
    def _reject(reason, command=None):
        sequence = None
        is_stop = False
        if isinstance(command, MotionCommand):
            sequence = command.header.sequence
            is_stop = command.is_stop
        return CommandValidationResult(False, reason, is_stop, sequence)

    def validate(self, command, state, *, now_ns):
        """Return a structured decision and consume sequence only on acceptance."""
        if not isinstance(command, MotionCommand):
            raise TypeError("command must be a MotionCommand")
        if not isinstance(state, CommandSafetyState):
            raise TypeError("state must be a CommandSafetyState")
        if isinstance(now_ns, bool) or not isinstance(now_ns, int) or now_ns < 0:
            raise ValueError("now_ns must be a non-negative integer")

        limits = self.limits
        if state.timestamp_ns > now_ns:
            return self._reject("safety_state_from_future", command)
        if now_ns >= state.valid_until_ns:
            return self._reject("safety_state_expired", command)
        if now_ns - state.timestamp_ns > limits.max_safety_state_age_ns:
            return self._reject("safety_state_stale", command)

        header = command.header
        if header.valid is not True:
            return self._reject("invalid_header", command)
        if header.timestamp_ns > now_ns:
            return self._reject("future_timestamp", command)
        source_age = now_ns - header.timestamp_ns
        if source_age > limits.max_source_age_ns:
            return self._reject("source_stale", command)
        if now_ns >= command.valid_until_ns:
            return self._reject("command_expired", command)
        if command.valid_until_ns - header.timestamp_ns > limits.max_validity_ns:
            return self._reject("validity_window_too_long", command)

        source = header.source_node
        if source not in self.allowed_sources:
            return self._reject("source_not_allowlisted", command)
        if not header.source_epoch:
            return self._reject("source_epoch_missing", command)
        with self._lock:
            expected_epoch = self._source_epochs.get(source)
            if expected_epoch is None:
                return self._reject("source_epoch_not_registered", command)
            if header.source_epoch != expected_epoch:
                return self._reject("source_epoch_mismatch", command)
            if header.sequence <= self._last_sequences[source]:
                return self._reject("sequence_replay_or_out_of_order", command)

            if state.mode != self.mode:
                return self._reject("runtime_mode_mismatch", command)
            if not state.actuator_ready:
                return self._reject("actuator_not_ready", command)

            if not limits.steering_min <= command.steering <= limits.steering_max:
                return self._reject("steering_out_of_range", command)
            if not limits.target_speed_min <= command.target_speed <= limits.target_speed_max:
                return self._reject("target_speed_out_of_range", command)
            if not limits.brake_min <= command.brake <= limits.brake_max:
                return self._reject("brake_out_of_range", command)

            if command.is_stop:
                if command.target_speed != limits.stop_target_speed:
                    return self._reject("stop_speed_must_be_zero", command)
                if command.brake < limits.minimum_stop_brake:
                    return self._reject("stop_brake_below_safe_minimum", command)
            elif (
                state.emergency_stop_latched
                or state.motion_inhibited
                or not state.armed
            ):
                return self._reject("motion_inhibited", command)

            self._last_sequences[source] = header.sequence

        return CommandValidationResult(
            True,
            "safe_stop_accepted" if command.is_stop else "accepted",
            command.is_stop,
            header.sequence,
        )
