"""Tests for independently owned synchronous and asynchronous perception nodes."""
import threading
import time
from types import SimpleNamespace
import unittest

import numpy as np

from middleware.adapters import PhysicalPerceptionPipeline
from middleware.messages.detectors import _UNSUPPORTED, freeze_metadata
from middleware.pipeline import PerceptionFrameRejected


class FakeLane:
    def detect(self, frame, debug_frame=None):
        return {
            "steering_angle": 90.0,
            "error": 0.0,
            "lane_type": "both",
            "perception_valid": True,
            "debug": {"combined": debug_frame},
        }


class FakeAprilTagDetector:
    def __init__(self):
        self.calls = 0

    def detect(self, frame, debug_frame):
        self.calls += 1
        if debug_frame is not None:
            debug_frame[0, 0] = 77
        corners = np.asarray(
            [[1.0, 2.0], [3.0, 9.0], [5.0, 8.0], [2.0, 4.0]],
            dtype=np.float32,
        )
        tag = {
            "id": 17,
            "corners": corners,
            "center": (2.75, 5.75),
            "coordinate": [(1, 2), (5, 9)],
        }
        return [tag], debug_frame, tag, tag["coordinate"]


class FakeTrafficLightDetector:
    def __init__(self):
        self.last_detections = []
        self.last_roi = None
        self.calls = 0

    def detect(self, frame):
        self.calls += 1
        self.last_roi = [2, 3, 10, 12]
        self.last_detections = [{
            "color": "GREEN",
            "center": [5.5, 7.5],
            "radius": 2.0,
            "bbox": [4, 6, 3, 4],
            "area": 12.0,
            "brightness": 210.0,
        }]
        return "GREEN", frame.copy()


class FakeObjectDetector:
    def __init__(self):
        self.calls = 0

    def detect(self, frame):
        self.calls += 1
        mask = np.zeros(frame.shape[:2], dtype=np.uint8)
        return True, 12.5, mask

    @staticmethod
    def localize(frame, mask):
        return {
            "area_px": 32.0,
            "bbox_px": [2, 3, 4, 5],
            "centroid_px": [4.0, 5.0],
            "quality": 0.3,
            "valid": True,
        }


class FakeSignWorker:
    multiprocess = False

    def __init__(self):
        self.request_id = 0
        self.latest_result = None
        self.paused = False
        self.requests_enabled = True
        self.closed = False

    def submit(
        self, frame, debug_frame=None, confidence_threshold=None,
        svm_rejection_threshold=None, target_sign_types=None,
        frame_captured_at=None,
    ):
        if self.closed or self.paused or not self.requests_enabled:
            return None
        self.request_id += 1
        now = time.monotonic()
        captured_at = frame_captured_at or now
        self.latest_result = (
            self.request_id,
            {
                "text": "STOP",
                "confidence": 0.94,
                "coordinate": [(1, 2), (9, 10)],
                "debug_frame": debug_frame,
                "threshold": confidence_threshold,
                "svm_rejection_threshold": svm_rejection_threshold,
                "target_sign_types": target_sign_types,
            },
            now,
            now + 0.001,
            captured_at,
        )
        return self.request_id

    def latest(self, max_age_s=None):
        result = self.latest_result
        if result is None or max_age_s is None:
            return result
        return result if time.monotonic() - result[4] < max_age_s else None

    def pause(self):
        self.paused = True

    def resume(self):
        self.paused = False

    def pause_requests(self):
        self.requests_enabled = False

    def resume_requests(self):
        self.requests_enabled = True

    def wait_until_idle(self, timeout=None):
        return True

    def status(self):
        return {
            "worker_alive": not self.closed,
            "paused": self.paused,
            "requests_enabled": self.requests_enabled,
            "submitted": self.request_id,
            "last_error": None,
        }

    def close(self):
        self.closed = True


