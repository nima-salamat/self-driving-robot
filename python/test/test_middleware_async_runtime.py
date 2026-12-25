"""Hardware-free tests for the frame-scoped asyncio perception coordinator."""
import asyncio
from concurrent.futures import Future
from types import SimpleNamespace
import threading
import time
import unittest

import numpy as np

from middleware.adapters import PhysicalPerceptionPipeline
from middleware.adapters.async_perception import AsyncFrameSession
from middleware.pipeline import FrameKey, PerceptionFrameRejected
from middleware.runtime.async_loop import AsyncLoopRuntime, AsyncRuntimeBusy


class AsyncLoopRuntimeTests(unittest.TestCase):
    def test_loop_runs_coroutines_and_reports_lifecycle(self):
        runtime = AsyncLoopRuntime(max_pending=2)
        self.assertTrue(runtime.start())

        async def work():
            await asyncio.sleep(0.01)
            return "finished"

        future = runtime.submit(work())
        self.assertEqual(future.result(timeout=1.0), "finished")
        snapshot = runtime.snapshot()
        self.assertEqual(snapshot["state"], "running")
        self.assertEqual(snapshot["submitted"], 1)
        self.assertEqual(snapshot["completed"], 1)
        deadline = time.monotonic() + 1.0
        while runtime.snapshot()["pending"] and time.monotonic() < deadline:
            time.sleep(0.001)
        self.assertEqual(runtime.snapshot()["pending"], 0)
        self.assertTrue(runtime.shutdown(timeout_s=1.0))
        self.assertEqual(runtime.snapshot()["state"], "stopped")

    def test_pending_task_budget_is_bounded_and_shutdown_cancels_waiters(self):
        runtime = AsyncLoopRuntime(max_pending=1)
        runtime.start()

        async def wait_forever():
            await asyncio.Event().wait()

        first = runtime.submit(wait_forever())
        with self.assertRaises(AsyncRuntimeBusy):
            runtime.submit(asyncio.sleep(0))

        self.assertTrue(runtime.shutdown(timeout_s=1.0))
        self.assertTrue(first.cancelled())
        self.assertEqual(runtime.snapshot()["pending"], 0)


class AsyncFrameSessionTests(unittest.TestCase):
    def test_result_is_correlated_to_its_frame_and_consumed_once(self):
        key = FrameKey("run-a", "camera-epoch", 42)
        future = Future()
        session = AsyncFrameSession(key, {"apriltag": future}, deadline_ns=1000)
        future.set_result(([], None, None, None))

        self.assertEqual(
            session.result("apriltag", timeout_s=0.1),
            ([], None, None, None),
        )
        self.assertTrue(session.fully_consumed())
        with self.assertRaises(RuntimeError):
            session.result("apriltag", timeout_s=0.1)

    def test_optional_pending_result_can_be_discarded_without_waiting(self):
        key = FrameKey("run-a", "camera-epoch", 44)
        future = Future()
        session = AsyncFrameSession(key, {"object": future}, deadline_ns=1000)

        self.assertFalse(session.ready("object"))
        self.assertTrue(session.discard("object"))
        self.assertTrue(future.cancelled())
        self.assertTrue(session.fully_consumed())
        self.assertFalse(session.discard("object"))

    def test_missing_result_is_a_typed_frame_rejection(self):
        key = FrameKey("run-a", "camera-epoch", 43)
        future = Future()
        session = AsyncFrameSession(key, {"apriltag": future}, deadline_ns=1000)

        with self.assertRaises(PerceptionFrameRejected) as raised:
            session.result("apriltag", timeout_s=0.01)
        self.assertEqual(
            raised.exception.reason, "async_detector_deadline_expired"
        )
        self.assertTrue(future.cancelled())


    def test_async_detector_node_replaces_queued_requests_with_latest_frame(self):
        from middleware.adapters.detectors import ObjectDetectionNode
        from middleware.messages import ImageDetectionRequest, MessageHeader
        from middleware.pipeline import PerceptionFrameRejected
        from middleware import TopicBus

        class Detector:
            def detect(self, frame):
                return False, 0.0, None

        node = ObjectDetectionNode(
            "object", TopicBus(), detector=Detector(),
            request_topic="/object/requests", latest_only=True,
        )
        node._worker_active = True
        node._worker_stop = False
        received_errors = []
        node.set_request_error_handler(
            lambda sequence, error: received_errors.append((sequence, error))
        )

        def request(sequence):
            return ImageDetectionRequest(
                header=MessageHeader(
                    timestamp_ns=sequence,
                    sequence=sequence,
                    frame_id="camera",
                    source_node="/test/camera",
                    valid=True,
                    source_epoch="test-epoch",
                ),
                detector="object",
                frame=np.zeros((4, 4, 3), dtype=np.uint8),
            )

        try:
            node._on_request(request(1))
            node._on_request(request(2))
            self.assertEqual(
                [item.header.sequence for item in node._pending_requests], [2]
            )
            self.assertEqual(len(received_errors), 1)
            self.assertEqual(received_errors[0][0], 1)
            self.assertIsInstance(received_errors[0][1], PerceptionFrameRejected)
            self.assertEqual(received_errors[0][1].terminal_status, "superseded")
        finally:
            node._worker_active = False
            node._worker_stop = True

