import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PYTHON_ROOT = Path(__file__).resolve().parents[1]
if str(PYTHON_ROOT) not in sys.path:
    sys.path.insert(0, str(PYTHON_ROOT))

from middleware.pipeline import PerceptionFrameRejected, PerceptionRequestTimeout
from controller.physical_lane_policy import (
    PhysicalLanePolicy,
    apply_physical_lane_policy,
    handle_motor_command_result,
)
from modes.physical_runtime import PhysicalModeRuntimeMixin


def make_config(**overrides):
    values = {
        "MODE": "city",
        "LANE_FRAME_MAX_AGE": 0.25,
        "LANE_LOSS_MAX_SECONDS": 0.20,
        "LANE_SINGLE_SPEED_FACTOR": 0.5,
        "LANE_LOSS_SPEED_FACTOR": 0.25,
        "LANE_RECOVERY_SPEED_STEP": 10,
        "CITY_LANE_SAFETY_STOP_ENABLED": True,
        "RACE_LANE_SAFETY_STOP_ENABLED": True,
        "RACE_LANE_SAFETY_DISABLED_SPEED_LIMIT": 80,
        "CITY_CONTINUE_ON_LANE_LOSS": False,
        "CITY_RELAXED_PERCEPTION_TEST": False,
        "CITY_TEST_SPEED_LIMIT": 80,
        "CITY_TEST_FALLBACK_SPEED": 40,
        "SERVO_CENTER": 95,
        "LANE_LOSS_PULSE_RECOVERY_ENABLED": False,
        "LANE_LOSS_RECOVERY_PULSES": 20,
        "LANE_LOSS_RECOVERY_SPEED": 80,
        "LANE_LOSS_RECOVERY_NO_PROGRESS_TIMEOUT_S": 3.0,
        "LANE_LOSS_RECOVERY_MAX_DURATION_S": 30.0,
        "SPEED": 175,
        "STOP_COMMAND_REFRESH_INTERVAL": 0.25,
        "RUN_LVL": "MOVE",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def valid_lane_result(**overrides):
    result = {
        "lane_type": "both",
        "perception_valid": True,
        "perception_quality": 0.85,
        "observed_lane_boundaries": 2,
        "line_tracking": {"state": "TRACKING"},
    }
    result.update(overrides)
    return result


class FakeControl:
    def __init__(
        self, *, without_arduino=False, stop_result=True,
        release_result=True, firmware_faults=None,
    ):
        self.without_arduino = without_arduino
        self._firmware_faults = list(firmware_faults or ())
        self.connection = SimpleNamespace(
            connected=not without_arduino,
            connection_generation=1,
        )
        self.stop_result = stop_result
        self.release_result = release_result
        self.motion_inhibited = False
        self.last_angle = 104
        self.current_angle = 95
        self.inhibit_calls = []
        self.stop_calls = []
        self._last_command_deferred = False

    def set_motion_inhibited(self, inhibited, reason=None):
        self.inhibit_calls.append((bool(inhibited), reason))
        if not inhibited and not self.release_result:
            return False
        self.motion_inhibited = bool(inhibited)
        return True

    def stop(self, reason=None):
        self.stop_calls.append(reason)
        return self.stop_result

    def firmware_safety_faults(self):
        return list(self._firmware_faults)


class FakePhysicalRuntime(PhysicalModeRuntimeMixin):
    def __init__(self, config, control):
        self.config = config
        self.control = control
        self.runtime_faults = []

    @property
    def runtime_config(self):
        return self.config

    def _set_mode_runtime_fault(self, name, active, message):
        self.runtime_faults.append((name, bool(active), message))


class PhysicalLanePolicyTests(unittest.TestCase):
    def test_full_lane_resume_requires_four_distinct_fresh_frames_and_startup_floor(self):
        config = make_config(
            LANE_RESUME_FULL_FRAMES=4,
            LANE_RESUME_SINGLE_FRAMES=8,
            LANE_STARTUP_MIN_SPEED=80,
        )
        policy = PhysicalLanePolicy(config)
        camera = SimpleNamespace(
            last_capture_valid=True,
            last_capture_at=100.0,
            frame_sequence=0,
        )
        control = SimpleNamespace(last_angle=95)

        for sequence in range(1, 4):
            now = 100.0 + sequence * 0.03
            camera.frame_sequence = sequence
            camera.last_capture_at = now - 0.005
            with patch("controller.physical_lane_policy.time.monotonic", return_value=now):
                limit, state, reason = policy.evaluate(
                    valid_lane_result(), camera, control, 175
                )
            self.assertEqual((limit, state), (0, "SAFE_STOP"))
            self.assertEqual(reason, "waiting for stable lane reacquisition")
            self.assertEqual(
                policy.last_diagnostics["resume_confirmation_frames"], sequence
            )

        now = 100.12
        camera.frame_sequence = 4
        camera.last_capture_at = now - 0.005
        with patch("controller.physical_lane_policy.time.monotonic", return_value=now):
            limit, state, reason = policy.evaluate(
                valid_lane_result(), camera, control, 175
            )

        self.assertEqual((limit, state), (80, "FULL_LANE"))
        self.assertEqual(reason, "two fresh observed lane boundaries")
        self.assertTrue(policy.last_diagnostics["resume_confirmation_complete"])

        # Once the stable resume is complete, the normal gradual speed recovery
        # resumes instead of restarting the confirmation window each frame.
        now = 100.15
        camera.frame_sequence = 5
        camera.last_capture_at = now - 0.005
        with patch("controller.physical_lane_policy.time.monotonic", return_value=now):
            limit, state, _reason = policy.evaluate(
                valid_lane_result(), camera, control, 175
            )
        self.assertEqual((limit, state), (90, "FULL_LANE"))

    def test_single_boundary_resume_needs_eight_consecutive_frames_and_resets_on_dropout(self):
        config = make_config(
            LANE_RESUME_FULL_FRAMES=4,
            LANE_RESUME_SINGLE_FRAMES=8,
            LANE_STARTUP_MIN_SPEED=80,
        )
        policy = PhysicalLanePolicy(config)
        camera = SimpleNamespace(
            last_capture_valid=True,
            last_capture_at=100.0,
            frame_sequence=0,
        )
        control = SimpleNamespace(last_angle=95)
        single = valid_lane_result(
            lane_type="only_left",
            observed_lane_boundaries=1,
        )

        for sequence in range(1, 8):
            now = 100.0 + sequence * 0.03
            camera.frame_sequence = sequence
            camera.last_capture_at = now - 0.005
            with patch("controller.physical_lane_policy.time.monotonic", return_value=now):
                limit, state, _reason = policy.evaluate(
                    single, camera, control, 175
                )
            self.assertEqual((limit, state), (0, "SAFE_STOP"))
            self.assertEqual(policy.last_diagnostics["resume_confirmation_frames"], sequence)

        now = 100.24
        camera.frame_sequence = 8
        camera.last_capture_at = now - 0.005
        with patch("controller.physical_lane_policy.time.monotonic", return_value=now):
            limit, state, _reason = policy.evaluate(single, camera, control, 175)
        self.assertEqual((limit, state), (80, "SINGLE_BOUNDARY"))

        # A longer loss returns to SAFE_STOP and starts a fresh confirmation
        # window; a single returning frame cannot re-arm motion.
        now = 100.60
        camera.frame_sequence = 9
        camera.last_capture_at = now - 0.005
        with patch("controller.physical_lane_policy.time.monotonic", return_value=now):
            limit, state, _reason = policy.evaluate(
                {
                    "lane_type": "none",
                    "perception_valid": False,
                    "perception_quality": 0.0,
                    "observed_lane_boundaries": 0,
                },
                camera,
                control,
                175,
            )
        self.assertEqual((limit, state), (0, "SAFE_STOP"))

        now = 100.63
        camera.frame_sequence = 10
        camera.last_capture_at = now - 0.005
        with patch("controller.physical_lane_policy.time.monotonic", return_value=now):
            limit, state, _reason = policy.evaluate(single, camera, control, 175)
        self.assertEqual((limit, state), (0, "SAFE_STOP"))
        self.assertEqual(policy.last_diagnostics["resume_confirmation_frames"], 1)

    def test_city_lane_loss_stop_disabled_keeps_last_steering_and_speed(self):
        config = make_config(CITY_LANE_SAFETY_STOP_ENABLED=False)
        policy = PhysicalLanePolicy(config)
        camera = SimpleNamespace(
            last_capture_valid=True,
            last_capture_at=time.monotonic() - 0.01,
            frame_sequence=1,
        )
        control = SimpleNamespace(last_angle=108)

        limit, state, reason = policy.evaluate(
            {
                "lane_type": "none",
                "perception_valid": False,
                "perception_quality": 0.0,
                "observed_lane_boundaries": 0,
                "line_tracking": {"state": "DISABLED"},
            },
            camera,
            control,
            175,
        )

        self.assertEqual((limit, state), (175, "LANE_GUARD_DISABLED"))
        self.assertIn("lane-loss STOP/automatic resume is disabled", reason)
        self.assertFalse(policy.last_diagnostics["lane_safety_stop_enabled"])
        self.assertFalse(policy.last_diagnostics["lane_policy_valid"])
        self.assertEqual(policy.last_diagnostics["steering_fallback"], "last_acknowledged_or_center")

    def test_race_lane_stop_can_be_disabled_with_a_conservative_pwm_cap(self):
        config = make_config(MODE="race", RACE_LANE_SAFETY_STOP_ENABLED=False, SPEED=255)
        policy = PhysicalLanePolicy(config)
        camera = SimpleNamespace(
            last_capture_valid=True,
            last_capture_at=time.monotonic() - 0.01,
            frame_sequence=1,
        )
        limit, state, reason = policy.evaluate(
            {
                "lane_type": "none",
                "perception_valid": False,
                "perception_quality": 0.0,
                "observed_lane_boundaries": 0,
                "line_tracking": {"state": "DISABLED"},
            }, camera, SimpleNamespace(last_angle=107), 255,
        )
        self.assertEqual((limit, state), (80, "LANE_GUARD_DISABLED"))
        self.assertIn("lane-loss STOP/automatic resume is disabled", reason)
        self.assertFalse(policy.last_diagnostics["lane_safety_stop_enabled"])
        self.assertEqual(policy.last_diagnostics["lane_safety_disabled_speed_cap"], 80)

    def test_disabling_race_lane_stop_does_not_disable_stale_frame_stop(self):
        config = make_config(MODE="race", RACE_LANE_SAFETY_STOP_ENABLED=False)
        policy = PhysicalLanePolicy(config)
        camera = SimpleNamespace(
            last_capture_valid=True,
            last_capture_at=time.monotonic() - 1.0,
            frame_sequence=1,
        )
        limit, state, reason = policy.evaluate(
            valid_lane_result(), camera, SimpleNamespace(last_angle=95), 255
        )
        self.assertEqual((limit, state), (0, "SAFE_STOP"))
        self.assertEqual(reason, "camera frame is invalid or stale")

    def test_fresh_two_boundary_result_is_accepted(self):
        now = time.monotonic()
        camera = SimpleNamespace(
            last_capture_valid=True,
            last_capture_at=now - 0.01,
            frame_sequence=1,
        )
        control = SimpleNamespace(last_angle=95)
        policy = PhysicalLanePolicy(make_config())

        limit, state, reason = policy.evaluate(
            valid_lane_result(), camera, control, 175
        )

        self.assertEqual(state, "FULL_LANE")
        self.assertEqual(limit, 10)
        self.assertEqual(reason, "two fresh observed lane boundaries")
        self.assertLess(policy.last_diagnostics["frame_age_ms"], 250)
        self.assertEqual(policy.last_diagnostics["observed_lane_boundaries"], 2)

    def test_zero_configured_speed_is_idle_not_safe_stop(self):
        now = time.monotonic()
        camera = SimpleNamespace(
            last_capture_valid=True,
            last_capture_at=now - 0.01,
            frame_sequence=21,
        )
        policy = PhysicalLanePolicy(make_config())

        limit, state, reason = policy.evaluate(
            valid_lane_result(), camera, SimpleNamespace(last_angle=95), 0
        )

        self.assertEqual((limit, state), (0, "ZERO_SPEED"))
        self.assertIn("throttle remains neutral", reason)
        self.assertEqual(policy.last_diagnostics["target_speed_limit"], 0)

    def test_stale_frame_exposes_exact_safe_stop_reason_and_age(self):
        now = time.monotonic()
        camera = SimpleNamespace(
            last_capture_valid=True,
            last_capture_at=now - 0.8,
            frame_sequence=2,
        )
        policy = PhysicalLanePolicy(make_config())

        limit, state, reason = policy.evaluate(
            valid_lane_result(), camera, SimpleNamespace(last_angle=95), 175
        )

        self.assertEqual((limit, state), (0, "SAFE_STOP"))
        self.assertEqual(reason, "camera frame is invalid or stale")
        self.assertGreater(policy.last_diagnostics["frame_age_ms"], 250)
        self.assertEqual(policy.last_diagnostics["lane_type"], "both")
        self.assertTrue(policy.last_diagnostics["perception_valid"])

    def test_policy_health_snapshot_is_logged_and_keeps_reason(self):
        config = make_config()
        robot = SimpleNamespace(
            camera=SimpleNamespace(
                last_capture_valid=True,
                last_capture_at=time.monotonic() - 1.0,
                frame_sequence=3,
            ),
            control=SimpleNamespace(last_angle=95),
        )

        with self.assertLogs(
            "controller.physical_lane_policy", level="WARNING"
        ) as captured:
            limit, state = apply_physical_lane_policy(
                robot, config, valid_lane_result(), 175
            )

        self.assertTrue(any("camera frame is invalid or stale" in line for line in captured.output))
        self.assertEqual((limit, state), (0, "SAFE_STOP"))
        self.assertEqual(
            config.physical_lane_health["reason"],
            "camera frame is invalid or stale",
        )
        self.assertIsNotNone(config.physical_lane_health["frame_age_ms"])
        self.assertEqual(config.physical_lane_health["max_frame_age_ms"], 250.0)

    def test_single_temporary_lane_dropout_uses_acknowledged_steering(self):
        config = make_config()
        policy = PhysicalLanePolicy(config)
        control = SimpleNamespace(last_angle=95)
        first_now = time.monotonic()
        camera = SimpleNamespace(
            last_capture_valid=True,
            last_capture_at=first_now - 0.005,
            frame_sequence=10,
        )
        policy.evaluate(valid_lane_result(), camera, control, 175)

        second_now = time.monotonic()
        camera.last_capture_at = second_now - 0.005
        camera.frame_sequence = 11
        with patch("controller.physical_lane_policy.time.monotonic", return_value=second_now):
            limit, state, _reason = policy.evaluate(
                {
                    "lane_type": "none",
                    "perception_valid": False,
                    "observed_lane_boundaries": 0,
                },
                camera,
                control,
                175,
            )

        self.assertEqual(state, "SHORT_TEMPORARY_LOSS")
        self.assertEqual(limit, 20)
        self.assertIsNotNone(policy.last_diagnostics["lane_loss_age_ms"])

    def test_pulse_recovery_uses_encoder_distance_and_last_acknowledged_angle(self):
        config = make_config(LANE_LOSS_PULSE_RECOVERY_ENABLED=True)
        policy = PhysicalLanePolicy(config)
        control = SimpleNamespace(last_angle=104)
        first_now = 100.0
        camera = SimpleNamespace(
            last_capture_valid=True,
            last_capture_at=first_now - 0.005,
            frame_sequence=1,
        )
        with patch("controller.physical_lane_policy.time.monotonic", return_value=first_now):
            policy.evaluate(valid_lane_result(), camera, control, 175)

        loss_now = 100.3
        camera.last_capture_at = loss_now - 0.005
        camera.frame_sequence = 2
        with patch("controller.physical_lane_policy.time.monotonic", return_value=loss_now):
            limit, state, reason = policy.evaluate(
                {
                    "lane_type": "none",
                    "perception_valid": False,
                    "observed_lane_boundaries": 0,
                },
                camera,
                control,
                175,
            )

        self.assertEqual((limit, state), (80, "PULSE_RECOVERY"))
        self.assertIn("last acknowledged steering angle", reason)
        self.assertEqual(policy.last_diagnostics["steering_fallback"], "last_acknowledged")
        self.assertEqual(policy.last_diagnostics["pulse_recovery_target"], 20)

    def test_pulse_recovery_never_starts_before_first_valid_lane(self):
        config = make_config(LANE_LOSS_PULSE_RECOVERY_ENABLED=True)
        policy = PhysicalLanePolicy(config)
        camera = SimpleNamespace(
            last_capture_valid=True,
            last_capture_at=100.0,
            frame_sequence=1,
        )
        with patch("controller.physical_lane_policy.time.monotonic", return_value=100.01):
            limit, state, reason = policy.evaluate(
                {
                    "lane_type": "none",
                    "perception_valid": False,
                    "observed_lane_boundaries": 0,
                },
                camera,
                SimpleNamespace(last_angle=95),
                175,
            )
        self.assertEqual((limit, state), (0, "SAFE_STOP"))
        self.assertIn("lane geometry is unavailable", reason)

    def test_city_legacy_continue_option_cannot_bypass_lane_loss_timeout(self):
        config = make_config(
            CITY_CONTINUE_ON_LANE_LOSS=True,
            LANE_LOSS_SPEED_FACTOR=0.25,
        )
        policy = PhysicalLanePolicy(config)
        control = SimpleNamespace(last_angle=112)
        first_now = time.monotonic()
        camera = SimpleNamespace(
            last_capture_valid=True,
            last_capture_at=first_now - 0.005,
            frame_sequence=1,
        )

        with patch("controller.physical_lane_policy.time.monotonic", return_value=first_now):
            policy.evaluate(valid_lane_result(), camera, control, 175)

        # Fresh camera frames do not make absent lane geometry safe. The legacy
        # City setting must not extend operation beyond the bounded recovery.
        loss_now = first_now + 2.0
        camera.last_capture_at = loss_now - 0.005
        camera.frame_sequence = 2
        with patch("controller.physical_lane_policy.time.monotonic", return_value=loss_now):
            limit, state, reason = policy.evaluate(
                {
                    "lane_type": "none",
                    "perception_valid": False,
                    "observed_lane_boundaries": 0,
                },
                camera,
                control,
                175,
            )

        self.assertEqual((limit, state), (0, "SAFE_STOP"))
        self.assertEqual(reason, "lane loss exceeded its bounded recovery interval")
        self.assertFalse(policy.last_diagnostics.get("lane_loss_unbounded", False))

    def test_city_continue_option_extends_dropout_grace_at_reduced_speed(self):
        config = make_config(CITY_CONTINUE_ON_LANE_LOSS=True)
        policy = PhysicalLanePolicy(config)
        control = SimpleNamespace(last_angle=104)
        first_now = 100.0
        camera = SimpleNamespace(
            last_capture_valid=True,
            last_capture_at=first_now - 0.005,
            frame_sequence=1,
        )
        with patch("controller.physical_lane_policy.time.monotonic", return_value=first_now):
            policy.evaluate(valid_lane_result(), camera, control, 175)

        # The frame stream is still fresh, but lane markings have temporarily
        # disappeared for longer than the strict default 250 ms budget.
        loss_now = 100.7
        camera.last_capture_at = loss_now - 0.005
        camera.frame_sequence = 2
        with patch("controller.physical_lane_policy.time.monotonic", return_value=loss_now):
            limit, state, _reason = policy.evaluate(
                {
                    "lane_type": "none",
                    "perception_valid": False,
                    "observed_lane_boundaries": 0,
                },
                camera,
                control,
                175,
            )

        self.assertEqual((limit, state), (20, "SHORT_TEMPORARY_LOSS"))
        self.assertEqual(policy.last_diagnostics["lane_loss_limit_ms"], 1000.0)
        self.assertTrue(policy.last_diagnostics["city_bounded_continue_enabled"])
        self.assertEqual(policy.last_diagnostics["steering_fallback"], "last_acknowledged")

    def test_city_legacy_continue_option_cannot_start_without_first_lane(self):
        config = make_config(CITY_CONTINUE_ON_LANE_LOSS=True)
        policy = PhysicalLanePolicy(config)
        control = SimpleNamespace(last_angle=None, current_angle=95)
        now = time.monotonic()
        camera = SimpleNamespace(
            last_capture_valid=True,
            last_capture_at=now - 0.005,
            frame_sequence=1,
        )

        limit, state, reason = policy.evaluate(
            {
                "lane_type": "none",
                "perception_valid": False,
                "observed_lane_boundaries": 0,
            },
            camera,
            control,
            175,
        )

        self.assertEqual((limit, state), (0, "SAFE_STOP"))
        self.assertIn("no valid lane has been acquired yet", reason)
        self.assertIn("after the first valid lane observation", reason)

    def test_relaxed_perception_test_allows_startup_without_lane_at_capped_speed(self):
        config = make_config(
            CITY_RELAXED_PERCEPTION_TEST=True,
            CITY_TEST_SPEED_LIMIT=80,
            CITY_TEST_FALLBACK_SPEED=40,
        )
        policy = PhysicalLanePolicy(config)
        camera = SimpleNamespace(
            last_capture_valid=True,
            last_capture_at=time.monotonic() - 0.005,
            frame_sequence=1,
        )
        control = SimpleNamespace(last_angle=104, current_angle=95)

        limit, state, reason = policy.evaluate(
            {
                "lane_type": "none",
                "perception_valid": False,
                "perception_quality": 0.0,
                "observed_lane_boundaries": 0,
            },
            camera,
            control,
            175,
        )

        self.assertEqual((limit, state), (40, "TEST_DEGRADED"))
        self.assertIn("last acknowledged steering angle", reason)
        self.assertTrue(policy.last_diagnostics["relaxed_perception_test"])
        self.assertEqual(
            policy.last_diagnostics["fallback_steering"],
            "last_acknowledged_or_center",
        )

    def test_relaxed_perception_test_does_not_bypass_stale_camera_guard(self):
        config = make_config(CITY_RELAXED_PERCEPTION_TEST=True)
        policy = PhysicalLanePolicy(config)
        camera = SimpleNamespace(
            last_capture_valid=True,
            last_capture_at=time.monotonic() - 1.0,
            frame_sequence=2,
        )

        limit, state, reason = policy.evaluate(
            {
                "lane_type": "none",
                "perception_valid": False,
                "perception_quality": 0.0,
                "observed_lane_boundaries": 0,
            },
            camera,
            SimpleNamespace(last_angle=95, current_angle=95),
            175,
        )

        self.assertEqual((limit, state), (0, "SAFE_STOP"))
        self.assertEqual(reason, "camera frame is invalid or stale")

    def test_city_lane_loss_option_off_keeps_bounded_safe_stop(self):
        config = make_config(CITY_CONTINUE_ON_LANE_LOSS=False)
        policy = PhysicalLanePolicy(config)
        control = SimpleNamespace(last_angle=95)
        first_now = time.monotonic()
        camera = SimpleNamespace(
            last_capture_valid=True,
            last_capture_at=first_now - 0.005,
            frame_sequence=1,
        )
        with patch("controller.physical_lane_policy.time.monotonic", return_value=first_now):
            policy.evaluate(valid_lane_result(), camera, control, 175)

        loss_now = first_now + 1.0
        camera.last_capture_at = loss_now - 0.005
        camera.frame_sequence = 2
        with patch("controller.physical_lane_policy.time.monotonic", return_value=loss_now):
            limit, state, reason = policy.evaluate(
                {
                    "lane_type": "none",
                    "perception_valid": False,
                    "observed_lane_boundaries": 0,
                },
                camera,
                control,
                175,
            )
        self.assertEqual((limit, state), (0, "SAFE_STOP"))
        self.assertEqual(reason, "lane loss exceeded its bounded recovery interval")


class PerceptionSafetyStopLatchTests(unittest.TestCase):
    def make_runtime(self, **control_options):
        control = FakeControl(**control_options)
        runtime = FakePhysicalRuntime(make_config(), control)
        return runtime, control

    def test_recoverable_frame_rejection_latches_safe_stop_and_returns_to_loop(self):
        runtime, control = self.make_runtime()
        runtime._detect_lane = lambda _frame, _debug=None: (
            (_ for _ in ()).throw(
                PerceptionFrameRejected("source_age_exceeded", sequence=12)
            )
        )

        result = runtime._detect_lane_or_hold(object())

        self.assertIsNone(result)
        self.assertTrue(control.motion_inhibited)
        self.assertEqual(control.stop_calls, ["perception_safety_stop"])
        self.assertIn(
            ("perception_frame_rejected", True),
            [(name, active) for name, active, _ in runtime.runtime_faults],
        )

        runtime._detect_lane = lambda _frame, _debug=None: valid_lane_result()
        recovered = runtime._detect_lane_or_hold(object())

        self.assertTrue(recovered["perception_valid"])
        self.assertIn(
            ("perception_frame_rejected", False),
            [(name, active) for name, active, _ in runtime.runtime_faults],
        )
        # The perception STOP latch itself remains in place for the existing
        # physical lane-policy release path; a valid detection alone is not
        # allowed to clear the actuator inhibit here.
        self.assertTrue(control.motion_inhibited)

    def test_relaxed_city_test_mode_uses_fresh_camera_fallback_on_lane_timeout(self):
        runtime, control = self.make_runtime()
        runtime.config.CITY_RELAXED_PERCEPTION_TEST = True
        runtime.camera = SimpleNamespace(
            last_capture_valid=True,
            last_capture_at=time.monotonic() - 0.01,
        )
        runtime._detect_lane = lambda _frame, _debug=None: (
            (_ for _ in ()).throw(
                PerceptionRequestTimeout(sequence=17, timeout_s=2.0)
            )
        )

        result = runtime._detect_lane_or_hold(object())

        self.assertEqual(result["lane_type"], "none")
        self.assertEqual(result["diagnostic_status"], "city_relaxed_perception_test_fallback")
        self.assertEqual(result["steering_angle"], control.last_angle)
        self.assertEqual(control.stop_calls, [])
        self.assertFalse(control.motion_inhibited)

    def test_relaxed_city_test_mode_does_not_fallback_on_stale_camera_frame(self):
        runtime, control = self.make_runtime()
        runtime.config.CITY_RELAXED_PERCEPTION_TEST = True
        runtime.camera = SimpleNamespace(
            last_capture_valid=True,
            last_capture_at=time.monotonic() - 1.0,
        )
        runtime._detect_lane = lambda _frame, _debug=None: (
            (_ for _ in ()).throw(
                PerceptionRequestTimeout(sequence=18, timeout_s=2.0)
            )
        )

        result = runtime._detect_lane_or_hold(object())

        self.assertIsNone(result)
        self.assertTrue(control.motion_inhibited)
        self.assertEqual(control.stop_calls, ["perception_safety_stop"])

    def test_typed_request_timeout_latches_safe_stop(self):
        runtime, control = self.make_runtime()
        runtime._detect_lane = lambda _frame, _debug=None: (
            (_ for _ in ()).throw(
                PerceptionRequestTimeout(sequence=17, timeout_s=2.0)
            )
        )

        self.assertIsNone(runtime._detect_lane_or_hold(object()))
        self.assertTrue(control.motion_inhibited)
        self.assertEqual(control.stop_calls, ["perception_safety_stop"])
        self.assertIn(
            ("perception_request_timeout", True),
            [(name, active) for name, active, _ in runtime.runtime_faults],
        )

    def test_runtime_error_containing_timeout_words_is_not_downgraded(self):
        runtime, control = self.make_runtime()
        runtime._detect_lane = lambda _frame, _debug=None: (
            (_ for _ in ()).throw(
                RuntimeError("request timed out in an unrelated detector callback")
            )
        )

        with self.assertRaisesRegex(RuntimeError, "unrelated detector callback"):
            runtime._detect_lane_or_hold(object())

        self.assertEqual(control.stop_calls, [])
        self.assertFalse(control.motion_inhibited)

    def test_untyped_timeout_error_is_not_downgraded_to_middleware_timeout(self):
        runtime, control = self.make_runtime()
        runtime._detect_lane = lambda _frame, _debug=None: (
            (_ for _ in ()).throw(TimeoutError("camera read timeout"))
        )

        with self.assertRaisesRegex(TimeoutError, "camera read timeout"):
            runtime._detect_lane_or_hold(object())

        self.assertEqual(control.stop_calls, [])
        self.assertFalse(control.motion_inhibited)

    def test_unexpected_runtime_error_is_not_downgraded_to_frame_rejection(self):
        runtime, _control = self.make_runtime()
        runtime._detect_lane = lambda _frame, _debug=None: (
            (_ for _ in ()).throw(RuntimeError("unexpected detector programming error"))
        )
        with self.assertRaisesRegex(RuntimeError, "unexpected detector programming error"):
            runtime._detect_lane_or_hold(object())

    def test_repeated_safe_stop_frames_do_not_reissue_stop(self):
        runtime, control = self.make_runtime()

        self.assertTrue(runtime._maintain_perception_safety_stop())
        self.assertTrue(runtime._maintain_perception_safety_stop())

        self.assertEqual(control.stop_calls, ["perception_safety_stop"])
        self.assertEqual([call[0] for call in control.inhibit_calls], [True, True])
        self.assertTrue(control.motion_inhibited)

    def test_firmware_direct_start_fault_blocks_automatic_perception_resume(self):
        runtime, control = self.make_runtime(firmware_faults=["direct_motor_start"])
        self.assertTrue(runtime._maintain_perception_safety_stop())

        self.assertFalse(runtime._release_perception_safety_stop())

        self.assertTrue(control.motion_inhibited)
        self.assertFalse(any(not inhibited for inhibited, _reason in control.inhibit_calls))
        self.assertTrue(
            any(
                name == "firmware_safety_latch" and active
                for name, active, _message in runtime.runtime_faults
            )
        )

    def test_motion_is_released_only_when_lane_policy_recovers(self):
        runtime, control = self.make_runtime()
        self.assertTrue(runtime._maintain_perception_safety_stop())

        self.assertTrue(runtime._release_perception_safety_stop())

        self.assertEqual(
            [call[0] for call in control.inhibit_calls],
            [True, False],
        )
        self.assertFalse(control.motion_inhibited)
        self.assertFalse(runtime._perception_safety_stop_active)
        self.assertTrue(runtime._release_perception_safety_stop())

    def test_new_serial_generation_requires_a_fresh_stop_acknowledgement(self):
        runtime, control = self.make_runtime()
        self.assertTrue(runtime._maintain_perception_safety_stop())

        control.connection.connection_generation = 2
        self.assertTrue(runtime._maintain_perception_safety_stop())

        self.assertEqual(
            control.stop_calls,
            ["perception_safety_stop", "perception_safety_stop"],
        )
        self.assertEqual(runtime._perception_safety_stop_generation, 2)

    def test_unacknowledged_stop_retries_are_rate_limited(self):
        runtime, control = self.make_runtime(stop_result=False)

        with patch("modes.physical_runtime.time.monotonic", return_value=10.0):
            self.assertFalse(runtime._maintain_perception_safety_stop())
        with patch("modes.physical_runtime.time.monotonic", return_value=10.1):
            self.assertFalse(runtime._maintain_perception_safety_stop())

        self.assertEqual(control.stop_calls, ["perception_safety_stop"])

        control.stop_result = True
        with patch("modes.physical_runtime.time.monotonic", return_value=10.3):
            self.assertTrue(runtime._maintain_perception_safety_stop())
        self.assertEqual(
            control.stop_calls,
            ["perception_safety_stop", "perception_safety_stop"],
        )

    def test_no_arduino_still_latches_and_releases_the_python_gate(self):
        runtime, control = self.make_runtime(without_arduino=True)

        self.assertTrue(runtime._maintain_perception_safety_stop())
        self.assertEqual(control.stop_calls, [])
        self.assertTrue(runtime._release_perception_safety_stop())
        self.assertFalse(control.motion_inhibited)


class MotorInterlockRecoveryTests(unittest.TestCase):
    def make_runtime(self):
        control = FakeControl()
        runtime = FakePhysicalRuntime(make_config(), control)
        return runtime, control

    def test_front_sensor_block_does_not_latch_generic_actuator_stop(self):
        runtime, control = self.make_runtime()
        control.last_motor_interlock = "front_sensor"

        self.assertFalse(
            handle_motor_command_result(runtime, runtime.config, False)
        )

        self.assertEqual(runtime.config.RUN_LVL, "MOVE")
        self.assertFalse(control.motion_inhibited)
        self.assertEqual(control.stop_calls, [])
        self.assertEqual(
            runtime.runtime_faults[-1][0:2],
            ("front_sensor_interlock", True),
        )
        self.assertFalse(
            any(name == "actuator_command" and active
                for name, active, _message in runtime.runtime_faults)
        )

    def test_deferred_sequence_command_does_not_clear_existing_interlock_fault(self):
        runtime, control = self.make_runtime()
        control._last_command_deferred = True

        self.assertTrue(
            handle_motor_command_result(runtime, runtime.config, True)
        )
        self.assertEqual(runtime.runtime_faults, [])
        self.assertEqual(control.stop_calls, [])

    def test_front_sensor_interlock_clears_after_motor_acknowledgement(self):
        runtime, control = self.make_runtime()
        control.last_motor_interlock = "front_sensor"
        handle_motor_command_result(runtime, runtime.config, False)

        control.last_motor_interlock = None
        self.assertTrue(
            handle_motor_command_result(runtime, runtime.config, True)
        )

        self.assertEqual(
            runtime.runtime_faults[-1][0:2],
            ("front_sensor_interlock", False),
        )
        self.assertFalse(control.motion_inhibited)
        self.assertEqual(control.stop_calls, [])

    def test_other_motor_failure_keeps_the_existing_fail_safe_latch(self):
        runtime, control = self.make_runtime()
        control.last_motor_interlock = None

        self.assertFalse(
            handle_motor_command_result(runtime, runtime.config, False)
        )

        self.assertEqual(runtime.config.RUN_LVL, "STOP")
        self.assertTrue(control.motion_inhibited)
        self.assertEqual(control.stop_calls, ["actuator_command"])
        self.assertTrue(
            any(name == "actuator_command" and active
                for name, active, _message in runtime.runtime_faults)
        )


class CrosswalkPerceptionGateTests(unittest.TestCase):
    def make_runtime(self, *, gate_release=True):
        from modes.city.behaviors.crosswalk import CrosswalkBehaviorMixin

        events = []

        class FakeControl:
            def __init__(self):
                self.connection = SimpleNamespace(connection_generation=7)

            def record_event(self, *_args, **_kwargs):
                events.append("record_event")

            def release_motion(self):
                events.append("firmware_motion_release")
                return True

            def forward_pulse(self, *_args, **_kwargs):
                events.append("pulse")
                return True

        class FakeCrosswalkRuntime(CrosswalkBehaviorMixin):
            def __init__(self):
                self.control = FakeControl()
                self.crosswalk_time_start = time.monotonic() - 1.0
                self.last_tag = None
                self._crosswalk_hardcode_sent = False
                self.failures = []

            def _shutdown_requested(self):
                return False

            def _release_perception_safety_stop(self):
                events.append("perception_gate_release")
                return gate_release

            def _fail_crosswalk_hardcode(self, reason):
                self.failures.append(reason)

        return FakeCrosswalkRuntime(), events

    def test_perception_gate_releases_before_crosswalk_motion_and_pulse(self):
        import modes.city.config_city as city_config

        runtime, events = self.make_runtime()
        with patch.object(city_config, "CROSSWALK_SLEEP", 0.0), patch.object(
            city_config, "TRAFFIC_LIGHTS_ENABLED", False
        ):
            runtime.check_crosswalk()

        self.assertEqual(events[0], "perception_gate_release")
        self.assertLess(
            events.index("perception_gate_release"),
            events.index("firmware_motion_release"),
        )
        self.assertLess(
            events.index("firmware_motion_release"),
            events.index("pulse"),
        )
        self.assertTrue(runtime._crosswalk_hardcode_sent)

    def test_crosswalk_route_waits_when_perception_gate_cannot_release(self):
        import modes.city.config_city as city_config

        runtime, events = self.make_runtime(gate_release=False)
        with patch.object(city_config, "CROSSWALK_SLEEP", 0.0), patch.object(
            city_config, "TRAFFIC_LIGHTS_ENABLED", False
        ):
            runtime.check_crosswalk()

        self.assertEqual(events, ["perception_gate_release"])
        self.assertFalse(runtime._crosswalk_hardcode_sent)
        self.assertEqual(runtime.failures, [])


if __name__ == "__main__":
    unittest.main()
