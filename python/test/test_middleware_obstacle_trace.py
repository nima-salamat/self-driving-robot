"""Metadata-only trace coverage for adaptive Race obstacle decisions."""
import unittest
from types import SimpleNamespace

from middleware import FrameKey, MiddlewareContext
from modes.race.behaviors.obstacle_avoidance import RaceObstacleBehaviorMixin


class _ObstacleTraceProbe(RaceObstacleBehaviorMixin):
    def __init__(self, context, frame_key):
        self._perception_middleware = SimpleNamespace(
            closed=False,
            context=context,
            trace=context.trace,
        )
        self.frame_key = frame_key

    def _current_camera_frame_key(self):
        return dict(self.frame_key) if self.frame_key is not None else None


class AdaptiveObstacleTraceTests(unittest.TestCase):
    def test_planner_decision_keeps_camera_front_sensor_and_odometry_sources_separate(self):
        context = MiddlewareContext(trace_mode="detailed")
        self.addCleanup(context.shutdown)
        camera_key = FrameKey(
            "race-run", "camera-epoch", 52
        ).as_dict()
        probe = _ObstacleTraceProbe(context, camera_key)

        observation = {
            "frame_token": 52,
            "camera_fresh": True,
            "camera_geometry_valid": True,
            "front_right_cm": 74.5,
            "front_age_s": 0.036,
            "front_sample_sequence": 811,
            "orange_obstacle_detected": True,
            "obstacle_lane_relation": "left",
            "connection_lost": False,
        }
        decision = {
            "state": "SHIFT_TO_PASS_PATH",
            "reason": "left passage has sufficient clearance",
            "selected_side": "left",
            "target_fraction": 0.32,
            "speed": 65,
            "steering": 108,
        }
        telemetry = {
            "front_sequence": 811,
            "received_at": 123.456,
        }
        odometry = {
            "valid": True,
            "sample_timestamp_ns": 123_457_000_000,
            "sample_age_s": 0.012,
            "travel_cm": 56.8,
        }

        recorded = probe._trace_adaptive_obstacle_decision(
            observation,
            decision,
            confidence=0.87,
            telemetry_record=telemetry,
            odometry_snapshot=odometry,
        )

        self.assertTrue(recorded)
        event = next(
            item for item in context.trace.snapshot()["events"]
            if item["event"] == "obstacle_planner_decision"
        )
        self.assertEqual(event["frame"], camera_key)
        self.assertEqual(event["stage"], "adaptive_obstacle")
        self.assertEqual(event["outcome"], "SHIFT_TO_PASS_PATH")
        details = event["details"]
        self.assertEqual(details["frame_role"], "planner_camera_input")
        self.assertEqual(details["camera_frame_token"], 52)
        self.assertEqual(details["front_sensor_source"], "arduino_front_ultrasonic")
        self.assertEqual(details["front_sample_sequence"], 811)
        self.assertEqual(details["front_distance_cm"], 74.5)
        self.assertEqual(details["odometry_sample_timestamp_ns"], 123_457_000_000)
        self.assertEqual(details["odometry_travel_cm"], 56.8)
        self.assertEqual(details["selected_side"], "left")
        self.assertEqual(details["target_fraction"], 0.32)
        self.assertEqual(details["target_speed"], 65)
        self.assertEqual(details["target_steering"], 108)
        self.assertEqual(details["reason"], "left passage has sufficient clearance")

    def test_planner_trace_does_not_invent_camera_key_when_capture_is_missing(self):
        context = MiddlewareContext(trace_mode="detailed")
        self.addCleanup(context.shutdown)
        probe = _ObstacleTraceProbe(context, None)

        self.assertTrue(probe._trace_adaptive_obstacle_decision(
            {
                "frame_token": None,
                "camera_fresh": False,
                "camera_geometry_valid": False,
                "front_right_cm": None,
                "front_age_s": 1.0,
                "orange_obstacle_detected": False,
                "obstacle_lane_relation": None,
                "connection_lost": False,
            },
            {
                "state": "SAFE_STOP",
                "reason": "camera frame is stale",
                "selected_side": None,
                "target_fraction": None,
                "speed": 0,
                "steering": 95,
            },
            confidence=0.0,
            telemetry_record={"front_sequence": 812},
            odometry_snapshot={"valid": False, "sample_age_s": None},
        ))
        event = context.trace.snapshot()["events"][-1]
        self.assertIsNone(event["frame"])
        self.assertFalse(event["details"]["camera_key_available"])
        self.assertFalse(event["details"]["camera_fresh"])
        self.assertEqual(event["outcome"], "SAFE_STOP")

    def test_invalid_non_finite_diagnostics_are_omitted_without_breaking_trace(self):
        context = MiddlewareContext(trace_mode="detailed")
        self.addCleanup(context.shutdown)
        probe = _ObstacleTraceProbe(
            context, FrameKey("race-run", "camera-epoch", 53).as_dict()
        )

        recorded = probe._trace_adaptive_obstacle_decision(
            {
                "frame_token": 53,
                "camera_fresh": True,
                "camera_geometry_valid": True,
                "front_right_cm": float("nan"),
                "front_age_s": float("inf"),
                "orange_obstacle_detected": False,
                "obstacle_lane_relation": None,
                "connection_lost": False,
            },
            {
                "state": "FOLLOW_LANE",
                "reason": "lane clear",
                "selected_side": None,
                "target_fraction": None,
                "speed": 80,
                "steering": 95,
            },
            confidence=float("nan"),
            telemetry_record={"front_sequence": True, "received_at": float("nan")},
            odometry_snapshot={
                "valid": True,
                "sample_timestamp_ns": True,
                "sample_age_s": float("nan"),
                "travel_cm": float("nan"),
            },
        )

        self.assertTrue(recorded)
        details = context.trace.snapshot()["events"][-1]["details"]
        self.assertNotIn("front_distance_cm", details)
        self.assertNotIn("front_age_s", details)
        self.assertNotIn("confidence", details)
        self.assertNotIn("front_sample_sequence", details)
        self.assertNotIn("odometry_sample_timestamp_ns", details)
        self.assertNotIn("odometry_sample_age_s", details)


if __name__ == "__main__":
    unittest.main()
