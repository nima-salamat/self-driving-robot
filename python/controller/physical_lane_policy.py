"""Physical-mode frame freshness and lane-degradation speed policy."""

import math
import time


class PhysicalLanePolicy:
    """Bound speed using fresh, observed lane geometry in physical modes."""

    def __init__(self, config):
        self.config = config
        self.last_diagnostics = {}
        self.last_token = None
        self.last_good_at = None
        self.loss_started_at = None
        self.speed_limit = 0
        self.state = "SAFE_STOP"
        self.resume_required = True
        self.resume_frames = 0
        self.resume_candidate = None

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
        self.resume_required = True
        self.resume_frames = 0
        self.resume_candidate = None

    def evaluate(self, result, camera, control, configured_speed):
        now = time.monotonic()
        diagnostics = {
            "evaluated_at": now,
            "camera_frame_valid": bool(
                getattr(camera, "last_capture_valid", False)
            ) if camera is not None else False,
            "frame_age_ms": None,
            "max_frame_age_ms": None,
            "lane_type": None,
            "perception_valid": None,
            "perception_quality": None,
            "observed_lane_boundaries": None,
            "tracker_state": None,
        }

        def safe_stop(reason):
            self.reset()
            diagnostics.update({
                "state": "SAFE_STOP",
                "speed_limit": 0,
                "reason": reason,
            })
            self.last_diagnostics = dict(diagnostics)
            return 0, "SAFE_STOP", reason

        if isinstance(result, dict):
            raw_lane_type = result.get("lane_type", "none")
            diagnostics["lane_type"] = str(raw_lane_type).strip().lower()
            diagnostics["perception_valid"] = bool(
                result.get("perception_valid")
            )
            raw_quality = result.get("perception_quality")
            if (
                isinstance(raw_quality, (int, float))
                and not isinstance(raw_quality, bool)
                and math.isfinite(float(raw_quality))
            ):
                diagnostics["perception_quality"] = float(raw_quality)

        if not isinstance(result, dict) or camera is None:
            return safe_stop("perception result or camera is unavailable")

        max_age = self._bounded_float(
            getattr(self.config, "LANE_FRAME_MAX_AGE", 0.25), 0.25, 0.05, 1.0
        )
        diagnostics["max_frame_age_ms"] = round(max_age * 1000.0, 2)
        frame_at = getattr(camera, "last_capture_at", None)
        frame_age = None
        if (
            not isinstance(frame_at, bool)
            and isinstance(frame_at, (int, float))
            and math.isfinite(float(frame_at))
        ):
            frame_age = now - float(frame_at)
            diagnostics["frame_age_ms"] = round(frame_age * 1000.0, 2)

        if (
            not diagnostics["camera_frame_valid"]
            or frame_age is None
            or frame_age < 0
            or frame_age > max_age
        ):
            return safe_stop("camera frame is invalid or stale")

        try:
            maximum = abs(int(configured_speed))
        except (TypeError, ValueError, OverflowError):
            return safe_stop("configured speed is invalid")
        if maximum < 0 or maximum > 255:
            return safe_stop("configured speed is outside the actuator range")

        city_mode = str(getattr(self.config, "MODE", "city")).lower() == "city"
        lane_safety_key = (
            "CITY_LANE_SAFETY_STOP_ENABLED"
            if city_mode
            else "RACE_LANE_SAFETY_STOP_ENABLED"
        )
        lane_safety_enabled = bool(getattr(
            self.config, lane_safety_key, not city_mode
        ))
        relaxed_test = (
            city_mode
            and bool(getattr(
                self.config, "CITY_RELAXED_PERCEPTION_TEST", False
            ))
        )
        test_speed_limit = None
        if relaxed_test:
            test_speed_limit = int(self._bounded_float(
                getattr(self.config, "CITY_TEST_SPEED_LIMIT", 80),
                80, 1, 120,
            ))
            maximum = min(maximum, test_speed_limit)

        if maximum == 0:
            self.speed_limit = 0
            self.state = "ZERO_SPEED"
            diagnostics.update({
                "state": "ZERO_SPEED",
                "speed_limit": 0,
                "target_speed_limit": 0,
                "reason": "configured speed is zero; throttle remains neutral",
            })
            self.last_diagnostics = dict(diagnostics)
            return 0, "ZERO_SPEED", diagnostics["reason"]

        token = getattr(camera, "frame_sequence", frame_at)
        if token is None:
            token = frame_at
        distinct = token != self.last_token
        self.last_token = token

        lane_type = str(result.get("lane_type", "none")).strip().lower()
        diagnostics["lane_type"] = lane_type
        diagnostics["perception_valid"] = bool(result.get("perception_valid"))

        observed = result.get("observed_lane_boundaries")
        if observed is None:
            observed = 2 if lane_type == "both" else 1 if lane_type in {
                "only_left", "only_right"
            } else 0
        if isinstance(observed, bool):
            return safe_stop("observed lane-boundary count is invalid")
        try:
            observed_number = float(observed)
        except (TypeError, ValueError, OverflowError):
            return safe_stop("observed lane-boundary count is invalid")
        if (
            not math.isfinite(observed_number)
            or not observed_number.is_integer()
            or not 0 <= observed_number <= 2
        ):
            return safe_stop("observed lane-boundary count is invalid")
        observed = int(observed_number)
        diagnostics["observed_lane_boundaries"] = observed

        quality = result.get("perception_quality")
        diagnostics["perception_quality"] = (
            float(quality)
            if isinstance(quality, (int, float)) and not isinstance(quality, bool)
            and math.isfinite(float(quality))
            else None
        )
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
            if not relaxed_test and lane_safety_enabled:
                return safe_stop("lane tracker metadata is invalid")
            tracker = {}
            diagnostics["tracker_metadata_fallback"] = True
        tracker_state = str(tracker.get("state", "")).strip().upper()
        diagnostics["tracker_state"] = tracker_state or None
        reacquiring = bool(tracker.get("pair_reacquire_required")) or tracker_state in {
            "LOST", "REACQUIRING", "REACQUIRING_PAIR", "PAIR_REACQUIRE"
        }

        valid = (
            bool(result.get("perception_valid"))
            and quality_ok
            and observed > 0
            and lane_type in {"both", "only_left", "only_right"}
        )
        diagnostics["quality_valid"] = bool(quality_ok)
        diagnostics["geometry_valid"] = bool(
            observed > 0 and lane_type in {"both", "only_left", "only_right"}
        )

        if not valid and relaxed_test:
            fallback_speed = int(self._bounded_float(
                getattr(self.config, "CITY_TEST_FALLBACK_SPEED", 40),
                40, 1, 80,
            ))
            target = min(maximum, fallback_speed)
            self.speed_limit = target
            self.state = "TEST_DEGRADED"
            reason = (
                "City relaxed-perception test fallback: lane geometry is "
                "missing or untrusted; retaining the last acknowledged "
                "steering angle at a capped low speed"
            )
            diagnostics.update({
                "state": self.state,
                "speed_limit": target,
                "target_speed_limit": target,
                "relaxed_perception_test": True,
                "test_speed_limit": test_speed_limit,
                "test_fallback_speed": fallback_speed,
                "fallback_steering": "last_acknowledged_or_center",
                "reason": reason,
            })
            self.last_diagnostics = dict(diagnostics)
            return target, self.state, reason

        if not lane_safety_enabled:
            # Keep Race at a conservative PWM ceiling whenever lane-loss STOP
            # is deliberately disabled for a controlled bench test. City
            # preserves its established operator-selected speed behavior.
            if not city_mode:
                test_cap = int(self._bounded_float(
                    getattr(self.config, "RACE_LANE_SAFETY_DISABLED_SPEED_LIMIT", 80),
                    80, 1, 120,
                ))
                maximum = min(maximum, test_cap)
            lane_usable = bool(valid and not reacquiring)
            if distinct:
                if lane_usable:
                    self.last_good_at = now
                    self.loss_started_at = None
                elif self.last_good_at is not None:
                    if self.loss_started_at is None:
                        self.loss_started_at = now

            if lane_usable and observed >= 2 and lane_type == "both":
                state = "FULL_LANE"
                reason = "Lane-loss STOP policy disabled; full-lane perception remains active"
            elif lane_usable:
                state = "SINGLE_BOUNDARY"
                reason = "Lane-loss STOP policy disabled; single-boundary perception remains active"
            else:
                state = "LANE_GUARD_DISABLED"
                reason = (
                    "lane-loss STOP/automatic resume is disabled; "
                    "retaining the last acknowledged steering angle"
                )

            self.speed_limit = maximum
            self.state = state
            diagnostics.update({
                "state": state,
                "speed_limit": maximum,
                "target_speed_limit": maximum,
                "lane_safety_stop_enabled": False,
                "lane_safety_disabled_speed_cap": (
                    maximum if not city_mode else None
                ),
                "lane_policy_valid": lane_usable,
                "steering_fallback": (
                    None if lane_usable else "last_acknowledged_or_center"
                ),
                "lane_loss_age_ms": (
                    round((now - self.loss_started_at) * 1000.0, 2)
                    if self.loss_started_at is not None else None
                ),
                "reason": reason,
                "distinct_frame": bool(distinct),
            })
            self.last_diagnostics = dict(diagnostics)
            return maximum, state, reason

        diagnostics["lane_safety_stop_enabled"] = bool(lane_safety_enabled)
        diagnostics["lane_policy_valid"] = bool(valid and not reacquiring)

        if not valid:
            self.resume_frames = 0
            self.resume_candidate = None

        if valid and self.resume_required:
            full_pair = (
                observed >= 2
                and lane_type == "both"
                and not reacquiring
            )
            candidate = "full_pair" if full_pair else lane_type
            required_frames = int(self._bounded_float(
                getattr(
                    self.config,
                    "LANE_RESUME_FULL_FRAMES" if full_pair else "LANE_RESUME_SINGLE_FRAMES",
                    1,
                ),
                1, 1, 30,
            ))
            if distinct:
                if candidate != self.resume_candidate:
                    self.resume_candidate = candidate
                    self.resume_frames = 1
                else:
                    self.resume_frames += 1
            diagnostics.update({
                "resume_confirmation_required": required_frames,
                "resume_confirmation_frames": self.resume_frames,
                "resume_candidate": candidate,
            })
            if self.resume_frames < required_frames:
                reason = "waiting for stable lane reacquisition"
                self.speed_limit = 0
                self.state = "REACQUIRING"
                diagnostics.update({
                    "state": "SAFE_STOP",
                    "reacquire_state": "REACQUIRING",
                    "speed_limit": 0,
                    "reason": reason,
                })
                self.last_diagnostics = dict(diagnostics)
                return 0, "SAFE_STOP", reason
            self.resume_required = False
            self.resume_frames = 0
            self.resume_candidate = None
            diagnostics["resume_confirmation_complete"] = True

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
            diagnostics["lane_loss_age_ms"] = round(
                (now - self.loss_started_at) * 1000.0, 2
            )
            diagnostics["last_good_age_ms"] = round(
                (now - self.last_good_at) * 1000.0, 2
            )
            diagnostics["steering_fallback"] = "last_acknowledged"

            if bool(getattr(self.config, "LANE_LOSS_PULSE_RECOVERY_ENABLED", False)):
                # Pulse recovery is bounded by the encoder distance target. The
                # mode runtime owns encoder validation, hardcode exclusion,
                # no-progress detection, and the final STOP latch.
                recovery_speed = getattr(
                    self.config, "LANE_LOSS_RECOVERY_SPEED", 80
                )
                if (
                    isinstance(recovery_speed, bool)
                    or not isinstance(recovery_speed, int)
                    or not 1 <= recovery_speed <= 255
                ):
                    return safe_stop("lane-loss recovery PWM is outside 1..255")
                state = "PULSE_RECOVERY"
                target = recovery_speed
                reason = (
                    "lane markings lost after acquisition; holding the last acknowledged "
                    "steering angle until the configured encoder-pulse target is reached"
                )
                self.speed_limit = target
                self.state = state
                diagnostics.update({
                    "state": state,
                    "speed_limit": target,
                    "target_speed_limit": target,
                    "pulse_recovery_enabled": True,
                    "pulse_recovery_target": getattr(
                        self.config, "LANE_LOSS_RECOVERY_PULSES", None
                    ),
                    "reason": reason,
                })
                self.last_diagnostics = dict(diagnostics)
                return target, state, reason

            # Legacy short-dropout grace is retained only when pulse recovery is
            # disabled. It cannot replace the encoder-distance recovery mode.
            loss_limit = self._bounded_float(
                getattr(self.config, "LANE_LOSS_MAX_SECONDS", 0.2),
                0.2, 0.0, 1.0,
            )
            city_bounded_continue = (
                str(getattr(self.config, "MODE", "city")).lower() == "city"
                and bool(getattr(
                    self.config, "CITY_CONTINUE_ON_LANE_LOSS", False
                ))
            )
            if city_bounded_continue:
                # Explicit operator opt-in: tolerate a short dropout at the
                # configured reduced PWM, using only the last acknowledged
                # steering angle. This never permits startup without lane
                # acquisition and never removes camera freshness checks.
                loss_limit = max(loss_limit, 1.0)
            diagnostics["lane_loss_limit_ms"] = round(loss_limit * 1000.0, 2)
            last_good_age_limit = max_age + (
                loss_limit if city_bounded_continue else 0.0
            )
            diagnostics["city_bounded_continue_enabled"] = city_bounded_continue
            within_bounded_recovery = (
                now - self.loss_started_at <= loss_limit
                and now - self.last_good_at <= last_good_age_limit
            )
            if within_bounded_recovery:
                state = "SHORT_TEMPORARY_LOSS"
                factor = self._bounded_float(
                    getattr(self.config, "LANE_LOSS_SPEED_FACTOR", 0.25),
                    0.25, 0.0, 1.0,
                )
                target = int(maximum * factor)
                reason = "brief lane dropout; retaining acknowledged steering at reduced speed"
                diagnostics["lane_loss_unbounded"] = False
            else:
                return safe_stop("lane loss exceeded its bounded recovery interval")
        elif (
            lane_type == "none"
            and self.last_good_at is None
            and str(getattr(self.config, "MODE", "city")).lower() == "city"
            and bool(getattr(self.config, "CITY_CONTINUE_ON_LANE_LOSS", False))
        ):
            return safe_stop(
                "no valid lane has been acquired yet; "
                "City continue-on-lane-loss only permits a brief dropout "
                "after the first valid lane observation"
            )
        else:
            return safe_stop("lane geometry is unavailable or untrusted")

        target = max(0, min(maximum, int(target)))
        if target < self.speed_limit:
            # A safety cap must take effect immediately; recovery may be gradual.
            self.speed_limit = target
        elif distinct:
            if self.speed_limit <= 0:
                # The MCU has only a short encoder-confirmed direct-start window.
                # Do not feed it a tiny 10-PWM request after every confirmed
                # perception recovery; its own adaptive startup ramp treats the
                # host PWM as the floor and boosts it only when needed.
                startup_floor = int(self._bounded_float(
                    getattr(self.config, "LANE_STARTUP_MIN_SPEED", 0),
                    0, 0, 160,
                ))
                self.speed_limit = min(target, startup_floor) if startup_floor else min(
                    target,
                    int(self._bounded_float(
                        getattr(self.config, "LANE_RECOVERY_SPEED_STEP", 10),
                        10, 1, 255,
                    )),
                )
            else:
                recovery_step = int(self._bounded_float(
                    getattr(self.config, "LANE_RECOVERY_SPEED_STEP", 10),
                    10, 1, 255,
                ))
                self.speed_limit = min(target, self.speed_limit + recovery_step)

        self.state = state
        diagnostics.update({
            "state": state,
            "speed_limit": self.speed_limit,
            "target_speed_limit": target,
            "reason": reason,
            "distinct_frame": bool(distinct),
        })
        self.last_diagnostics = dict(diagnostics)
        return self.speed_limit, state, reason

