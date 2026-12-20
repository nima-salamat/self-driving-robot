"""Unit tests for encoder-pulse-bounded physical lane-loss recovery."""

import unittest
from types import SimpleNamespace

from controller.lane_loss_recovery import PulseLaneLossRecovery


def make_config(**overrides):
    values = {
        "SPEED": 175,
        "LANE_LOSS_RECOVERY_PULSES": 20,
        "LANE_LOSS_RECOVERY_SPEED": 80,
        "LANE_LOSS_RECOVERY_NO_PROGRESS_TIMEOUT_S": 3.0,
        "LANE_LOSS_RECOVERY_MAX_DURATION_S": 30.0,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def sample(now, pulses=100, epoch=7, servo=95, doing_hardcode=False, **overrides):
    value = {
        "doing_hardcode": doing_hardcode,
        "pulse_motion_owned": False,
        "extended": True,
        "telemetry_version": 2,
        "valid": True,
        "signed_pulses": pulses,
        "epoch": epoch,
        "received_at": now,
        "servo": servo,
    }
    value.update(overrides)
    return value


class PulseLaneLossRecoveryTests(unittest.TestCase):
    def test_counts_only_pulses_after_the_start_baseline(self):
        recovery = PulseLaneLossRecovery(make_config())

        self.assertEqual(
            recovery.start(
                sample(100.0, pulses=500),
                last_acknowledged_angle=95,
                now=100.0,
            ),
            PulseLaneLossRecovery.ACTIVE,
        )
        self.assertEqual(recovery.progress_pulses, 0)
        self.assertEqual(recovery.remaining_pulses, 20)

        state = recovery.update(sample(100.1, pulses=508), now=100.1)
        self.assertEqual(state, PulseLaneLossRecovery.ACTIVE)
        self.assertEqual(recovery.progress_pulses, 8)
        self.assertEqual(recovery.remaining_pulses, 12)

        state = recovery.update(sample(100.2, pulses=520), now=100.2)
        self.assertEqual(state, PulseLaneLossRecovery.COMPLETE)
        self.assertEqual(recovery.progress_pulses, 20)
        self.assertEqual(recovery.reason, "encoder pulse target reached")

    def test_duplicate_status_does_not_double_count_encoder_pulses(self):
        recovery = PulseLaneLossRecovery(make_config())
        recovery.start(
            sample(100.0, pulses=500),
            last_acknowledged_angle=95,
            now=100.0,
        )

        recovery.update(sample(100.1, pulses=505), now=100.1)
        recovery.update(sample(100.1, pulses=505), now=100.2)

        self.assertEqual(recovery.progress_pulses, 5)
        self.assertEqual(recovery.state, PulseLaneLossRecovery.ACTIVE)

    def test_no_encoder_progress_uses_a_fail_safe_watchdog(self):
        recovery = PulseLaneLossRecovery(make_config())
        recovery.start(
            sample(100.0, pulses=500),
            last_acknowledged_angle=95,
            now=100.0,
        )

        self.assertEqual(
            recovery.update(sample(101.0, pulses=500), now=101.0),
            PulseLaneLossRecovery.ACTIVE,
        )
        state = recovery.update(sample(103.1, pulses=500), now=103.1)

        self.assertEqual(state, PulseLaneLossRecovery.FAILED)
        self.assertIn("no forward pulse progress", recovery.reason)

    def test_encoder_epoch_change_fails_closed(self):
        recovery = PulseLaneLossRecovery(make_config())
        recovery.start(
            sample(100.0, pulses=500, epoch=7),
            last_acknowledged_angle=95,
            now=100.0,
        )

        state = recovery.update(
            sample(100.1, pulses=501, epoch=8),
            now=100.1,
        )
        self.assertEqual(state, PulseLaneLossRecovery.FAILED)
        self.assertIn("epoch changed", recovery.reason)

    def test_reverse_pulse_delta_fails_closed(self):
        recovery = PulseLaneLossRecovery(make_config())
        recovery.start(
            sample(100.0, pulses=500),
            last_acknowledged_angle=95,
            now=100.0,
        )

        state = recovery.update(sample(100.1, pulses=499), now=100.1)
        self.assertEqual(state, PulseLaneLossRecovery.FAILED)
        self.assertIn("opposite direction", recovery.reason)

    def test_hardcode_ownership_never_starts_lane_loss_recovery(self):
        recovery = PulseLaneLossRecovery(make_config())
        state = recovery.start(
            sample(100.0, pulses=500, doing_hardcode=True),
            last_acknowledged_angle=95,
            now=100.0,
        )
        self.assertEqual(state, PulseLaneLossRecovery.HARD_CODE)
        self.assertEqual(recovery.progress_pulses, 0)

    def test_generic_pulse_ownership_is_not_misclassified_as_hardcode(self):
        recovery = PulseLaneLossRecovery(make_config())
        state = recovery.start(
            sample(
                100.0,
                pulses=500,
                doing_hardcode=False,
                pulse_motion_owned=True,
            ),
            last_acknowledged_angle=95,
            now=100.0,
        )
        self.assertEqual(state, PulseLaneLossRecovery.HARD_CODE)
        self.assertEqual(recovery.progress_pulses, 0)
        self.assertEqual(recovery.target_pulses, 0)

    def test_legacy_odom1_is_not_accepted_for_pulse_recovery(self):
        recovery = PulseLaneLossRecovery(make_config())
        legacy = sample(100.0, pulses=500, telemetry_version=1)
        state = recovery.start(
            legacy,
            last_acknowledged_angle=95,
            now=100.0,
        )
        self.assertEqual(state, PulseLaneLossRecovery.FAILED)
        self.assertIn("ODOM2", recovery.reason)

    def test_missing_or_stale_odometry_never_starts_blind_motion(self):
        recovery = PulseLaneLossRecovery(make_config())
        state = recovery.start(
            {"doing_hardcode": False, "extended": False, "received_at": 100.0},
            last_acknowledged_angle=95,
            now=100.0,
        )
        self.assertEqual(state, PulseLaneLossRecovery.FAILED)

        state = recovery.start(
            sample(98.0, pulses=500),
            last_acknowledged_angle=95,
            now=100.0,
        )
        self.assertEqual(state, PulseLaneLossRecovery.FAILED)
        self.assertIn("stale", recovery.reason)

    def test_servo_mismatch_fails_closed_instead_of_using_an_unverified_angle(self):
        recovery = PulseLaneLossRecovery(make_config())
        state = recovery.start(
            sample(100.0, pulses=500, servo=110),
            last_acknowledged_angle=95,
            now=100.0,
        )
        self.assertEqual(state, PulseLaneLossRecovery.FAILED)
        self.assertIn("does not match", recovery.reason)

    def test_recovery_pwm_cannot_exceed_normal_forward_speed(self):
        recovery = PulseLaneLossRecovery(make_config(
            SPEED=70,
            LANE_LOSS_RECOVERY_SPEED=80,
        ))
        state = recovery.start(
            sample(100.0, pulses=500),
            last_acknowledged_angle=95,
            now=100.0,
        )
        self.assertEqual(state, PulseLaneLossRecovery.FAILED)
        self.assertIn("no greater than", recovery.reason)

    def test_zero_or_reverse_normal_speed_disables_forward_recovery(self):
        for speed in (0, -100):
            with self.subTest(speed=speed):
                recovery = PulseLaneLossRecovery(make_config(SPEED=speed))
                state = recovery.start(
                    sample(100.0, pulses=500),
                    last_acknowledged_angle=95,
                    now=100.0,
                )
                self.assertEqual(state, PulseLaneLossRecovery.FAILED)

    def test_maximum_duration_is_an_emergency_limit(self):
        recovery = PulseLaneLossRecovery(make_config(
            LANE_LOSS_RECOVERY_NO_PROGRESS_TIMEOUT_S=2.0,
            LANE_LOSS_RECOVERY_MAX_DURATION_S=3.0,
        ))
        recovery.start(
            sample(100.0, pulses=500),
            last_acknowledged_angle=95,
            now=100.0,
        )
        state = recovery.update(sample(103.1, pulses=510), now=103.1)
        self.assertEqual(state, PulseLaneLossRecovery.FAILED)
        self.assertIn("maximum", recovery.reason)


if __name__ == "__main__":
    unittest.main()
