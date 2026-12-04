"""Physical-mode frame freshness and lane-degradation speed policy."""

import math
import time


class PhysicalLanePolicy:
    """Bound speed using fresh, observed lane geometry in physical modes."""

    def __init__(self, config):
        self.config = config
        self.last_token = None
        self.last_good_at = None
        self.loss_started_at = None
        self.speed_limit = 0
        self.state = "SAFE_STOP"

    @staticmethod
    def _bounded_float(value, default, minimum, maximum):
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return default
        if not math.isfinite(number):
            return default
        return max(minimum, min(maximum, number))

    def reset(self):
        self.last_token = None
        self.last_good_at = None
        self.loss_started_at = None
        self.speed_limit = 0
        self.state = "SAFE_STOP"

    def evaluate(self, result, camera, control, configured_speed):
        now = time.monotonic()
        if not isinstance(result, dict) or camera is None:
            self.reset()
            return 0, "SAFE_STOP", "perception result or camera is unavailable"

        max_age = self._bounded_float(
            getattr(self.config, "LANE_FRAME_MAX_AGE", 0.25), 0.25, 0.05, 1.0
        )
        frame_at = getattr(camera, "last_capture_at", None)
        if (
            not getattr(camera, "last_capture_valid", False)
            or isinstance(frame_at, bool)
            or not isinstance(frame_at, (int, float))
            or not math.isfinite(float(frame_at))
            or frame_at > now
            or now - frame_at > max_age
        ):
            self.reset()
            return 0, "SAFE_STOP", "camera frame is invalid or stale"

        try:
            maximum = abs(int(configured_speed))
        except (TypeError, ValueError, OverflowError):
            self.reset()
            return 0, "SAFE_STOP", "configured speed is invalid"
        if maximum < 1 or maximum > 255:
            self.reset()
            return 0, "SAFE_STOP", "configured speed is outside the actuator range"

        token = getattr(camera, "frame_sequence", frame_at)
        if token is None:
            token = frame_at
        distinct = token != self.last_token
        self.last_token = token

        lane_type = str(result.get("lane_type", "none")).strip().lower()
        observed = result.get("observed_lane_boundaries")
        if observed is None:
            observed = 2 if lane_type == "both" else 1 if lane_type in {
                "only_left", "only_right"
            } else 0
        if isinstance(observed, bool):
            self.reset()
            return 0, "SAFE_STOP", "observed lane-boundary count is invalid"
        try:
            observed_number = float(observed)
        except (TypeError, ValueError, OverflowError):
            self.reset()
            return 0, "SAFE_STOP", "observed lane-boundary count is invalid"
        if (
            not math.isfinite(observed_number)
            or not observed_number.is_integer()
            or not 0 <= observed_number <= 2
        ):
            self.reset()
            return 0, "SAFE_STOP", "observed lane-boundary count is invalid"
        observed = int(observed_number)

        quality = result.get("perception_quality")
        if quality is None:
            quality_ok = True
        elif isinstance(quality, bool) or not isinstance(quality, (int, float)):
            quality_ok = False
        else:
            quality_ok = math.isfinite(float(quality)) and 0.3 <= float(quality) <= 1.0

        tracker = result.get("line_tracking")
        if tracker is None:
            tracker = {}
        if not isinstance(tracker, dict):
            self.reset()
            return 0, "SAFE_STOP", "lane tracker metadata is invalid"
        tracker_state = str(tracker.get("state", "")).strip().upper()
        reacquiring = bool(tracker.get("pair_reacquire_required")) or tracker_state in {
            "LOST", "REACQUIRING", "REACQUIRING_PAIR", "PAIR_REACQUIRE"
        }

        valid = (
            bool(result.get("perception_valid"))
            and quality_ok
            and observed > 0
            and lane_type in {"both", "only_left", "only_right"}
        )
        if valid:
            if distinct:
                self.last_good_at = now
            self.loss_started_at = None
            if observed >= 2 and lane_type == "both" and not reacquiring:
                state = "FULL_LANE"
                target = maximum
                reason = "two fresh observed lane boundaries"
            else:
                state = "SINGLE_BOUNDARY"
                factor = self._bounded_float(
                    getattr(self.config, "LANE_SINGLE_SPEED_FACTOR", 0.5),
                    0.5, 0.0, 1.0,
                )
                target = int(maximum * factor)
                reason = "one observed boundary or lane pair reacquisition"
        elif (
            lane_type == "none"
            and self.last_good_at is not None
            and getattr(control, "last_angle", None) is not None
        ):
            if self.loss_started_at is None:
                self.loss_started_at = now
            loss_limit = self._bounded_float(
                getattr(self.config, "LANE_LOSS_MAX_SECONDS", 0.2),
                0.2, 0.0, 1.0,
            )
            if (
                now - self.loss_started_at <= loss_limit
                and now - self.last_good_at <= max_age
            ):
                state = "SHORT_TEMPORARY_LOSS"
                factor = self._bounded_float(
                    getattr(self.config, "LANE_LOSS_SPEED_FACTOR", 0.25),
                    0.25, 0.0, 1.0,
                )
                target = int(maximum * factor)
                reason = "brief lane dropout; retaining acknowledged steering at reduced speed"
            else:
                self.reset()
                return 0, "SAFE_STOP", "lane loss exceeded its bounded recovery interval"
        else:
            self.reset()
            return 0, "SAFE_STOP", "lane geometry is unavailable or untrusted"

        target = max(0, min(maximum, int(target)))
        if target < self.speed_limit:
            # A safety cap must take effect immediately; recovery may be gradual.
            self.speed_limit = target
        elif distinct:
            recovery_step = int(self._bounded_float(
                getattr(self.config, "LANE_RECOVERY_SPEED_STEP", 10),
                10, 1, 255,
            ))
            self.speed_limit = min(target, self.speed_limit + recovery_step)

        self.state = state
        return self.speed_limit, state, reason


