"""Encoder-pulse-bounded recovery after lane loss in physical City/Race modes.

Pulse count is the primary completion condition. Time bounds are independent
fail-safe limits for a stalled, disconnected, or otherwise untrustworthy encoder.
"""

import math
import time


class PulseLaneLossRecovery:
    IDLE = "IDLE"
    ACTIVE = "ACTIVE"
    COMPLETE = "COMPLETE"
    FAILED = "FAILED"
    HARD_CODE = "HARD_CODE"

    MAX_SAMPLE_AGE_S = 0.5
    MAX_COUNTER_DELTA_PER_SAMPLE = 10000
    MAX_STEERING_MISMATCH_DEG = 5.0

    def __init__(self, config):
        self.config = config
        self.reset()

    def reset(self):
        self.state = self.IDLE
        self.reason = "not recovering"
        self.started_at = None
        self.last_progress_at = None
        self.last_sample_at = None
        self.epoch = None
        self.baseline_pulses = None
        self.last_pulses = None
        self.progress_pulses = 0
        self.target_pulses = 0
        self.speed_pwm = 0
        self.steering_angle = None
        self.no_progress_timeout_s = 0.0
        self.max_duration_s = 0.0

    @staticmethod
    def _finite_number(value):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        value = float(value)
        return value if math.isfinite(value) else None

    def _fail(self, reason, state=None):
        self.state = self.FAILED if state is None else state
        self.reason = str(reason)
        return self.state

    def _read_sample(self, sample, now):
        if not isinstance(sample, dict):
            return None, "fresh Arduino encoder telemetry is unavailable"
        if (
            sample.get("doing_hardcode") is True
            or sample.get("pulse_motion_owned") is True
        ):
            return None, "firmware pulse motion owns the actuators"
        if (
            sample.get("extended") is not True
            or sample.get("valid") is not True
            or sample.get("telemetry_version") != 2
            or not isinstance(sample.get("pulse_motion_owned"), bool)
            or not isinstance(sample.get("doing_hardcode"), bool)
        ):
            return None, "ODOM2 encoder and motion-ownership telemetry is unavailable or invalid"

        pulses = sample.get("signed_pulses")
        epoch = sample.get("epoch")
        received_at = self._finite_number(sample.get("received_at"))
        servo = self._finite_number(sample.get("servo"))
        if isinstance(pulses, bool) or not isinstance(pulses, int):
            return None, "encoder pulse counter is malformed"
        if isinstance(epoch, bool) or not isinstance(epoch, int):
            return None, "encoder epoch is missing or malformed"
        if received_at is None or servo is None:
            return None, "encoder timestamp or servo telemetry is malformed"
        age = now - received_at
        if age < 0.0 or age > self.MAX_SAMPLE_AGE_S:
            return None, "encoder telemetry is stale"
        if not 0.0 <= servo <= 180.0:
            return None, "Arduino-reported steering angle is outside 0..180 degrees"
        return {
            "pulses": pulses,
            "epoch": epoch,
            "received_at": received_at,
            "servo": servo,
        }, None

    def start(self, sample, *, last_acknowledged_angle, now=None):
        """Start from a fresh counter baseline; never count prior route pulses."""
        self.reset()
        now = time.monotonic() if now is None else float(now)

        angle = self._finite_number(last_acknowledged_angle)
        if angle is None:
            return self._fail("there is no previously acknowledged steering angle")

        parsed, error = self._read_sample(sample, now)
        if parsed is None:
            if isinstance(sample, dict) and (
                sample.get("doing_hardcode") is True
                or sample.get("pulse_motion_owned") is True
            ):
                return self._fail(error, self.HARD_CODE)
            return self._fail(error)

        if abs(parsed["servo"] - angle) > self.MAX_STEERING_MISMATCH_DEG:
            return self._fail(
                "Arduino steering telemetry does not match the last acknowledged angle"
            )

        try:
            target = self.config.LANE_LOSS_RECOVERY_PULSES
            speed = self.config.LANE_LOSS_RECOVERY_SPEED
            normal_speed = self.config.SPEED
            no_progress = float(self.config.LANE_LOSS_RECOVERY_NO_PROGRESS_TIMEOUT_S)
            max_duration = float(self.config.LANE_LOSS_RECOVERY_MAX_DURATION_S)
        except (AttributeError, TypeError, ValueError, OverflowError):
            return self._fail("lane-loss pulse recovery settings are incomplete")

        if isinstance(target, bool) or not isinstance(target, int) or not 1 <= target <= 10000:
            return self._fail("lane-loss recovery pulse target must be an integer from 1 to 10000")
        if isinstance(speed, bool) or not isinstance(speed, int) or not 1 <= speed <= 255:
            return self._fail("lane-loss recovery PWM must be an integer from 1 to 255")
        if (
            isinstance(normal_speed, bool)
            or not isinstance(normal_speed, int)
            or normal_speed <= 0
            or speed > normal_speed
        ):
            return self._fail(
                "lane-loss recovery PWM must be positive and no greater than the configured forward SPEED"
            )
        if (
            not math.isfinite(no_progress)
            or not math.isfinite(max_duration)
            or not 0.5 <= no_progress <= 20.0
            or not 1.0 <= max_duration <= 120.0
            or no_progress >= max_duration
        ):
            return self._fail(
                "lane-loss recovery watchdog settings are invalid "
                "(no-progress timeout must be below the maximum duration)"
            )

        self.state = self.ACTIVE
        self.reason = "holding the last acknowledged steering angle until the pulse target is reached"
        self.started_at = now
        self.last_progress_at = now
        self.last_sample_at = parsed["received_at"]
        self.epoch = parsed["epoch"]
        self.baseline_pulses = parsed["pulses"]
        self.last_pulses = parsed["pulses"]
        self.progress_pulses = 0
        self.target_pulses = target
        self.speed_pwm = speed
        self.steering_angle = int(round(angle))
        self.no_progress_timeout_s = no_progress
        self.max_duration_s = max_duration
        return self.state

    def update(self, sample, now=None):
        """Observe a fresh ODOM1 counter and advance or fail the recovery."""
        if self.state != self.ACTIVE:
            return self.state
        now = time.monotonic() if now is None else float(now)

        if now - self.started_at >= self.max_duration_s:
            return self._fail("maximum lane-loss recovery duration exceeded")

        parsed, error = self._read_sample(sample, now)
        if parsed is None:
            if isinstance(sample, dict) and (
                sample.get("doing_hardcode") is True
                or sample.get("pulse_motion_owned") is True
            ):
                return self._fail(error, self.HARD_CODE)
            if (
                self.last_sample_at is None
                or now - self.last_sample_at > self.MAX_SAMPLE_AGE_S
            ):
                return self._fail(error)
        else:
            if parsed["epoch"] != self.epoch:
                return self._fail("Arduino encoder epoch changed during lane-loss recovery")
            if parsed["received_at"] > self.last_sample_at:
                delta = parsed["pulses"] - self.last_pulses
                if delta < 0:
                    return self._fail(
                        "encoder pulses moved in the opposite direction during forward recovery"
                    )
                if delta > self.MAX_COUNTER_DELTA_PER_SAMPLE:
                    return self._fail("implausible encoder pulse jump during recovery")
                if delta > 0:
                    self.progress_pulses += delta
                    self.last_progress_at = now
                self.last_pulses = parsed["pulses"]
                self.last_sample_at = parsed["received_at"]

        if self.progress_pulses >= self.target_pulses:
            self.state = self.COMPLETE
            self.reason = "encoder pulse target reached"
            return self.state

        if now - self.last_progress_at >= self.no_progress_timeout_s:
            return self._fail("encoder made no forward pulse progress before the watchdog expired")

        return self.state

    @property
    def remaining_pulses(self):
        return max(0, self.target_pulses - self.progress_pulses)
