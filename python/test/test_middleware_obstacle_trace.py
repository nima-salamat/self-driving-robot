"""Metadata-only trace coverage for adaptive Race obstacle decisions."""
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from middleware import FrameKey, MiddlewareContext
from modes.physical_runtime import PhysicalModeRuntimeMixin
import modes.race.behaviors.obstacle_avoidance as obstacle_behavior_module
from modes.race.behaviors.obstacle_avoidance import RaceObstacleBehaviorMixin


class _ObstacleTraceProbe(PhysicalModeRuntimeMixin, RaceObstacleBehaviorMixin):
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
    def test_live_obstacle_cycle_traces_planner_before_steering_and_speed_writes(self):
        context = MiddlewareContext(trace_mode="detailed")
        self.addCleanup(context.shutdown)
        camera_key = FrameKey("race-live", "camera-epoch", 64).as_dict()
        frame = np.zeros((480, 640, 3), dtype=np.uint8)
        now = time.monotonic()
        operations = []
        observation_seen = []
        decision = {
            "state": "FOLLOW_LANE",
            "reason": "lane clear",
            "selected_side": None,
            "target_fraction": None,
            "speed": 72,
            "steering": 95,
        }

        class Control:
            servo_center = 95
            min_servo_angle = 55
            max_servo_angle = 125
            motion_inhibited = False

            def __init__(self):
                self.connection = SimpleNamespace(connected=True)

            def encoder_telemetry(self, limit=20):
                return [{
                    "extended": True,
                    "front_valid": True,
                    "right_ultrasonic_dist": 86.0,
                    "front_age_ms": 14,
                    "received_at": now,
                    "front_sequence": 911,
                }]

            def set_angle(self, value):
                events = context.trace.snapshot()["events"]
                self.assert_planner_decision_precedes_write(events)
                operations.append(("steering", value))
                return True

            def set_speed(self, value):
                events = context.trace.snapshot()["events"]
                self.assert_planner_decision_precedes_write(events)
                operations.append(("speed", value))
                return True

            @staticmethod
            def assert_planner_decision_precedes_write(events):
                assert any(
                    event["event"] == "obstacle_planner_decision"
                    and event["outcome"] == "FOLLOW_LANE"
                    for event in events
                )

        class Planner:
            target_fraction = None
            selected_side = None

            def update(self, observation):
                observation_seen.append(dict(observation))
                return dict(decision)

        probe = _ObstacleTraceProbe(context, camera_key)
        probe.control = Control()
        probe.camera = SimpleNamespace(
            last_frame=frame,
            last_capture_at=now,
            last_capture_valid=True,
            frame_sequence=64,
        )
        probe.object_detector = SimpleNamespace(
            lane_bounds_at_y=lambda *_args: (180.0, 460.0)
        )
        probe.odometry = SimpleNamespace(
            calibrated=True,
            snapshot=lambda: {
                "valid": True,
                "travel_cm": 42.5,
                "sample_age_s": 0.018,
                "sample_timestamp_ns": 222_000_000_000,
            },
        )
        probe.obstacle_planner = Planner()
        probe._lane_fraction_under_camera = lambda *_args: 0.5
        probe._path_servo_for_fraction = lambda *_args: None
        probe._last_object_provenance = {
            "frame_key": camera_key,
            "detector": "object",
            "detector_request_sequence": 23,
        }
        probe._detect_object = lambda _frame: (False, 0.0, None)
        probe._perception_middleware = SimpleNamespace(
            closed=False,
            context=context,
            trace=context.trace,
        )

        result = {
            "lane_segments_px": [[210, 220, 180, 479], [430, 220, 460, 479]],
            "frame_width_px": 640,
            "frame_height_px": 480,
            "observed_lane_boundaries": 2,
            "lane_type": "both",
            "perception_valid": True,
            "steering_angle": 95,
        }
        with patch.object(
            obstacle_behavior_module,
            "crop_image",
            side_effect=lambda image, *_args: image,
        ):
            probe._run_adaptive_obstacle_cycle(
                result,
                configured_speed=90,
                confidence=0.88,
            )

        self.assertEqual(len(observation_seen), 1)
        self.assertEqual(observation_seen[0]["frame_token"], 64)
        self.assertEqual(observation_seen[0]["front_sample_sequence"], 911)
        self.assertGreaterEqual(observation_seen[0]["front_age_s"], 0.014)
        self.assertLess(observation_seen[0]["front_age_s"], 0.25)
        self.assertEqual(operations, [("steering", 95), ("speed", 72)])
        event = next(
            item for item in context.trace.snapshot()["events"]
            if item["event"] == "obstacle_planner_decision"
        )
        self.assertEqual(event["frame"], camera_key)
        self.assertEqual(event["details"]["front_sample_sequence"], 911)
        self.assertEqual(
            event["details"]["odometry_sample_timestamp_ns"],
            222_000_000_000,
        )
        self.assertEqual(event["details"]["target_speed"], 72)
        self.assertEqual(event["details"]["target_steering"], 95)

        object_event = next(
            item for item in context.trace.snapshot()["events"]
            if item["event"] == "detector_decision_consumed"
            and item["details"].get("detector") == "object"
        )
        self.assertEqual(object_event["frame"], camera_key)
        self.assertEqual(object_event["stage"], "object_decision")
        self.assertEqual(object_event["outcome"], "no_obstacle_component")
        self.assertEqual(
            object_event["details"]["detector_request_sequence"], 23
        )
        self.assertFalse(object_event["details"]["component_available"])
        self.assertFalse(object_event["details"]["obstacle_detected_in_lane"])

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
        self.assertTrue(details["front_valid"])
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
        self.assertIsNone(details["front_distance_cm"])
        self.assertIsNone(details["front_age_s"])
        self.assertIsNone(details["confidence"])
        self.assertIsNone(details["front_sample_sequence"])
        self.assertFalse(details["front_valid"])
        self.assertIsNone(details["odometry_sample_timestamp_ns"])
        self.assertIsNone(details["odometry_sample_age_s"])


if __name__ == "__main__":
    unittest.main()