def apply_physical_lane_policy(robot, config, result, configured_speed):
    policy = getattr(robot, "_physical_lane_policy", None)
    if policy is None:
        policy = robot._physical_lane_policy = PhysicalLanePolicy(config)
    camera = getattr(robot, "camera", None)
    control = getattr(robot, "control", None)
    limit, state, reason = policy.evaluate(result, camera, control, configured_speed)
    config.physical_lane_health = {
        "state": state,
        "speed_limit": limit,
        "reason": reason,
    }
    return limit, state


def stop_for_actuator_failure(robot, config, actuator):
    """Latch the host safety gate and independently attempt a firmware STOP."""
    import logging

    logger = logging.getLogger(__name__)
    control = getattr(robot, "control", None)
    if control is None:
        logger.critical("%s failed, but no controller is available to stop motion.", actuator)
        return False
    if getattr(control, "without_arduino", False):
        return True

    try:
        config.RUN_LVL = "STOP"
    except Exception:
        logger.exception("Could not set the mode software STOP state after %s failed", actuator)

    try:
        robot._set_mode_runtime_fault(
            "actuator_command", True,
            f"{actuator} command was not acknowledged; motion inhibited.",
        )
    except Exception:
        logger.exception("Could not latch the mode runtime fault after %s failed", actuator)

    gate_confirmed = False
    try:
        gate_confirmed = bool(
            control.set_motion_inhibited(True, reason="actuator_command")
        )
    except Exception:
        logger.exception("Could not latch the Python motion gate after %s failed", actuator)

    # Attempt STOP even when updating host-side fault state raised an exception.
    try:
        stop_confirmed = bool(control.stop(reason="actuator_command"))
    except Exception:
        stop_confirmed = False
        logger.exception("Firmware STOP raised after %s failed", actuator)

    if not gate_confirmed or not stop_confirmed:
        logger.critical(
            "%s failed: Python gate confirmed=%s, firmware STOP acknowledged=%s. "
            "Motion must remain inhibited and requires operator recovery.",
            actuator, gate_confirmed, stop_confirmed,
        )
    return gate_confirmed and stop_confirmed



def maintain_camera_obscured_state(robot, config, frame):
    """Hold the physical vehicle stopped while camera frames remain obscured.

    Retries an unacknowledged STOP at a bounded interval instead of flooding
    the serial queue on every camera frame. A failed first STOP is escalated
    to the common actuator-failure latch exactly once per obscuration episode.
    """
    import logging

    logger = logging.getLogger(__name__)
    control = getattr(robot, "control", None)
    if control is None:
        return None, None

    now = time.monotonic()
    first_frame = not bool(getattr(robot, "_camera_obscured", False))
    robot._camera_obscured = True

    if first_frame:
        logger.warning(
            "Camera view is nearly black; holding motion until the image recovers"
        )
        robot._camera_obscured_stop_attempt_at = now
        try:
            robot._camera_obscured_stop_confirmed = bool(
                control.stop(reason="camera_obscured")
            )
        except Exception:
            robot._camera_obscured_stop_confirmed = False
            logger.exception("Could not stop motion after camera occlusion")
    elif not bool(getattr(robot, "_camera_obscured_stop_confirmed", False)):
        last_attempt = getattr(robot, "_camera_obscured_stop_attempt_at", None)
        if last_attempt is None or now - last_attempt >= 0.25:
            robot._camera_obscured_stop_attempt_at = now
            try:
                robot._camera_obscured_stop_confirmed = bool(
                    control.stop(reason="camera_obscured_retry")
                )
            except Exception:
                logger.exception("Retrying the camera-occlusion STOP failed")

    if (
        not bool(getattr(robot, "_camera_obscured_stop_confirmed", False))
        and not bool(getattr(robot, "_camera_obscured_failure_latched", False))
    ):
        robot._camera_obscured_failure_latched = True
        robot._camera_obscured_stop_confirmed = bool(
            stop_for_actuator_failure(
                robot, config, "Camera-occlusion safety STOP"
            )
        )

    if not (getattr(config, "STREAM", False) or getattr(config, "DEBUG", False)):
        return None, None

    center = int(getattr(config, "SERVO_CENTER", 95))
    angle = getattr(control, "last_angle", None)
    if angle is None:
        angle = center
    result = {
        "steering_angle": int(angle),
        "error": 0,
        "lane_type": "camera_obscured",
        "perception_valid": False,
        "crosswalk": False,
        "debug": {"combined": frame},
    }
    return result, angle


def clear_camera_obscured_state(robot, logger=None):
    """Reset only the camera-obscuration episode; never clear a latched STOP."""
    if not bool(getattr(robot, "_camera_obscured", False)):
        return
    robot._camera_obscured = False
    robot._camera_obscured_stop_confirmed = False
    robot._camera_obscured_stop_attempt_at = None
    robot._camera_obscured_failure_latched = False
    if logger is not None:
        logger.info("Camera image recovered from near-black state")
