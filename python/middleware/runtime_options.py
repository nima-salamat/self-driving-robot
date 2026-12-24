"""Validated runtime profiles for the process-local robot middleware.

Profiles select orchestration/diagnostics behavior only. They never change the
controller, actuator, firmware watchdog, or serial ownership boundary.
"""
from dataclasses import dataclass
import math


_PROFILE_DEFAULTS = {
    "balanced": {
        "executor": "cooperative",
        "trace": "off",
        "trace_capacity": 1024,
    },
    "low-latency": {
        # This is an event-wakeup mode over the same cooperative dispatcher;
        # it is not a new preemptive or multi-threaded executor.
        "executor": "event-wakeup",
        "trace": "off",
        "trace_capacity": 1024,
    },
    "diagnostic": {
        "executor": "cooperative",
        "trace": "detailed",
        "trace_capacity": 4096,
    },
}


@dataclass(frozen=True)
class MiddlewareRuntimeOptions:
    enabled: bool = True
    profile: str = "balanced"
    executor: str = "cooperative"
    trace_mode: str = "off"
    trace_capacity: int = 1024
    trace_path: str | None = None
    max_frame_age_ns: int = 250_000_000
    max_queue_age_ns: int = 100_000_000
    request_timeout_s: float = 2.0
    telemetry_enabled: bool = True

    def __post_init__(self):
        if not isinstance(self.enabled, bool):
            raise TypeError("enabled must be bool")
        if self.profile not in _PROFILE_DEFAULTS:
            raise ValueError(f"unsupported middleware profile: {self.profile}")
        if self.executor not in ("cooperative", "event-wakeup"):
            raise ValueError("executor must be 'cooperative' or 'event-wakeup'")
        if self.trace_mode not in ("off", "summary", "detailed"):
            raise ValueError("trace_mode must be off, summary, or detailed")
        if (
            isinstance(self.trace_capacity, bool)
            or not isinstance(self.trace_capacity, int)
            or not 1 <= self.trace_capacity <= 100_000
        ):
            raise ValueError("trace_capacity must be between 1 and 100000")
        for name in ("max_frame_age_ns", "max_queue_age_ns"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if (
            isinstance(self.request_timeout_s, bool)
            or not isinstance(self.request_timeout_s, (int, float))
            or not math.isfinite(float(self.request_timeout_s))
            or self.request_timeout_s <= 0
            or self.request_timeout_s > 30
        ):
            raise ValueError("request_timeout_s must be finite and between 0 and 30 seconds")
        if self.trace_path is not None and (
            not isinstance(self.trace_path, str) or not self.trace_path.strip()
        ):
            raise ValueError("trace_path must be a non-empty path or None")
        if self.trace_path is not None and self.trace_mode == "off":
            raise ValueError("trace_path requires trace_mode summary or detailed")
        if not isinstance(self.telemetry_enabled, bool):
            raise TypeError("telemetry_enabled must be bool")

    @classmethod
    def from_config(cls, config=None, *, overrides=None):
        """Resolve one immutable option set from mode config and CLI overrides."""
        if config is None:
            config = object()
        if overrides is None:
            overrides = {}
        if not isinstance(overrides, dict):
            raise TypeError("overrides must be a dictionary")

        profile = overrides.get(
            "profile", getattr(config, "MIDDLEWARE_PROFILE", "balanced")
        )
        if profile not in _PROFILE_DEFAULTS:
            raise ValueError(
                "MIDDLEWARE_PROFILE must be one of: "
                + ", ".join(sorted(_PROFILE_DEFAULTS))
            )
        defaults = _PROFILE_DEFAULTS[profile]

        def selected(name, attribute, default):
            value = overrides.get(name)
            if value is None:
                value = getattr(config, attribute, default)
            return value

        executor = selected("executor", "MIDDLEWARE_EXECUTOR", defaults["executor"])
        trace_mode = selected("trace_mode", "MIDDLEWARE_TRACE", defaults["trace"])
        trace_capacity = selected(
            "trace_capacity", "MIDDLEWARE_TRACE_CAPACITY", defaults["trace_capacity"]
        )
        max_frame_age_ms = selected(
            "max_frame_age_ms", "MIDDLEWARE_MAX_FRAME_AGE_MS", 250.0
        )
        max_queue_age_ms = selected(
            "max_queue_age_ms", "MIDDLEWARE_MAX_QUEUE_AGE_MS", 100.0
        )
        request_timeout_ms = selected(
            "request_timeout_ms",
            "MIDDLEWARE_REQUEST_TIMEOUT_MS",
            None,
        )
        request_timeout_s = selected(
            "request_timeout_s", "MIDDLEWARE_REQUEST_TIMEOUT_S", 2.0
        )
        if request_timeout_ms is not None:
            request_timeout_s = float(request_timeout_ms) / 1000.0

        try:
            max_frame_age_ns = int(float(max_frame_age_ms) * 1_000_000)
            max_queue_age_ns = int(float(max_queue_age_ms) * 1_000_000)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("middleware frame/queue ages must be finite milliseconds") from None

        if (
            not math.isfinite(float(max_frame_age_ms))
            or not math.isfinite(float(max_queue_age_ms))
        ):
            raise ValueError("middleware frame/queue ages must be finite milliseconds")

        return cls(
            enabled=selected("enabled", "MIDDLEWARE_ENABLED", True),
            profile=profile,
            executor=executor,
            trace_mode=trace_mode,
            trace_capacity=trace_capacity,
            trace_path=selected("trace_path", "MIDDLEWARE_TRACE_FILE", None),
            max_frame_age_ns=max_frame_age_ns,
            max_queue_age_ns=max_queue_age_ns,
            request_timeout_s=float(request_timeout_s),
            telemetry_enabled=selected(
                "telemetry_enabled", "MIDDLEWARE_TELEMETRY_ENABLED", True
            ),
        )

    def snapshot(self):
        return {
            "enabled": self.enabled,
            "profile": self.profile,
            "executor": self.executor,
            "trace_mode": self.trace_mode,
            "trace_capacity": self.trace_capacity,
            "trace_path": self.trace_path,
            "max_frame_age_ns": self.max_frame_age_ns,
            "max_queue_age_ns": self.max_queue_age_ns,
            "request_timeout_s": self.request_timeout_s,
            "telemetry_enabled": self.telemetry_enabled,
            "dispatch_model": "single-owner cooperative callbacks",
        }
