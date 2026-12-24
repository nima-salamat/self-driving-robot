"""World-state and odometry TF integration tests."""
import math
import time
from types import SimpleNamespace
import unittest

from middleware import MiddlewareContext
from middleware.adapters.runtime_state import RuntimeStateSnapshotNode


class _FakeController:
    def __init__(self):
        self.connection = SimpleNamespace(
            connected=True,
            enabled=True,
            connection_generation=4,
            last_stop_acknowledged=True,
        )
        self.motion_inhibited = True
        self.motion_inhibit_reason = "test_safe_hold"

    def hardware_ready(self):
        return True

    def firmware_safety_faults(self):
        return []


class _FakeOdometry:
    max_sample_age_s = 0.5

    def __init__(self):
        self.value = {
            "valid": True,
            "reason": "continuous signed-pulse estimate",
            "trajectory_available": True,
            "signed_pulses": 120,
            "travel_cm": 84.0,
            "signed_distance_cm": 72.0,
            "x_cm": 123.0,
            "y_cm": -45.0,
            "heading_rad": math.pi / 2.0,
            "sample_age_s": 0.05,
            "sample_timestamp_ns": time.monotonic_ns() - 50_000_000,
        }

    def snapshot(self):
        return dict(self.value)


class RuntimeWorldStateTests(unittest.TestCase):
    def make_runtime(self):
        context = MiddlewareContext()
        controller = _FakeController()
        odometry = _FakeOdometry()
        published_odometry = []
        node = context.create_node(
            "state_snapshot",
            node_class=RuntimeStateSnapshotNode,
            node_options={"controller": controller, "odometry": odometry},
        )
        context.start()
        original_publish = node.odometry_publisher.publish
        node.odometry_publisher.publish = lambda message: (
            published_odometry.append(message),
            original_publish(message),
        )[1]
        node._test_published_odometry = published_odometry
        self.addCleanup(context.shutdown)
        return context, node, odometry

    def test_safety_and_odometry_are_stored_and_pose_is_published_to_tf(self):
        context, node, odometry = self.make_runtime()

        node._publish_snapshots()

        self.assertEqual(len(node._test_published_odometry), 1)
        message = node._test_published_odometry[0]
        self.assertEqual(
            message.sample_timestamp_ns,
            odometry.value["sample_timestamp_ns"],
        )
        self.assertGreater(
            message.header.timestamp_ns,
            message.sample_timestamp_ns,
        )

        version, state = context.state.snapshot()
        self.assertEqual(version, 1)
        self.assertTrue(state["safety/status"]["motion_inhibited"])
        self.assertTrue(state["safety/status"]["stop_acknowledged"])
        self.assertEqual(
            state["safety/status"]["connection_generation"],
            4,
        )
        self.assertTrue(state["state/odometry"]["valid"])
        self.assertEqual(state["state/odometry"]["signed_pulses"], 120)
        self.assertEqual(
            state["state/odometry"]["sample_timestamp_ns"],
            odometry.value["sample_timestamp_ns"],
        )

        transform = context.transforms.lookup("odom", "base_link")
        self.assertAlmostEqual(transform.translation[0], 1.23)
        self.assertAlmostEqual(transform.translation[1], -0.45)
        self.assertAlmostEqual(transform.translation[2], 0.0)
        self.assertAlmostEqual(
            2.0 * math.atan2(
                transform.rotation_xyzw[2],
                transform.rotation_xyzw[3],
            ),
            math.pi / 2.0,
        )
        self.assertEqual(
            context.metrics.snapshot()["counters"].get("world_model.tf_updates", 0),
            1,
        )

    def test_invalid_or_stale_odometry_removes_last_dynamic_transform(self):
        context, node, odometry = self.make_runtime()
        node._publish_snapshots()
        context.transforms.lookup("odom", "base_link")

        odometry.value["sample_age_s"] = 1.2
        odometry.value["valid"] = False
        odometry.value["reason"] = "encoder telemetry is stale"
        node._publish_snapshots()

        _version, state = context.state.snapshot()
        self.assertFalse(state["state/odometry"]["valid"])
        with self.assertRaises(LookupError):
            context.transforms.lookup("odom", "base_link")
        self.assertEqual(
            context.metrics.snapshot()["counters"].get(
                "world_model.tf_invalidated", 0
            ),
            1,
        )

    def test_deactivation_invalidates_retained_state_and_dynamic_transform(self):
        context, node, _ = self.make_runtime()
        node._publish_snapshots()
        context.transforms.lookup("odom", "base_link")

        node.deactivate()

        with self.assertRaises(LookupError):
            context.transforms.lookup("odom", "base_link")
        _version, state = context.state.snapshot()
        self.assertFalse(state["safety/status"]["valid"])
        self.assertTrue(state["safety/status"]["motion_inhibited"])
        self.assertFalse(state["safety/status"]["actuator_ready"])
        self.assertFalse(state["safety/status"]["stop_acknowledged"])
        self.assertEqual(
            state["safety/status"]["inhibit_reason"],
            "runtime_state_node_inactive",
        )
        self.assertFalse(state["state/odometry"]["valid"])
        self.assertIsNone(state["state/odometry"]["sample_timestamp_ns"])
        self.assertIsNone(state["state/odometry"]["x_cm"])

        # Reactivation must restore fresh values and rebuild dynamic TF.
        node.activate()
        node._publish_snapshots()
        self.assertTrue(context.state.get("state/odometry")["valid"])
        context.transforms.lookup("odom", "base_link")

    def test_unavailable_uncalibrated_pose_never_creates_tf(self):
        context, node, odometry = self.make_runtime()
        odometry.value["trajectory_available"] = False
        odometry.value["x_cm"] = None
        odometry.value["y_cm"] = None
        odometry.value["heading_rad"] = None

        node._publish_snapshots()

        with self.assertRaises(LookupError):
            context.transforms.lookup("odom", "base_link")
        _version, state = context.state.snapshot()
        self.assertFalse(state["state/odometry"]["trajectory_available"])


if __name__ == "__main__":
    unittest.main()