def apply_physical_lane_policy(robot, config, result, configured_speed):
    import logging

    logger = logging.getLogger(__name__)
    policy = getattr(robot, "_physical_lane_policy", None)
    if policy is None:
        policy = robot._physical_lane_policy = PhysicalLanePolicy(config)
    camera = getattr(robot, "camera", None)
    control = getattr(robot, "control", None)
    previous = getattr(config, "physical_lane_health", {})
    if not isinstance(previous, dict):
        previous = {}
    limit, state, reason = policy.evaluate(result, camera, control, configured_speed)
    health = dict(policy.last_diagnostics)
    health.update({
        "state": state,
        "speed_limit": limit,
        "reason": reason,
    })
    config.physical_lane_health = health

    if state == "SAFE_STOP":
        if previous.get("state") != "SAFE_STOP" or previous.get("reason") != reason:
            logger.warning(
                "Physical lane policy entered SAFE_STOP: %s "
                "(frame_age_ms=%s, max_frame_age_ms=%s, lane_type=%s, "
                "perception_valid=%s, quality=%s, observed_boundaries=%s, "
                "tracker_state=%s)",
                reason,
                health.get("frame_age_ms"),
                health.get("max_frame_age_ms"),
                health.get("lane_type"),
                health.get("perception_valid"),
                health.get("perception_quality"),
                health.get("observed_lane_boundaries"),
                health.get("tracker_state"),
            )
    elif previous.get("state") == "SAFE_STOP":
        logger.info(
            "Physical lane policy recovered: %s (speed_limit=%s)",
            reason,
            limit,
        )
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


