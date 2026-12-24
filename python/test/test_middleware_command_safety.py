"""Fail-closed validation tests for physical and simulated motion commands."""
import unittest

from middleware import (
    CommandSafetyState,
    MotionCommand,
    MotionCommandLimits,
    MotionCommandValidator,
    MessageHeader,
)


LIMITS = MotionCommandLimits(
    steering_min=-30.0,
    steering_max=30.0,
    target_speed_min=0.0,
    target_speed_max=120.0,
    brake_min=0.0,
    brake_max=1.0,
    stop_target_speed=0.0,
    minimum_stop_brake=0.8,
    max_validity_ns=100,
    max_source_age_ns=50,
    max_safety_state_age_ns=50,
)


def command(
    sequence=1,
    *,
    timestamp_ns=100,
    valid_until_ns=150,
    source="city_controller",
    epoch="boot-1",
    steering=0.0,
    target_speed=20.0,
    brake=0.0,
    is_stop=False,
    valid=True,
):
    header = MessageHeader(
        timestamp_ns=timestamp_ns,
        sequence=sequence,
        source_node=source,
        source_epoch=epoch,
        valid=valid,
    )
    return MotionCommand(
        header, steering, target_speed, brake, "test", valid_until_ns,
        is_stop=is_stop,
    )


def state(**kwargs):
    values = {
        "mode": "physical",
        "timestamp_ns": 100,
        "valid_until_ns": 200,
        "armed": True,
        "motion_inhibited": False,
        "emergency_stop_latched": False,
        "actuator_ready": True,
    }
    values.update(kwargs)
    return CommandSafetyState(**values)