class AsyncPipelineIntegrationTests(unittest.TestCase):
    def test_apriltag_starts_before_lane_worker_finishes(self):
        detector_started = threading.Event()

        class LaneProcessor:
            def detect(self, frame, debug_frame=None):
                if not detector_started.wait(1.0):
                    raise RuntimeError(
                        "AprilTag work was not admitted before lane completion"
                    )
                return {
                    "steering_angle": 90.0,
                    "error": 0.0,
                    "lane_type": "both",
                    "perception_valid": True,
                }

        class FakeAprilTagDetector:
            config = SimpleNamespace(
                AT_LEFT_ROI=0.0, AT_TOP_ROI=0.0,
                AT_RIGHT_ROI=1.0, AT_BOTTOM_ROI=1.0,
                DEBUG=False, STREAM=False,
            )

            def detect(self, frame, debug_frame=None):
                detector_started.set()
                return [], debug_frame, None, None

        config = SimpleNamespace(
            DEBUG=False,
            STREAM=False,
            WITH_APRILTAG=True,
            WITH_SIGN=False,
            TRAFFIC_LIGHTS_ENABLED=False,
            DETECT_OBJECT=False,
            ASYNC_PERCEPTION_ENABLED=True,
            AUXILIARY_DETECTOR_PROCESS_POOL_ENABLED=False,
        )
        pipeline = PhysicalPerceptionPipeline(
            LaneProcessor(),
            mode="city",
            config=config,
            apriltag_detector=FakeAprilTagDetector(),
        )

        try:
            frame = np.zeros((48, 64, 3), dtype=np.uint8)
            receipt = pipeline.publish_capture(frame, frame.copy())
            frame_key = pipeline.frame_key_for_receipt(receipt)
            session = pipeline.begin_async_frame(
                receipt, {"apriltag": (frame.copy(), None)}
            )
            self.assertIsNotNone(session)

            lane_result = pipeline.detect(receipt)
            self.assertTrue(lane_result["perception_valid"])
            self.assertTrue(detector_started.is_set())

            result = pipeline.take_async_result("apriltag", frame_key.as_dict())
            self.assertEqual(result, ([], None, None, None))
            provenance = pipeline.apriltag_client.last_result_provenance
            self.assertEqual(provenance["frame_key"], frame_key.as_dict())
            self.assertIsNone(pipeline.input_health()["active_async_frame"])
        finally:
            self.assertEqual(pipeline.shutdown(), ())


if __name__ == "__main__":
    unittest.main()