class DetectorMetadataBoundsTests(unittest.TestCase):
    def test_freeze_metadata_preserves_small_nested_geometry(self):
        value = {
            "id": 17,
            "coordinate": [[1, 2], [5, 9]],
            "corners": np.asarray(
                [[1.0, 2.0], [3.0, 9.0], [5.0, 8.0], [2.0, 4.0]],
                dtype=np.float32,
            ),
        }

        frozen = freeze_metadata(value)

        self.assertIsNot(frozen, _UNSUPPORTED)
        self.assertEqual(frozen["id"], 17)
        self.assertEqual(frozen["coordinate"], ((1, 2), (5, 9)))
        self.assertEqual(len(frozen["corners"]), 4)
        with self.assertRaises(TypeError):
            frozen["id"] = 99

    def test_freeze_metadata_rejects_oversized_containers_and_strings(self):
        self.assertIs(freeze_metadata(list(range(4097))), _UNSUPPORTED)
        self.assertIs(freeze_metadata("x" * 4097), _UNSUPPORTED)
        self.assertIs(
            freeze_metadata(np.zeros((4097,), dtype=np.uint8)),
            _UNSUPPORTED,
        )
        self.assertIs(freeze_metadata({"x" * 257: 1}), _UNSUPPORTED)

    def test_freeze_metadata_rejects_excessive_depth_and_total_nodes(self):
        nested = 1
        for _ in range(18):
            nested = [nested]
        self.assertIs(freeze_metadata(nested), _UNSUPPORTED)

        broad = [list(range(4096)) for _ in range(5)]
        self.assertIs(freeze_metadata(broad), _UNSUPPORTED)

    def test_freeze_metadata_rejects_large_integer_and_non_finite_float(self):
        self.assertIs(freeze_metadata(1 << 300), _UNSUPPORTED)
        self.assertIs(freeze_metadata(float("inf")), _UNSUPPORTED)
        self.assertIs(freeze_metadata(float("nan")), _UNSUPPORTED)

    def test_freeze_metadata_omits_unsupported_values_inside_mappings(self):
        frozen = freeze_metadata({
            "valid": 17,
            "debug": np.zeros((4097,), dtype=np.uint8),
            "long_text": "x" * 4097,
        })

        self.assertEqual(dict(frozen), {"valid": 17})


