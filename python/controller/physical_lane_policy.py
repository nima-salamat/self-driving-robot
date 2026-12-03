"""Physical-mode frame freshness and lane-degradation speed policy."""

import math
import time


class PhysicalLanePolicy:
    def __init__(self, config):
        self.config = config
        self.last_token = None
        self.last_good_at = None
        self.loss_started_at = None
        self.speed_limit = 0
        self.state = "SAFE_STOP"

    def reset(self):
        self.last_good_at = None
        self.loss_started_at = None
        self.speed_limit = 0
        self.state = "SAFE_STOP"

    def evaluate(self, result, camera, control, configured_speed):
        now = time.monotonic()
        frame_at = getattr(camera, "last_capture_at", None)
        max_age = float(getattr(self.config, "LANE_FRAME_MAX_AGE", 0.25))
        if (not getattr(camera, "last_capture_valid", False)
                or not isinstance(frame_at, (int, float))
                or not math.isfinite(frame_at)
                or frame_at > now or now - frame_at > max_age):
            self.reset()
            return 0, "SAFE_STOP", "invalid or stale camera frame"

        token = getattr(camera, "frame_sequence", frame_at)
        distinct = token != self.last_token
        self.last_token = token
        lane_type = result.get("lane_type")
        observed = result.get("observed_lane_boundaries")
        if observed is None:
            observed = 2 if lane_type == "both" else 1 if lane_type in ("only_left", "only_right") else 0
        quality = result.get("perception_quality")
        quality_ok = quality is None or (
            isinstance(quality, (int, float)) and math.isfinite(quality) and quality >= 0.3
        )
        tracker = result.get("line_tracking") or {}
        reacquiring = bool(tracker.get("pair_reacquire_required")) or tracker.get("state") in {
            "LOST", "REACQUIRING", "REACQUIRING_PAIR"
        }
        valid = bool(result.get("perception_valid")) and quality_ok and observed > 0
        maximum = abs(int(configured_speed))
        if valid:
            if distinct:
                self.last_good_at = now
            self.loss_started_at = None
            if observed >= 2 and not reacquiring:
                state, target = "FULL_LANE", maximum
            else:
                state = "SINGLE_BOUNDARY"
                target = int(maximum * float(getattr(self.config, "LANE_SINGLE_SPEED_FACTOR", 0.5)))
        elif lane_type == "none" and self.last_good_at is not None and getattr(control, "last_angle", None) is not None:
            if self.loss_started_at is None:
                self.loss_started_at = now
            limit = float(getattr(self.config, "LANE_LOSS_MAX_SECONDS", 0.2))
            if now - self.loss_started_at <= limit and now - self.last_good_at <= max_age:
                state = "SHORT_TEMPORARY_LOSS"
                target = int(maximum * float(getattr(self.config, "LANE_LOSS_SPEED_FACTOR", 0.25)))
            else:
                self.reset()
                return 0, "SAFE_STOP", "lane loss exceeded safe interval"
        else:
            self.reset()
            return 0, "SAFE_STOP", "lane geometry unavailable or untrusted"

        if target < self.speed_limit:
            self.speed_limit = target
        elif distinct:
            self.speed_limit = min(target, self.speed_limit + int(getattr(self.config, "LANE_RECOVERY_SPEED_STEP", 10)))
        self.state = state
        return self.speed_limit, state, "fresh lane observation"


def apply_physical_lane_policy(robot, config, result, configured_speed):
    policy = getattr(robot, "_physical_lane_policy", None)
    if policy is None:
        policy = robot._physical_lane_policy = PhysicalLanePolicy(config)
    limit, state, reason = policy.evaluate(result, robot.camera, robot.control, configured_speed)
    config.physical_lane_health = {"state": state, "speed_limit": limit, "reason": reason}
    return limit, state


def stop_for_actuator_failure(robot, config, actuator):
    if getattr(robot.control, "without_arduino", False):
        return
    config.RUN_LVL = "STOP"
    robot._set_mode_runtime_fault(
        "actuator_command", True, f"{actuator} command was not acknowledged; motion inhibited."
    )
    robot.control.set_motion_inhibited(True, reason="actuator_command")
    robot.control.stop(reason="actuator_command")