class MotionCommandSafetyTests(unittest.TestCase):
    def make_validator(self, *, mode="physical"):
        validator = MotionCommandValidator(
            LIMITS, allowed_sources=("city_controller", "race_controller"), mode=mode
        )
        validator.register_source_epoch("city_controller", "boot-1")
        validator.register_source_epoch("race_controller", "boot-race")
        return validator

    def test_accepts_fresh_allowlisted_command_inside_explicit_limits(self):
        validator = self.make_validator()
        result = validator.validate(command(), state(), now_ns=120)
        self.assertTrue(result.accepted)
        self.assertEqual(result.reason, "accepted")
        self.assertFalse(result.is_stop)
        self.assertEqual(result.sequence, 1)

    def test_rejects_each_physical_value_outside_configured_limits(self):
        validator = self.make_validator()
        cases = (
            ({"steering": -30.01}, "steering_out_of_range"),
            ({"steering": 30.01}, "steering_out_of_range"),
            ({"target_speed": -0.01}, "target_speed_out_of_range"),
            ({"target_speed": 120.01}, "target_speed_out_of_range"),
            ({"brake": -0.01}, "brake_out_of_range"),
            ({"brake": 1.01}, "brake_out_of_range"),
        )
        for changes, reason in cases:
            with self.subTest(changes=changes):
                validator = self.make_validator()
                result = validator.validate(command(**changes), state(), now_ns=120)
                self.assertFalse(result.accepted)
                self.assertEqual(result.reason, reason)

    def test_rejects_expired_stale_future_and_overlong_commands(self):
        cases = (
            ({"timestamp_ns": 200, "valid_until_ns": 240}, 150, "future_timestamp"),
            ({"timestamp_ns": 10, "valid_until_ns": 140}, 100, "source_stale"),
            ({"timestamp_ns": 100, "valid_until_ns": 120}, 120, "command_expired"),
            ({"timestamp_ns": 100, "valid_until_ns": 201}, 110, "validity_window_too_long"),
        )
        for changes, now_ns, reason in cases:
            with self.subTest(changes=changes, now_ns=now_ns):
                result = self.make_validator().validate(
                    command(**changes), state(), now_ns=now_ns
                )
                self.assertFalse(result.accepted)
                self.assertEqual(result.reason, reason)

    def test_stale_future_and_expired_safety_snapshots_are_rejected(self):
        validator = self.make_validator()
        self.assertEqual(
            validator.validate(
                command(), state(timestamp_ns=60), now_ns=120
            ).reason,
            "safety_state_stale",
        )
        self.assertEqual(
            validator.validate(
                command(), state(timestamp_ns=121, valid_until_ns=200), now_ns=120
            ).reason,
            "safety_state_from_future",
        )
        self.assertEqual(
            validator.validate(
                command(), state(valid_until_ns=120), now_ns=120
            ).reason,
            "safety_state_expired",
        )

    def test_invalid_header_is_rejected(self):
        result = self.make_validator().validate(
            command(valid=False), state(), now_ns=120
        )
        self.assertFalse(result.accepted)
        self.assertEqual(result.reason, "invalid_header")

    def test_source_allowlist_and_epoch_registration_are_required(self):
        validator = MotionCommandValidator(
            LIMITS, allowed_sources=("city_controller",)
        )
        self.assertEqual(
            validator.validate(command(), state(), now_ns=120).reason,
            "source_epoch_not_registered",
        )
        validator.register_source_epoch("city_controller", "boot-1")
        unauthorized = command(source="remote_shell")
        self.assertEqual(
            validator.validate(unauthorized, state(), now_ns=120).reason,
            "source_not_allowlisted",
        )
        wrong_epoch = command(epoch="old-boot")
        self.assertEqual(
            validator.validate(wrong_epoch, state(), now_ns=120).reason,
            "source_epoch_mismatch",
        )

    def test_sequence_replay_and_out_of_order_commands_are_rejected(self):
        validator = self.make_validator()
        self.assertTrue(validator.validate(command(5), state(), now_ns=120).accepted)
        self.assertEqual(
            validator.validate(command(5), state(), now_ns=120).reason,
            "sequence_replay_or_out_of_order",
        )
        self.assertEqual(
            validator.validate(command(4), state(), now_ns=120).reason,
            "sequence_replay_or_out_of_order",
        )
        self.assertTrue(validator.validate(command(6), state(), now_ns=120).accepted)

    def test_explicit_new_source_epoch_resets_sequence_window(self):
        validator = self.make_validator()
        self.assertTrue(validator.validate(command(90), state(), now_ns=120).accepted)
        self.assertTrue(validator.register_source_epoch("city_controller", "boot-2"))
        self.assertEqual(
            validator.validate(command(1, epoch="boot-2"), state(), now_ns=120).accepted,
            True,
        )
        self.assertEqual(
            validator.validate(command(91), state(), now_ns=120).reason,
            "source_epoch_mismatch",
        )

    def test_disarmed_inhibited_and_emergency_latched_states_reject_motion(self):
        validator = self.make_validator()
        blocked_states = (
            state(armed=False),
            state(motion_inhibited=True),
            state(emergency_stop_latched=True),
        )
        for index, safety_state in enumerate(blocked_states, start=1):
            with self.subTest(safety_state=safety_state):
                result = validator.validate(
                    command(index), safety_state, now_ns=120
                )
                self.assertFalse(result.accepted)
                self.assertEqual(result.reason, "motion_inhibited")

    def test_explicit_safe_stop_is_allowed_through_motion_inhibit(self):
        validator = self.make_validator()
        safety_state = state(
            armed=False, motion_inhibited=True, emergency_stop_latched=True
        )
        stop = command(
            1, target_speed=0.0, brake=0.9, is_stop=True
        )
        result = validator.validate(stop, safety_state, now_ns=120)
        self.assertTrue(result.accepted)
        self.assertEqual(result.reason, "safe_stop_accepted")
        self.assertTrue(result.is_stop)

    def test_stop_requires_zero_target_and_minimum_brake(self):
        validator = self.make_validator()
        invalid_speed = command(1, is_stop=True, target_speed=1, brake=0.9)
        invalid_brake = command(1, is_stop=True, target_speed=0, brake=0.79)
        self.assertEqual(
            validator.validate(invalid_speed, state(armed=False), now_ns=120).reason,
            "stop_speed_must_be_zero",
        )
        self.assertEqual(
            validator.validate(invalid_brake, state(armed=False), now_ns=120).reason,
            "stop_brake_below_safe_minimum",
        )

    def test_no_command_is_accepted_before_actuator_handshake_is_ready(self):
        validator = self.make_validator()
        self.assertEqual(
            validator.validate(command(), state(actuator_ready=False), now_ns=120).reason,
            "actuator_not_ready",
        )
        self.assertEqual(
            validator.validate(
                command(2, is_stop=True, target_speed=0, brake=1),
                state(actuator_ready=False, armed=False),
                now_ns=120,
            ).reason,
            "actuator_not_ready",
        )

    def test_runtime_mode_must_match_validator_mode(self):
        validator = self.make_validator(mode="physical")
        result = validator.validate(
            command(), state(mode="simulation"), now_ns=120
        )
        self.assertEqual(result.reason, "runtime_mode_mismatch")

    def test_failed_validation_does_not_consume_sequence(self):
        validator = self.make_validator()
        invalid = command(7, target_speed=200)
        self.assertFalse(validator.validate(invalid, state(), now_ns=120).accepted)
        self.assertTrue(validator.validate(command(7), state(), now_ns=120).accepted)

    def test_configuration_rejects_inverted_or_non_finite_limits(self):
        with self.assertRaises(ValueError):
            MotionCommandLimits(
                steering_min=5, steering_max=-5,
                target_speed_min=0, target_speed_max=10,
                brake_min=0, brake_max=1,
                stop_target_speed=0, minimum_stop_brake=0.5,
                max_validity_ns=10, max_source_age_ns=10,
                max_safety_state_age_ns=10,
            )
        with self.assertRaises(ValueError):
            MotionCommandLimits(
                steering_min=float("nan"), steering_max=5,
                target_speed_min=0, target_speed_max=10,
                brake_min=0, brake_max=1,
                stop_target_speed=0, minimum_stop_brake=0.5,
                max_validity_ns=10, max_source_age_ns=10,
                max_safety_state_age_ns=10,
            )

    def test_unrepresentably_large_integer_limit_is_rejected_as_value_error(self):
        with self.assertRaisesRegex(ValueError, "steering_min must be a finite number"):
            MotionCommandLimits(
                steering_min=10 ** 1000,
                steering_max=30.0,
                target_speed_min=0.0,
                target_speed_max=120.0,
                brake_min=0.0,
                brake_max=1.0,
                stop_target_speed=0.0,
                minimum_stop_brake=0.8,
                max_validity_ns=100,
                max_source_age_ns=50,
                max_safety_state_age_ns=50,
            )

    def test_message_stop_marker_must_be_boolean(self):
        header = MessageHeader(100, 1, source_node="city_controller", source_epoch="boot-1")
        with self.assertRaises(TypeError):
            MotionCommand(header, 0, 0, 1, "stop", 150, is_stop="yes")


if __name__ == "__main__":
    unittest.main()