class DetectorAdapterTests(unittest.TestCase):
    def make_pipeline(
        self, *, sign_worker=None, april=True, traffic=True, objects=True
    ):
        self.apriltag = FakeAprilTagDetector() if april else None
        self.traffic = FakeTrafficLightDetector() if traffic else None
        self.objects = FakeObjectDetector() if objects else None
        pipeline = PhysicalPerceptionPipeline(
            FakeLane(),
            mode="city",
            config=SimpleNamespace(DEBUG=False, STREAM=False),
            sign_worker=sign_worker,
            apriltag_detector=self.apriltag,
            traffic_light_detector=self.traffic,
            object_detector=self.objects,
        )
        self.addCleanup(pipeline.shutdown)
        return pipeline

    def test_apriltag_node_returns_legacy_shape_and_paired_debug_frame(self):
        pipeline = self.make_pipeline()
        frame = np.zeros((12, 16, 3), dtype=np.uint8)
        debug = np.zeros_like(frame)

        tags, returned_debug, largest, coordinate = pipeline.detect_apriltag(
            frame, debug
        )

        self.assertEqual(len(tags), 1)
        self.assertEqual(tags[0]["id"], 17)
        self.assertEqual(largest["id"], 17)
        self.assertEqual(largest["corners"][1][1], 9.0)
        self.assertEqual(coordinate, ((1, 2), (5, 9)))
        self.assertIs(returned_debug, debug)
        self.assertEqual(int(debug[0, 0, 0]), 77)
        self.assertEqual(self.apriltag.calls, 1)
        graph_nodes = {
            node["fully_qualified_name"] for node in pipeline.graph()["nodes"]
        }
        self.assertIn("/perception/apriltag/detector", graph_nodes)

    def test_traffic_light_node_preserves_color_debug_and_detection_metadata(self):
        pipeline = self.make_pipeline()
        frame = np.full((14, 18, 3), 22, dtype=np.uint8)

        color, debug = pipeline.detect_traffic_light(frame)

        self.assertEqual(color, "GREEN")
        np.testing.assert_array_equal(debug, frame)
        observation = pipeline.traffic_light_client.last_observation
        self.assertEqual(observation.roi, (2, 3, 10, 12))
        self.assertEqual(observation.detections[0]["color"], "GREEN")
        self.assertEqual(self.traffic.calls, 1)

    def test_object_node_returns_component_without_transporting_full_mask(self):
        pipeline = self.make_pipeline()
        frame = np.zeros((20, 30, 3), dtype=np.uint8)

        detected, percent, component = pipeline.detect_object(frame)

        self.assertTrue(detected)
        self.assertEqual(percent, 12.5)
        self.assertEqual(component["bbox_px"], [2, 3, 4, 5])
        self.assertEqual(component["centroid_px"], [4.0, 5.0])
        self.assertTrue(component["valid"])
        # Legacy Race code adjusts ROI coordinates in place.
        component["bbox_px"][0] += 10
        component["centroid_px"][1] += 20
        self.assertEqual(component["bbox_px"][0], 12)
        self.assertEqual(component["centroid_px"][1], 25)
        self.assertEqual(self.objects.calls, 1)

    def test_auxiliary_detector_preserves_original_camera_capture_timestamp(self):
        pipeline = self.make_pipeline(traffic=False, objects=False)
        frame = np.zeros((12, 16, 3), dtype=np.uint8)
        timestamp_ns = pipeline.context.clock.now_ns() - 10_000_000
        observed_timestamps = []
        node = pipeline.apriltag_node
        original_process = node.process

        def observe_request_timestamp(request):
            observed_timestamps.append(request.header.timestamp_ns)
            return original_process(request)

        node.process = observe_request_timestamp
        pipeline.detect_apriltag(frame, timestamp_ns=timestamp_ns)

        self.assertEqual(observed_timestamps, [timestamp_ns])

    def test_apriltag_client_exposes_frame_provenance_for_mode_decision_trace(self):
        pipeline = self.make_pipeline(traffic=False, objects=False)
        pipeline.trace.mode = "detailed"
        frame = np.zeros((12, 16, 3), dtype=np.uint8)
        receipt = pipeline.publish_capture(frame, frame.copy())
        frame_key = pipeline.frame_key_for_receipt(receipt)

        pipeline.detect_apriltag(
            frame,
            timestamp_ns=receipt.timestamp_ns,
            source_frame_key=frame_key,
        )

        provenance = pipeline.apriltag_client.last_result_provenance
        self.assertEqual(provenance["frame_key"], frame_key.as_dict())
        self.assertEqual(provenance["detector"], "apriltag")
        self.assertEqual(provenance["detector_request_sequence"], 1)
        self.assertEqual(
            provenance["detector_source_epoch"],
            pipeline.apriltag_client._epoch,
        )
        self.assertEqual(
            pipeline.apriltag_client.last_result_provenance,
            provenance,
        )

    def test_auxiliary_detector_result_is_linked_to_camera_capture_frame_key(self):
        pipeline = self.make_pipeline(traffic=False, objects=False)
        pipeline.trace.mode = "detailed"
        frame = np.zeros((12, 16, 3), dtype=np.uint8)
        receipt = pipeline.publish_capture(frame, frame.copy())
        frame_key = pipeline.frame_key_for_receipt(receipt)

        pipeline.detect_apriltag(
            frame,
            timestamp_ns=receipt.timestamp_ns,
            source_frame_key=frame_key,
        )

        event = next(
            item for item in pipeline.trace.snapshot()["events"]
            if item["event"] == "auxiliary_detector_result"
        )
        self.assertEqual(event["frame"], frame_key.as_dict())
        self.assertEqual(event["stage"], "apriltag")
        self.assertEqual(event["outcome"], "accepted")
        self.assertEqual(event["details"]["detector"], "apriltag")
        self.assertEqual(
            event["details"]["frame_role"], "auxiliary_detector_input"
        )
        self.assertEqual(
            event["details"]["source_timestamp_ns"], receipt.timestamp_ns
        )

    def test_frame_key_factory_rejects_receipt_from_another_pipeline(self):
        pipeline = self.make_pipeline(traffic=False, objects=False)
        other = self.make_pipeline(traffic=False, objects=False)
        frame = np.zeros((12, 16, 3), dtype=np.uint8)
        foreign_receipt = other.publish_capture(frame, frame.copy())

        with self.assertRaisesRegex(ValueError, "published by this camera"):
            pipeline.frame_key_for_receipt(foreign_receipt)

    def test_auxiliary_detector_without_frame_key_keeps_legacy_response_shape(self):
        pipeline = self.make_pipeline(traffic=False, objects=False)
        frame = np.zeros((12, 16, 3), dtype=np.uint8)

        result = pipeline.detect_apriltag(frame)

        self.assertEqual(len(result), 4)
        self.assertFalse(any(
            item["event"] == "auxiliary_detector_result"
            for item in pipeline.trace.snapshot()["events"]
        ))

    def test_auxiliary_detector_rejects_stale_capture_before_inference(self):
        pipeline = self.make_pipeline(traffic=False, objects=False)
        frame = np.zeros((12, 16, 3), dtype=np.uint8)
        timestamp_ns = pipeline.context.clock.now_ns() - 1_000_000_000

        with self.assertRaises(PerceptionFrameRejected) as raised:
            pipeline.detect_apriltag(frame, timestamp_ns=timestamp_ns)

        self.assertEqual(raised.exception.reason, "source_age_exceeded")
        self.assertEqual(self.apriltag.calls, 0)

    def test_auxiliary_detector_rejects_result_that_ages_during_inference(self):
        completed = threading.Event()

        class TimeAdvancingAprilTagDetector(FakeAprilTagDetector):
            def detect(self, frame, debug_frame):
                result = super().detect(frame, debug_frame)
                completed.set()
                return result

        detector = TimeAdvancingAprilTagDetector()
        pipeline = PhysicalPerceptionPipeline(
            FakeLane(),
            mode="city",
            config=SimpleNamespace(
                DEBUG=False,
                STREAM=False,
                MIDDLEWARE_LANE_HEARTBEAT_TIMEOUT_NS=5_000_000_000,
            ),
            apriltag_detector=detector,
        )
        self.addCleanup(pipeline.shutdown)

        real_now_ns = pipeline.context.clock.now_ns

        def advanced_now_ns():
            now = real_now_ns()
            return now + 1_000_000_000 if completed.is_set() else now

        # Advance only after inference returns. The request starts fresh, but
        # its captured image is stale at the result-publication boundary.
        pipeline.context.clock.now_ns = advanced_now_ns
        frame = np.zeros((12, 16, 3), dtype=np.uint8)

        with self.assertRaises(PerceptionFrameRejected) as raised:
            pipeline.detect_apriltag(
                frame, timestamp_ns=real_now_ns()
            )

        self.assertEqual(raised.exception.reason, "source_age_exceeded")
        self.assertEqual(detector.calls, 1)

    def test_slow_traffic_light_detector_does_not_block_executor_dispatch(self):
        class BlockingTrafficLightDetector(FakeTrafficLightDetector):
            def __init__(self):
                super().__init__()
                self.started = threading.Event()
                self.release = threading.Event()

            def detect(self, frame):
                self.started.set()
                if not self.release.wait(1.0):
                    raise RuntimeError("test traffic-light detector release timed out")
                return super().detect(frame)

        detector = BlockingTrafficLightDetector()
        pipeline = PhysicalPerceptionPipeline(
            FakeLane(),
            mode="city",
            config=SimpleNamespace(
                DEBUG=False, STREAM=False, MIDDLEWARE_MAX_FRAME_AGE_MS=3000
            ),
            traffic_light_detector=detector,
            request_timeout_s=1.5,
        )
        self.addCleanup(pipeline.shutdown)
        frame = np.zeros((14, 18, 3), dtype=np.uint8)
        outcome = []
        errors = []
        before = pipeline.runner.snapshot()["dispatch_count"]

        def request_detection():
            try:
                outcome.append(pipeline.detect_traffic_light(frame))
            except Exception as exc:
                errors.append(exc)

        caller = threading.Thread(target=request_detection, daemon=True)
        caller.start()
        try:
            self.assertTrue(detector.started.wait(0.5))
            deadline = time.monotonic() + 0.25
            while (
                pipeline.runner.snapshot()["dispatch_count"] <= before + 1
                and time.monotonic() < deadline
            ):
                time.sleep(0.005)
            self.assertGreater(
                pipeline.runner.snapshot()["dispatch_count"],
                before + 1,
                "executor dispatch must continue while traffic-light inference is blocked",
            )
        finally:
            detector.release.set()

        caller.join(1.0)
        self.assertFalse(caller.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(outcome[0][0], "GREEN")
        self.assertEqual(detector.calls, 1)

    def test_optional_detector_workers_register_as_bounded_fifo(self):
        pipeline = self.make_pipeline()
        by_name = {
            item["name"]: item
            for item in pipeline.worker_registry.snapshot()["workers"]
        }

        for name in (
            "apriltag_detector",
            "traffic_light_detector",
            "object_detector",
        ):
            with self.subTest(worker=name):
                self.assertIn(name, by_name)
                self.assertEqual(by_name[name]["queue_policy"], "bounded-fifo")
                self.assertEqual(
                    by_name[name]["details"]["queue_capacity"], 8
                )
                self.assertEqual(by_name[name]["state"], "running")
                self.assertIsNone(by_name[name]["details"]["last_error"])

    def test_sign_worker_does_not_republish_pre_deactivation_result(self):
        worker = FakeSignWorker()
        pipeline = self.make_pipeline(sign_worker=worker, april=False, traffic=False, objects=False)
        node = pipeline.sign_node
        frame = np.zeros((8, 8, 3), dtype=np.uint8)

        old_id = worker.submit(
            frame, frame_captured_at=time.monotonic() - 0.05
        )
        node.last_submitted_id = old_id

        node.deactivate()
        self.assertFalse(node._commands_enabled)
        self.assertEqual(node._discard_through_request_id, old_id)
        self.assertIsNone(node._publish_latest())
        self.assertEqual(node._last_published_request_id, old_id)
        self.assertEqual(
            pipeline.context.metrics.snapshot()["counters"].get(
                "perception.sign.stale_lifecycle_results", 0
            ),
            1,
        )

        node.activate()
        new_id = worker.submit(frame, frame_captured_at=time.monotonic())
        node.last_submitted_id = new_id
        observation = node._publish_latest()
        self.assertIsNotNone(observation)
        self.assertEqual(observation.request_id, new_id)

    def test_invalid_sign_source_frame_key_does_not_reserve_or_publish_command(self):
        worker = FakeSignWorker()
        pipeline = self.make_pipeline(
            sign_worker=worker, april=False, traffic=False, objects=False
        )
        frame = np.zeros((10, 12, 3), dtype=np.uint8)

        with self.assertRaisesRegex(ValueError, "source_frame_key is invalid"):
            pipeline.sign_client.submit(
                frame,
                frame_captured_at=time.monotonic(),
                source_frame_key={"run_id": "wrong", "source_epoch": "", "sequence": -1},
            )

        self.assertEqual(pipeline.sign_client._pending_commands, {})
        self.assertEqual(pipeline.sign_client._pending_command_frame_keys, {})
        self.assertEqual(worker.request_id, 0)
        self.assertEqual(pipeline.sign_node.last_submitted_id, None)

    def test_sign_worker_result_is_linked_to_submitted_camera_frame_key(self):
        worker = FakeSignWorker()
        pipeline = self.make_pipeline(
            sign_worker=worker, april=False, traffic=False, objects=False
        )
        pipeline.trace.mode = "detailed"
        frame = np.zeros((10, 12, 3), dtype=np.uint8)
        receipt = pipeline.publish_capture(frame, frame.copy())
        frame_key = pipeline.frame_key_for_receipt(receipt)

        request_id = pipeline.sign_client.submit(
            frame,
            frame_captured_at=time.monotonic(),
            source_frame_key=frame_key,
        )
        result = pipeline.sign_client.latest()

        self.assertEqual(request_id, 1)
        self.assertIsNotNone(result)
        event = next(
            item for item in pipeline.trace.snapshot()["events"]
            if item["event"] == "auxiliary_detector_result"
            and item["stage"] == "sign"
        )
        self.assertEqual(event["frame"], frame_key.as_dict())
        self.assertEqual(event["details"]["detector"], "sign")
        self.assertEqual(event["details"]["detector_request_id"], request_id)
        self.assertEqual(
            event["details"]["frame_role"], "auxiliary_detector_input"
        )

    def test_sign_worker_submission_and_polling_do_not_depend_on_executor_dispatch(self):
        worker = FakeSignWorker()
        pipeline = self.make_pipeline(sign_worker=worker, april=False, traffic=False, objects=False)
        # Simulate the middleware dispatcher being temporarily unavailable.
        # Sign inference is an auxiliary latest-frame worker and its local
        # handoff/result polling must not block on a command ACK from Executor.
        pipeline.runner.stop()
        frame = np.zeros((10, 12, 3), dtype=np.uint8)
        debug = frame.copy()

        request_id = pipeline.sign_client.submit(
            frame,
            debug,
            confidence_threshold=0.3,
            target_sign_types=(1,),
            frame_captured_at=time.monotonic(),
        )
        result = pipeline.sign_client.latest()

        self.assertEqual(request_id, 1)
        self.assertIsNotNone(result)
        self.assertEqual(result[0], 1)
        self.assertEqual(result[1]["text"], "STOP")
        self.assertEqual(result[1]["confidence"], 0.94)
        self.assertIs(result[1]["debug_frame"], debug)
        self.assertEqual(result[1]["threshold"], 0.3)
        self.assertEqual(result[1]["target_sign_types"], (1,))
        self.assertTrue(pipeline.sign_client.status()["worker_alive"])

        pipeline.sign_client.pause()
        self.assertTrue(worker.paused)
        self.assertIsNone(pipeline.sign_client.submit(frame))
        pipeline.sign_client.resume()
        self.assertFalse(worker.paused)
        pipeline.sign_client.pause_requests()
        self.assertFalse(worker.requests_enabled)
        pipeline.sign_client.resume_requests()
        self.assertTrue(worker.requests_enabled)

    def test_sign_client_preserves_typed_result_publication_without_executor(self):
        worker = FakeSignWorker()
        pipeline = self.make_pipeline(
            sign_worker=worker, april=False, traffic=False, objects=False
        )
        pipeline.trace.mode = "detailed"
        frame = np.zeros((10, 12, 3), dtype=np.uint8)
        receipt = pipeline.publish_capture(frame, frame.copy())
        frame_key = pipeline.frame_key_for_receipt(receipt)

        pipeline.runner.stop()
        request_id = pipeline.sign_client.submit(
            frame,
            frame_captured_at=time.monotonic(),
            source_frame_key=frame_key,
            svm_rejection_threshold=0.7,
        )
        result = pipeline.sign_client.latest()

        self.assertEqual(request_id, 1)
        self.assertIsNotNone(result)
        self.assertEqual(result[0], request_id)
        self.assertEqual(result[1]["text"], "STOP")
        self.assertEqual(result[1]["svm_rejection_threshold"], 0.7)
        self.assertEqual(
            pipeline.sign_client.source_frame_key_for_request(request_id),
            frame_key.as_dict(),
        )
        event = next(
            item for item in pipeline.trace.snapshot()["events"]
            if item["event"] == "auxiliary_detector_result"
            and item["stage"] == "sign"
        )
        self.assertEqual(event["frame"], frame_key.as_dict())
        self.assertEqual(event["details"]["detector_request_id"], request_id)

    def test_sign_worker_can_be_attached_after_graph_startup(self):
        pipeline = self.make_pipeline(
            sign_worker=None, april=False, traffic=False, objects=False
        )
        worker = FakeSignWorker()
        pipeline.attach_sign_worker(worker)
        frame = np.zeros((8, 8, 3), dtype=np.uint8)

        request_id = pipeline.sign_client.submit(frame, frame.copy())
        result = pipeline.sign_client.latest()

        self.assertEqual(request_id, 1)
        self.assertEqual(result[1]["text"], "STOP")

    def test_disabled_detectors_do_not_create_empty_nodes_or_clients(self):
        pipeline = self.make_pipeline(
            sign_worker=None, april=False, traffic=False, objects=False
        )
        self.assertIsNone(pipeline.apriltag_client)
        self.assertIsNone(pipeline.traffic_light_client)
        self.assertIsNone(pipeline.object_client)
        self.assertIsNotNone(pipeline.sign_client)


if __name__ == "__main__":
    unittest.main()
