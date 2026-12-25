"""Fault-path tracing for Race adaptive obstacle safety overrides."""
import unittest
from types import SimpleNamespace

from middleware import FrameKey, MiddlewareContext
from modes.race.behaviors.obstacle_avoidance import RaceObstacleBehaviorMixin


class _Probe(RaceObstacleBehaviorMixin):
    def __init__(self, context, frame_key=None):
        self._perception_middleware = SimpleNamespace(
            closed=False, context=context, trace=context.trace
        )
        self.control = SimpleNamespace(motion_inhibited=True)
        self.camera = SimpleNamespace(frame_sequence=64)
        self._frame_key = frame_key

    def _current_camera_frame_key(self):
        return dict(self._frame_key) if self._frame_key is not None else None


class AdaptiveObstacleOverrideTraceTests(unittest.TestCase):
    def test_external_fail_closed_override_is_separate_from_update_decision(self):
        context = MiddlewareContext(trace_mode="detailed")
        self.addCleanup(context.shutdown)
        frame_key = FrameKey("race", "camera-epoch", 64).as_dict()
        probe = _Probe(context, frame_key)

        recorded = probe._trace_adaptive_obstacle_override(
            "serial reconnect requires fresh initialization",
            source="serial_reconnect",
        )

        self.assertTrue(recorded)
        event = context.trace.snapshot()["events"][-1]
        self.assertEqual(event["event"], "obstacle_planner_decision")
        self.assertEqual(event["frame"], frame_key)
        self.assertEqual(event["stage"], "adaptive_obstacle_override")
        self.assertEqual(event["outcome"], "SAFE_STOP")
        self.assertEqual(event["details"]["frame_role"], "mode_safety_override")
        self.assertEqual(event["details"]["source"], "serial_reconnect")
        self.assertTrue(event["details"]["motion_inhibited"])

    def test_override_does_not_infer_a_frame_key_from_sensor_state(self):
        context = MiddlewareContext(trace_mode="detailed")
        self.addCleanup(context.shutdown)
        probe = _Probe(context, None)

        self.assertTrue(probe._trace_adaptive_obstacle_override(
            "lane perception unavailable",
            source="lane_perception_unavailable",
        ))
        event = context.trace.snapshot()["events"][-1]
        self.assertIsNone(event["frame"])
        self.assertFalse(event["details"]["camera_key_available"])
        self.assertEqual(event["details"]["camera_frame_token"], 64)


if __name__ == "__main__":
    unittest.main()
