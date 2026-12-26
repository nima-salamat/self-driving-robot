"""Hardware-free tests for opt-in adaptive auxiliary detector processes."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from middleware.runtime.process_pool import (
    ProcessPerceptionPool,
    available_cpu_count,
    build_detector_specs,
    resolve_process_pool_plan,
)
from vision.object_detector import ObjectDetector
from vision.traffic_light import TrafficLightDetector


class ProcessPoolPlanningTests(unittest.TestCase):
    def test_cpu_count_uses_the_most_restrictive_visible_limit(self):
        with patch(
            "middleware.runtime.process_pool._cpu_quota_count",
            return_value=2,
        ), patch(
            "middleware.runtime.process_pool.os.cpu_count",
            return_value=32,
        ), patch(
            "middleware.runtime.process_pool.os.sched_getaffinity",
            return_value={0, 1, 2, 3},
            create=True,
        ), patch(
            "middleware.runtime.process_pool.os.process_cpu_count",
            return_value=8,
            create=True,
        ):
            self.assertEqual(available_cpu_count(), 2)

    def test_worker_count_reserves_main_camera_and_sign_cpu_budgets(self):
        plan = resolve_process_pool_plan(
            requested=True,
            active_detectors=("apriltag", "traffic_light", "object"),
            camera_backend="process",
            sign_backend="process",
            sign_intra_op_threads=2,
            cpu_count=8,
        )

        self.assertTrue(plan.enabled)
        self.assertEqual(plan.reserved_cpu_slots, 4)
        self.assertEqual(plan.worker_budget, 4)
        self.assertEqual(plan.worker_count, 3)
        self.assertEqual(
            plan.active_detectors,
            ("apriltag", "object", "traffic_light"),
        )

    def test_pool_is_disabled_when_there_is_no_cpu_capacity_after_reservation(self):
        plan = resolve_process_pool_plan(
            requested=True,
            active_detectors=("object", "apriltag"),
            camera_backend="process",
            sign_backend="process",
            sign_intra_op_threads=2,
            cpu_count=4,
        )

        self.assertFalse(plan.enabled)
        self.assertEqual(plan.worker_count, 0)
        self.assertEqual(plan.worker_budget, 0)
        self.assertEqual(plan.reason, "insufficient_cpu_budget")

    def test_worker_override_only_reduces_the_adaptive_limit(self):
        plan = resolve_process_pool_plan(
            requested=True,
            active_detectors=("apriltag", "traffic_light", "object"),
            max_workers=1,
            cpu_count=16,
        )
        self.assertTrue(plan.enabled)
        self.assertEqual(plan.worker_budget, 15)
        self.assertEqual(plan.worker_count, 1)

    def test_pool_remains_disabled_without_an_explicit_request(self):
        plan = resolve_process_pool_plan(
            requested=False,
            active_detectors=("object", "apriltag"),
            cpu_count=32,
        )
        self.assertFalse(plan.enabled)
        self.assertEqual(plan.worker_count, 0)
        self.assertEqual(plan.reason, "not_requested")

    def test_no_detector_nodes_does_not_create_an_empty_pool(self):
        plan = resolve_process_pool_plan(
            requested=True,
            active_detectors=(),
            cpu_count=8,
        )
        self.assertFalse(plan.enabled)
        self.assertEqual(plan.reason, "no_auxiliary_detectors_configured")

    def test_traffic_light_specs_preserve_legacy_hsv_ranges_without_hue_overrides(self):
        custom_red = (((2, 90, 100), (12, 255, 255)),)
        custom_green = (((42, 60, 70), (82, 255, 255)),)
        detector = TrafficLightDetector(SimpleNamespace(
            TL_RED_HSV_RANGES=custom_red,
            TL_GREEN_HSV_RANGES=custom_green,
            DEBUG=False,
        ))

        specs = build_detector_specs({"traffic_light": detector})
        config = specs["traffic_light"]["config"]

        self.assertEqual(config["TL_RED_HSV_RANGES"], custom_red)
        self.assertEqual(config["TL_GREEN_HSV_RANGES"], custom_green)
        self.assertNotIn("TL_RED_HUE_MIN", config)
        self.assertNotIn("TL_GREEN_HUE_MAX", config)

    def test_object_specs_snapshot_only_numeric_configuration(self):
        detector = ObjectDetector(
            lower_hsv=(6, 110, 120),
            upper_hsv=(18, 250, 245),
            min_area_percent=2.5,
        )
        specs = build_detector_specs({"object": detector})
        self.assertEqual(specs["object"], {
            "lower_hsv": [6, 110, 120],
            "upper_hsv": [18, 250, 245],
            "min_area_percent": 2.5,
        })


class ProcessPerceptionPoolTests(unittest.TestCase):
    def test_spawn_pool_runs_real_object_inference_and_shuts_down(self):
        detector = ObjectDetector(
            lower_hsv=(5, 100, 100),
            upper_hsv=(20, 255, 255),
            min_area_percent=1.0,
        )
        specs = build_detector_specs({"object": detector})
        pool = ProcessPerceptionPool(
            specs,
            max_workers=1,
            task_timeout_s=5.0,
            startup_timeout_s=20.0,
        )
        self.addCleanup(pool.shutdown)

        hsv = np.zeros((96, 96, 3), dtype=np.uint8)
        hsv[20:76, 20:76] = (15, 255, 255)
        frame = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)

        result = pool.run("object", frame)

        self.assertTrue(result["detected"])
        self.assertGreater(result["percent"], 1.0)
        self.assertIsNotNone(result["component"])
        self.assertTrue(result["component"]["valid"])
        snapshot = pool.snapshot()
        self.assertEqual(snapshot["state"], "running")
        self.assertEqual(snapshot["worker_count"], 1)
        self.assertEqual(snapshot["submitted"], 1)
        self.assertEqual(snapshot["completed"], 1)
        self.assertEqual(len(snapshot["worker_pids"]), 1)

        self.assertEqual(pool.shutdown(), ())
        self.assertEqual(pool.snapshot()["state"], "stopped")


class PipelineProcessPoolIntegrationTests(unittest.TestCase):
    def test_deactivation_terminates_an_in_flight_pool_request(self):
        from middleware.adapters import PhysicalPerceptionPipeline
        from middleware.runtime.process_pool import ProcessPoolUnavailable
        import threading
        import time

        class LaneProcessor:
            def detect(self, frame, debug_frame=None):
                return {
                    "steering_angle": 90.0,
                    "error": 0.0,
                    "lane_type": "both",
                    "perception_valid": True,
                }

        class BlockingPool:
            def __init__(self):
                self.started = threading.Event()
                self.stopped = threading.Event()

            def run(self, *_args, **_kwargs):
                self.started.set()
                if not self.stopped.wait(1.0):
                    raise TimeoutError("test pool was not terminated")
                raise ProcessPoolUnavailable("pool terminated for detector deactivation")

            def shutdown(self):
                self.stopped.set()
                return ()

            def snapshot(self):
                return {"available": not self.stopped.is_set(), "state": "running"}

        detector = ObjectDetector(
            lower_hsv=(5, 100, 100),
            upper_hsv=(20, 255, 255),
            min_area_percent=1.0,
        )
        pipeline = PhysicalPerceptionPipeline(
            LaneProcessor(),
            mode="city",
            config=SimpleNamespace(DEBUG=False, STREAM=False),
            object_detector=detector,
        )
        self.addCleanup(pipeline.shutdown)
        pool = BlockingPool()
        pipeline.object_node.process_pool = pool
        frame = np.zeros((48, 48, 3), dtype=np.uint8)
        errors = []

        def request_detection():
            try:
                pipeline.detect_object(frame)
            except Exception as exc:
                errors.append(exc)

        caller = threading.Thread(target=request_detection, daemon=True)
        caller.start()
        self.assertTrue(pool.started.wait(1.0))

        pipeline.object_node.deactivate()

        caller.join(1.0)
        self.assertFalse(caller.is_alive())
        self.assertTrue(pool.stopped.is_set())
        self.assertTrue(errors)
        self.assertTrue(pipeline.object_node._process_pool_fallback)

    def test_pool_startup_failure_falls_back_to_existing_detector_thread(self):
        from middleware.adapters import PhysicalPerceptionPipeline

        class LaneProcessor:
            def detect(self, frame, debug_frame=None):
                return {
                    "steering_angle": 90.0,
                    "error": 0.0,
                    "lane_type": "both",
                    "perception_valid": True,
                }

        detector = ObjectDetector(
            lower_hsv=(5, 100, 100),
            upper_hsv=(20, 255, 255),
            min_area_percent=1.0,
        )
        config = SimpleNamespace(
            DEBUG=False,
            STREAM=False,
            DETECT_OBJECT=True,
            AUXILIARY_DETECTOR_PROCESS_POOL_ENABLED=True,
            AUXILIARY_DETECTOR_PROCESS_POOL_MAX_WORKERS=1,
        )
        with patch(
            "middleware.runtime.process_pool.available_cpu_count",
            return_value=4,
        ), patch(
            "middleware.adapters.perception.ProcessPerceptionPool",
            side_effect=RuntimeError("injected child startup failure"),
        ):
            pipeline = PhysicalPerceptionPipeline(
                LaneProcessor(),
                mode="city",
                config=config,
                object_detector=detector,
            )
        self.addCleanup(pipeline.shutdown)

        self.assertIsNone(pipeline.process_pool)
        self.assertFalse(pipeline.process_pool_plan.enabled)
        self.assertEqual(pipeline.process_pool_plan.reason, "startup_failed")
        self.assertIn("injected child startup failure", pipeline.process_pool_startup_error)

        hsv = np.zeros((96, 96, 3), dtype=np.uint8)
        hsv[20:76, 20:76] = (15, 255, 255)
        frame = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
        detected, percent, component = pipeline.detect_object(frame)

        self.assertTrue(detected)
        self.assertGreater(percent, 1.0)
        self.assertTrue(component["valid"])
        health = pipeline.input_health()["auxiliary_process_pool"]
        self.assertEqual(health["state"], "thread_fallback")
        self.assertIn("injected child startup failure", health["last_error"])

    def test_pool_runtime_failure_falls_back_without_repeating_timeout(self):
        from middleware.adapters import PhysicalPerceptionPipeline
        from middleware.runtime.process_pool import ProcessPoolUnavailable

        class LaneProcessor:
            def detect(self, frame, debug_frame=None):
                return {
                    "steering_angle": 90.0,
                    "error": 0.0,
                    "lane_type": "both",
                    "perception_valid": True,
                }

        class UnavailablePool:
            def run(self, *_args, **_kwargs):
                raise ProcessPoolUnavailable("worker pool became unavailable")

            def snapshot(self):
                return {"available": False, "state": "broken"}

        detector = ObjectDetector(
            lower_hsv=(5, 100, 100),
            upper_hsv=(20, 255, 255),
            min_area_percent=1.0,
        )
        pipeline = PhysicalPerceptionPipeline(
            LaneProcessor(),
            mode="city",
            config=SimpleNamespace(DEBUG=False, STREAM=False),
            object_detector=detector,
        )
        self.addCleanup(pipeline.shutdown)
        pipeline.object_node.process_pool = UnavailablePool()

        hsv = np.zeros((96, 96, 3), dtype=np.uint8)
        hsv[20:76, 20:76] = (15, 255, 255)
        frame = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
        detected, percent, component = pipeline.detect_object(frame)

        self.assertTrue(detected)
        self.assertGreater(percent, 1.0)
        self.assertTrue(component["valid"])
        self.assertTrue(pipeline.object_node._process_pool_fallback)
        self.assertIn(
            "worker pool became unavailable",
            pipeline.object_node._process_pool_fallback_reason,
        )
        self.assertEqual(
            pipeline.object_node.worker_diagnostics()["inference_backend"],
            "thread-fallback",
        )

    def test_interrupted_in_flight_pool_request_is_not_replayed(self):
        from middleware.adapters.detectors import ObjectDetectionNode
        from middleware.pipeline import PerceptionFrameRejected
        from middleware.runtime.process_pool import ProcessPoolTaskInterrupted
        from middleware import TopicBus
        from types import SimpleNamespace

        class Detector:
            def detect(self, frame):
                return False, 0.0, None

        class InterruptedPool:
            def run(self, *_args, **_kwargs):
                raise ProcessPoolTaskInterrupted(
                    "another detector timed out and terminated the shared pool"
                )

        node = ObjectDetectionNode(
            "object", TopicBus(), detector=Detector(),
            request_topic="/object/requests", process_pool=InterruptedPool(),
        )
        request = SimpleNamespace(
            header=SimpleNamespace(sequence=77),
            frame=np.zeros((4, 4, 3), dtype=np.uint8),
            debug_frame=None,
        )
        local_calls = []

        with self.assertRaises(PerceptionFrameRejected) as raised:
            node._run_detector(
                request, lambda: local_calls.append("same-frame") or "local"
            )
        self.assertEqual(
            raised.exception.reason, "detector_process_pool_interrupted"
        )
        self.assertEqual(local_calls, [])
        self.assertTrue(node._process_pool_fallback)

        # Only a later frame is sent to the local worker after the shared pool
        # has been marked unavailable.
        next_request = SimpleNamespace(
            header=SimpleNamespace(sequence=78),
            frame=np.zeros((4, 4, 3), dtype=np.uint8),
            debug_frame=None,
        )
        result = node._run_detector(
            next_request, lambda: local_calls.append("next-frame") or "local"
        )
        self.assertEqual(result, "local")
        self.assertEqual(local_calls, ["next-frame"])

    def test_actual_process_pool_timeout_rejects_current_frame_and_falls_back_next_frame(self):
        from middleware.adapters import PhysicalPerceptionPipeline
        from middleware.pipeline import PerceptionFrameRejected
        from middleware.runtime.process_pool import ProcessPoolTaskTimeout

        class LaneProcessor:
            def detect(self, frame, debug_frame=None):
                return {
                    "steering_angle": 90.0,
                    "error": 0.0,
                    "lane_type": "both",
                    "perception_valid": True,
                }

        class TimedOutPool:
            def __init__(self):
                self.calls = 0

            def run(self, *_args, **_kwargs):
                self.calls += 1
                raise ProcessPoolTaskTimeout("synthetic process inference deadline")

            def snapshot(self):
                return {"available": False, "state": "broken"}

        detector = ObjectDetector(
            lower_hsv=(5, 100, 100),
            upper_hsv=(20, 255, 255),
            min_area_percent=1.0,
        )
        pipeline = PhysicalPerceptionPipeline(
            LaneProcessor(),
            mode="city",
            config=SimpleNamespace(DEBUG=False, STREAM=False),
            object_detector=detector,
        )
        self.addCleanup(pipeline.shutdown)
        pool = TimedOutPool()
        pipeline.object_node.process_pool = pool

        hsv = np.zeros((96, 96, 3), dtype=np.uint8)
        hsv[20:76, 20:76] = (15, 255, 255)
        frame = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)

        with self.assertRaises(PerceptionFrameRejected) as raised:
            pipeline.detect_object(frame)
        self.assertEqual(raised.exception.reason, "detector_process_pool_timeout")
        self.assertEqual(pool.calls, 1)
        self.assertTrue(pipeline.object_node._process_pool_fallback)

        # A later, fresh request uses local inference. The timed-out frame was
        # not retried in the parent process.
        detected, percent, component = pipeline.detect_object(frame)
        self.assertTrue(detected)
        self.assertGreater(percent, 1.0)
        self.assertTrue(component["valid"])
        self.assertEqual(pool.calls, 1)

    def test_process_pool_specs_exclude_disabled_detectors(self):
        from middleware.adapters import PhysicalPerceptionPipeline

        class LaneProcessor:
            def detect(self, frame, debug_frame=None):
                return {
                    "steering_angle": 90.0,
                    "error": 0.0,
                    "lane_type": "both",
                    "perception_valid": True,
                }

        captured = {}

        class FakePool:
            def __init__(self, specs, **_kwargs):
                captured.update(specs)
                self.detector_specs = dict(specs)

            def run(self, *_args, **_kwargs):
                raise AssertionError("detector inference is not part of this test")

            def snapshot(self):
                return {"available": True, "state": "running"}

            def shutdown(self):
                return ()

        class FakeAprilTagDetector:
            config = SimpleNamespace()

            def detect(self, _frame, debug_frame=None):
                return [], debug_frame, None, None

        apriltag = FakeAprilTagDetector()
        object_detector = ObjectDetector(
            lower_hsv=(5, 100, 100),
            upper_hsv=(20, 255, 255),
            min_area_percent=1.0,
        )
        config = SimpleNamespace(
            DEBUG=False, STREAM=False,
            WITH_APRILTAG=False,
            TRAFFIC_LIGHTS_ENABLED=False,
            DETECT_OBJECT=True,
            AUXILIARY_DETECTOR_PROCESS_POOL_ENABLED=True,
            AUXILIARY_DETECTOR_PROCESS_POOL_MAX_WORKERS=1,
        )
        with patch(
            "middleware.runtime.process_pool.available_cpu_count",
            return_value=4,
        ), patch(
            "middleware.adapters.perception.ProcessPerceptionPool",
            FakePool,
        ):
            pipeline = PhysicalPerceptionPipeline(
                LaneProcessor(),
                mode="city",
                config=config,
                apriltag_detector=apriltag,
                object_detector=object_detector,
            )
        self.addCleanup(pipeline.shutdown)

        self.assertEqual(set(captured), {"object"})
        self.assertEqual(
            pipeline.process_pool_plan.active_detectors,
            ("object",),
        )

    def test_physical_pipeline_uses_pool_for_auxiliary_detector_only(self):
        from middleware.adapters import PhysicalPerceptionPipeline

        class LaneProcessor:
            def detect(self, frame, debug_frame=None):
                return {
                    "steering_angle": 90.0,
                    "error": 0.0,
                    "lane_type": "both",
                    "perception_valid": True,
                    "debug": {"combined": debug_frame},
                }

        detector = ObjectDetector(
            lower_hsv=(5, 100, 100),
            upper_hsv=(20, 255, 255),
            min_area_percent=1.0,
        )
        config = SimpleNamespace(
            DEBUG=False,
            STREAM=False,
            AUXILIARY_DETECTOR_PROCESS_POOL_ENABLED=True,
            AUXILIARY_DETECTOR_PROCESS_POOL_MAX_WORKERS=1,
            DETECT_OBJECT=True,
        )
        with patch(
            "middleware.runtime.process_pool.available_cpu_count",
            return_value=4,
        ):
            pipeline = PhysicalPerceptionPipeline(
                LaneProcessor(),
                mode="city",
                config=config,
                object_detector=detector,
            )
        self.addCleanup(pipeline.shutdown)

        self.assertIsNotNone(pipeline.process_pool)
        self.assertTrue(pipeline.process_pool_plan.enabled)
        self.assertEqual(pipeline.process_pool_plan.worker_count, 1)

        hsv = np.zeros((96, 96, 3), dtype=np.uint8)
        hsv[20:76, 20:76] = (15, 255, 255)
        frame = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
        detected, percent, component = pipeline.detect_object(frame)

        self.assertTrue(detected)
        self.assertGreater(percent, 1.0)
        self.assertTrue(component["valid"])
        health = pipeline.input_health()["auxiliary_process_pool"]
        self.assertEqual(health["state"], "running")
        self.assertEqual(health["worker_count"], 1)
        workers = {
            item["name"]: item
            for item in pipeline.worker_registry.snapshot()["workers"]
        }
        self.assertEqual(
            workers["object_detector"]["backend"], "process-pool"
        )
        self.assertIn("lane_perception", workers)
        self.assertEqual(workers["lane_perception"]["backend"], "thread")


if __name__ == "__main__":
    unittest.main()
