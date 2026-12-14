import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PYTHON_ROOT = Path(__file__).resolve().parents[1]
if str(PYTHON_ROOT) not in sys.path:
    sys.path.insert(0, str(PYTHON_ROOT))

from controller.physical_lane_policy import (
    PhysicalLanePolicy,
    apply_physical_lane_policy,
)
from modes.physical_runtime import PhysicalModeRuntimeMixin


def make_config(**overrides):
    values = {
        "LANE_FRAME_MAX_AGE": 0.25,
        "LANE_LOSS_MAX_SECONDS": 0.20,
        "LANE_SINGLE_SPEED_FACTOR": 0.5,
        "LANE_LOSS_SPEED_FACTOR": 0.25,
        "LANE_RECOVERY_SPEED_STEP": 10,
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
    def __init__(self, *, without_arduino=False, stop_result=True, release_result=True):
        self.without_arduino = without_arduino
        self.connection = SimpleNamespace(
            connected=not without_arduino,
            connection_generation=1,
        )
        self.stop_result = stop_result
        self.release_result = release_result
        self.motion_inhibited = False
        self.inhibit_calls = []
        self.stop_calls = []

    def set_motion_inhibited(self, inhibited, reason=None):
        self.inhibit_calls.append((bool(inhibited), reason))
        if not inhibited and not self.release_result:
            return False
        self.motion_inhibited = bool(inhibited)
        return True

    def stop(self, reason=None):
        self.stop_calls.append(reason)
        return self.stop_result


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


class PerceptionSafetyStopLatchTests(unittest.TestCase):
    def make_runtime(self, **control_options):
        control = FakeControl(**control_options)
        runtime = FakePhysicalRuntime(make_config(), control)
        return runtime, control

    def test_repeated_safe_stop_frames_do_not_reissue_stop(self):
        runtime, control = self.make_runtime()

        self.assertTrue(runtime._maintain_perception_safety_stop())
        self.assertTrue(runtime._maintain_perception_safety_stop())

        self.assertEqual(control.stop_calls, ["perception_safety_stop"])
        self.assertEqual([call[0] for call in control.inhibit_calls], [True, True])
        self.assertTrue(control.motion_inhibited)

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

    def test_no_arduino_still_latches_and_releases_the_python_gate(self):
        runtime, control = self.make_runtime(without_arduino=True)

        self.assertTrue(runtime._maintain_perception_safety_stop())
        self.assertEqual(control.stop_calls, [])
        self.assertTrue(runtime._release_perception_safety_stop())
        self.assertFalse(control.motion_inhibited)


if __name__ == "__main__":
    unittest.main()