def handle_motor_command_result(robot, config, succeeded):
    """Classify a motor result without turning a front-range interlock into a sticky fault.

    A correlated FRONT_SENSOR_BLOCKED reply means the MCU is alive and explicitly
    holding forward motion for safety. Keep the host gate available for bounded
    retries; all transport failures and other firmware rejections still use the
    permanent actuator-failure path.
    """
    import logging

    logger = logging.getLogger(__name__)
    control = getattr(robot, "control", None)
    if control is None:
        logger.critical("Motor command failed without an available controller.")
        return False

    if succeeded and getattr(control, "_last_command_deferred", False):
        # Firmware owns the active pulse sequence. The command was deliberately
        # deferred; do not clear a sensor interlock or record a false recovery.
        return True

    if succeeded:
        try:
            robot._set_mode_runtime_fault(
                "front_sensor_interlock",
                False,
                "Front sensor interlock cleared by an acknowledged motor command.",
            )
        except Exception:
            logger.exception("Could not clear the front-sensor motor interlock runtime fault")
        return True

    if getattr(control, "last_motor_interlock", None) == "front_sensor":
        try:
            robot._set_mode_runtime_fault(
                "front_sensor_interlock",
                True,
                "Forward motion is waiting for a fresh, valid front sensor reading; retries are rate-limited.",
            )
        except Exception:
            logger.exception("Could not publish the front-sensor interlock runtime fault")
        return False

    try:
        robot._set_mode_runtime_fault(
            "front_sensor_interlock",
            False,
            "Motor command failed for a reason other than the front sensor interlock.",
        )
    except Exception:
        logger.exception("Could not clear the front-sensor motor interlock runtime fault")

    stop_for_actuator_failure(robot, config, "Motor")
    return False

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
            "Camera view is near-black or featureless; holding motion until image information recovers"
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
