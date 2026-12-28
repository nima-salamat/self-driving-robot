"""Hardware-free tests for the physical camera-to-perception middleware path."""
from types import SimpleNamespace
import threading
import time
import unittest

import numpy as np

from middleware import ArduinoTelemetry, ImageFrame, MessageHeader

from middleware import ParameterDescriptor
from middleware.adapters import CameraPublishReceipt, PhysicalPerceptionPipeline
from middleware.pipeline import PerceptionFrameRejected, PerceptionRequestTimeout


class FakeLaneProcessor:
    def __init__(self, *, fail=False, valid=True, extra=None):
        self.fail = fail
        self.valid = valid
        self.extra = {} if extra is None else dict(extra)
        self.calls = []

    def detect(self, frame, debug_frame=None):
        self.calls.append((frame.copy(), debug_frame))
        if self.fail:
            raise RuntimeError("synthetic detector failure")
        return {
            "steering_angle": 93.5,
            "error": -3.0,
            "lane_type": "both" if self.valid else "none",
            "perception_valid": self.valid,
            "crosswalk": False,
            "kp": 0.72,
            "perception_quality": 0.91,
            "observed_lane_boundaries": 2 if self.valid else 0,
            "lane_segments_px": np.asarray(
                [[12, 24, 36, 48], [16, 25, 38, 49]], dtype=np.float32
            ),
            "line_tracking": {"state": "TRACKED", "track_id": 7},
            "debug": {"combined": debug_frame},
            **self.extra,
        }


class PhysicalPerceptionPipelineTests(unittest.TestCase):
    def make_pipeline(self, processor=None, *, mode="city", debug=True):
        processor = processor or FakeLaneProcessor()
        config = SimpleNamespace(DEBUG=debug, STREAM=False)
        pipeline = PhysicalPerceptionPipeline(processor, mode=mode, config=config)
        self.addCleanup(pipeline.shutdown)
        return pipeline, processor

    def test_worker_registry_reports_lane_sign_and_executor(self):
        pipeline, _ = self.make_pipeline()
        snapshot = pipeline.worker_registry.snapshot()
        by_name = {item["name"]: item for item in snapshot["workers"]}

        self.assertIn("lane_perception", by_name)
        self.assertIn("sign_inference", by_name)
        self.assertIn("middleware_executor", by_name)
        self.assertEqual(by_name["lane_perception"]["queue_policy"], "latest-only")
        self.assertTrue(by_name["lane_perception"]["critical"])
        self.assertEqual(
            by_name["lane_perception"]["details"]["mailbox"]["capacity"], 1
        )
        self.assertEqual(by_name["sign_inference"]["state"], "disabled")
        self.assertEqual(by_name["middleware_executor"]["state"], "running")
        health = pipeline.input_health()
        self.assertGreaterEqual(health["worker_registry"]["worker_count"], 3)

    def test_camera_frame_flows_through_topics_and_returns_lane_observation(self):
        pipeline, processor = self.make_pipeline()
        raw = np.full((8, 10, 3), 17, dtype=np.uint8)
        resized = np.full((4, 5, 3), 29, dtype=np.uint8)
        debug_frame = raw.copy()
        receipt = pipeline.publish_capture(raw, resized)
        result = pipeline.detect(receipt, debug_frame=debug_frame)

        self.assertEqual(len(processor.calls), 1)
        processed, processed_debug = processor.calls[0]
        np.testing.assert_array_equal(processed, resized)
        self.assertTrue(processed.flags.writeable)
        self.assertIs(processed_debug, debug_frame)
        self.assertEqual(result["steering_angle"], 93.5)
        self.assertEqual(result["error"], -3.0)
        self.assertEqual(result["lane_type"], "both")
        self.assertTrue(result["perception_valid"])
        safety_context = result["_middleware_safety_context"]
        self.assertEqual(safety_context["sequence"], receipt.sequence)
        self.assertEqual(
            safety_context["frame_key"],
            {
                "run_id": pipeline.run_id,
                "source_epoch": pipeline.camera_frames.source_epoch,
                "sequence": receipt.sequence,
            },
        )
        self.assertEqual(
            safety_context["source_node"],
            "/perception/city/lane_detector",
        )
        self.assertTrue(safety_context["source_epoch"])
        self.assertGreater(safety_context["timestamp_ns"], 0)
        self.assertEqual(result["perception_quality"], 0.91)
        self.assertEqual(result["line_tracking"], {"state": "TRACKED", "track_id": 7})
        self.assertEqual(
            result["lane_segments_px"],
            ((12.0, 24.0, 36.0, 48.0), (16.0, 25.0, 38.0, 49.0)),
        )
        self.assertIs(result["debug"]["combined"], debug_frame)

        graph = pipeline.graph()
        node_names = {node["fully_qualified_name"] for node in graph["nodes"]}
        self.assertIn("/sensors/camera", node_names)
        self.assertIn("/perception/city/lane_detector", node_names)
        self.assertIn("/modes/city/runtime", node_names)
        self.assertIn(pipeline.raw_topic, graph["topics"])
        self.assertIn(pipeline.resized_topic, graph["topics"])
        self.assertIn(pipeline.result_topic, graph["topics"])
        self.assertEqual(pipeline.perception_node.last_processed_sequence, receipt.sequence)

    def test_low_latency_profile_wakes_executor_for_exact_lane_result(self):
        processor = FakeLaneProcessor()
        config = SimpleNamespace(
            DEBUG=False, STREAM=False, MIDDLEWARE_PROFILE="low-latency"
        )
        pipeline = PhysicalPerceptionPipeline(
            processor, mode="city", config=config
        )
        self.addCleanup(pipeline.shutdown)

        self.assertEqual(
            pipeline.context.runner.snapshot()["wakeup_mode"], "event-wakeup"
        )
        frame = np.full((6, 8, 3), 41, dtype=np.uint8)
        receipt = pipeline.publish_capture(frame, frame.copy())
        result = pipeline.detect(receipt)

        self.assertEqual(len(processor.calls), 1)
        self.assertEqual(result["steering_angle"], 93.5)
        self.assertEqual(
            result["_middleware_safety_context"]["sequence"], receipt.sequence
        )

    def test_lane_worker_diagnostics_report_paused_when_node_is_inactive(self):
        pipeline, _ = self.make_pipeline(debug=False)
        node = pipeline.perception_node

        before = node.worker_diagnostics()
        self.assertEqual(before["state"], "running")
        self.assertTrue(before["available"])
        self.assertTrue(before["accepting"])

        node.deactivate()
        paused = node.worker_diagnostics()
        self.assertTrue(paused["thread_alive"])
        self.assertEqual(paused["state"], "paused")
        self.assertFalse(paused["available"])
        self.assertFalse(paused["accepting"])
        self.assertEqual(paused["node_state"], "inactive")

        node.activate()
        resumed = node.worker_diagnostics()
        self.assertEqual(resumed["state"], "running")
        self.assertTrue(resumed["available"])

    def test_detect_cleans_frame_tracking_after_lane_worker_failure(self):
        pipeline, _ = self.make_pipeline(
            FakeLaneProcessor(fail=True), debug=False
        )
        frame = np.zeros((6, 8, 3), dtype=np.uint8)
        receipt = pipeline.publish_capture(frame, frame.copy())

        with self.assertRaisesRegex(RuntimeError, "lane detector failed"):
            pipeline.detect(receipt)

        self.assertNotIn(receipt.sequence, pipeline._frame_keys)
        self.assertNotIn(receipt.sequence, pipeline._frame_deadlines)
        self.assertNotIn(receipt.sequence, pipeline._published_sequences)
        record = pipeline.coordinator.snapshot(
            now_ns=pipeline.context.clock.now_ns()
        )["frames"][-1]
        self.assertEqual(record["key"]["sequence"], receipt.sequence)
        self.assertEqual(record["status"], "failed")

    def test_slow_lane_result_is_delivered_and_rejected_as_stale(self):
        class SlowProcessor(FakeLaneProcessor):
            def __init__(self):
                super().__init__()
                self.started = threading.Event()

            def detect(self, frame, debug_frame=None):
                self.started.set()
                time.sleep(0.35)
                return super().detect(frame, debug_frame)

        processor = SlowProcessor()
        pipeline = PhysicalPerceptionPipeline(
            processor,
            mode="city",
            config=SimpleNamespace(
                DEBUG=False,
                STREAM=False,
                MIDDLEWARE_MAX_FRAME_AGE_MS=250,
                MIDDLEWARE_MAX_QUEUE_AGE_MS=100,
            ),
            request_timeout_s=1.0,
        )
        self.addCleanup(pipeline.shutdown)
        frame = np.zeros((6, 8, 3), dtype=np.uint8)
        receipt = pipeline.publish_capture(frame, frame.copy())

        started_at = time.monotonic()
        with self.assertRaises(PerceptionFrameRejected) as raised:
            pipeline.detect(receipt)
        elapsed = time.monotonic() - started_at

        self.assertTrue(processor.started.is_set())
        self.assertEqual(raised.exception.reason, "source_age_exceeded")
        self.assertLess(elapsed, 0.8)
        self.assertEqual(processor.calls and len(processor.calls), 1)

    def test_detect_cleans_frame_tracking_after_request_timeout(self):
        class BlockingProcessor(FakeLaneProcessor):
            def __init__(self):
                super().__init__()
                self.started = threading.Event()
                self.release = threading.Event()

            def detect(self, frame, debug_frame=None):
                self.started.set()
                if not self.release.wait(1.0):
                    raise RuntimeError("test timed out waiting to release processor")
                return super().detect(frame, debug_frame)

        processor = BlockingProcessor()
        pipeline = PhysicalPerceptionPipeline(
            processor,
            mode="city",
            config=SimpleNamespace(
                DEBUG=False, STREAM=False,
                MIDDLEWARE_MAX_FRAME_AGE_MS=5000,
                MIDDLEWARE_WORKER_SHUTDOWN_TIMEOUT_S=0.5,
            ),
            request_timeout_s=0.05,
        )
        self.addCleanup(pipeline.shutdown)
        frame = np.zeros((6, 8, 3), dtype=np.uint8)
        receipt = pipeline.publish_capture(frame, frame.copy())
        self.assertTrue(processor.started.wait(0.5))

        with self.assertRaises(PerceptionRequestTimeout):
            pipeline.detect(receipt)

        processor.release.set()
        deadline = time.monotonic() + 0.5
        while pipeline.perception_node.worker_diagnostics()["in_flight"] and time.monotonic() < deadline:
            time.sleep(0.005)

        self.assertNotIn(receipt.sequence, pipeline._frame_keys)
        self.assertNotIn(receipt.sequence, pipeline._frame_deadlines)
        record = pipeline.coordinator.snapshot(
            now_ns=pipeline.context.clock.now_ns()
        )["frames"][-1]
        self.assertEqual(record["status"], "timeout")

    def test_detect_cleans_frame_tracking_when_no_lane_subscriber_accepts(self):
        pipeline, _ = self.make_pipeline(debug=False)
        frame = np.zeros((6, 8, 3), dtype=np.uint8)
        pipeline.perception_node._frame_subscription._set_enabled(False)
        receipt = pipeline.publish_capture(frame, frame.copy())

        self.assertEqual(receipt.resized_subscribers, 0)
        with self.assertRaisesRegex(RuntimeError, "no perception subscriber"):
            pipeline.detect(receipt)

        self.assertNotIn(receipt.sequence, pipeline._frame_keys)
        self.assertNotIn(receipt.sequence, pipeline._frame_deadlines)
        self.assertNotIn(receipt.sequence, pipeline._published_sequences)
        record = pipeline.coordinator.snapshot(
            now_ns=pipeline.context.clock.now_ns()
        )["frames"][-1]
        self.assertEqual(record["status"], "failed")
        self.assertIn("no perception subscriber", record["reason"])

    def test_stale_lane_input_is_a_typed_frame_rejection(self):
        pipeline, _ = self.make_pipeline(debug=False)
        old_timestamp = pipeline.context.clock.now_ns() - 1_000_000_000
        frame = np.zeros((4, 6, 3), dtype=np.uint8)
        header = MessageHeader(
            timestamp_ns=old_timestamp,
            sequence=71,
            frame_id="camera",
            source_node="/sensors/camera",
            valid=True,
            source_epoch="stale-input-test",
        )
        image = ImageFrame(
            header=header,
            width=6,
            height=4,
            channels=3,
            encoding="rgb8",
            data=frame,
        )

        # Feed the already-admitted callback directly. This isolates the lane
        # worker's own freshness gate from TopicBus queue-age pruning.
        pipeline.perception_node._on_frame(image)
        deadline = time.monotonic() + 0.5
        with pipeline._condition:
            while 71 not in pipeline._observation_errors and time.monotonic() < deadline:
                pipeline._condition.wait(max(0.0, deadline - time.monotonic()))
            self.assertIn(71, pipeline._observation_errors)

        receipt = CameraPublishReceipt(
            sequence=71,
            timestamp_ns=old_timestamp,
            raw_subscribers=1,
            resized_subscribers=1,
        )
        with self.assertRaises(PerceptionFrameRejected) as raised:
            pipeline.detect(receipt)
        self.assertEqual(raised.exception.reason, "source_age_exceeded")
        self.assertEqual(raised.exception.sequence, 71)
        self.assertEqual(
            pipeline.perception_node.last_error_sequence, 71
        )

    def test_failed_capture_does_not_refresh_camera_input_health(self):
        pipeline, _ = self.make_pipeline(debug=False)
        frame = np.zeros((6, 8, 3), dtype=np.uint8)
        future_timestamp = pipeline.context.clock.now_ns() + 1_000_000_000

        with self.assertRaisesRegex(ValueError, "future of the middleware clock"):
            pipeline.publish_capture(
                frame, frame.copy(), timestamp_ns=future_timestamp
            )

        camera_health = pipeline.input_health()["camera_input"]
        self.assertIsNone(camera_health["last_frame_at_ns"])
        self.assertIsNone(camera_health["age_ns"])
        self.assertFalse(camera_health["fresh"])
        self.assertFalse(pipeline._frame_keys)
        self.assertFalse(pipeline._frame_deadlines)

        tracked = pipeline.coordinator.snapshot(
            now_ns=pipeline.context.clock.now_ns()
        )["frames"]
        self.assertEqual(len(tracked), 1)
        self.assertEqual(tracked[0]["status"], "failed")

    def test_invalid_lane_observation_is_still_delivered_as_a_valid_message(self):
        pipeline, processor = self.make_pipeline(
            FakeLaneProcessor(valid=False), mode="race", debug=False
        )
        frame = np.zeros((6, 8, 3), dtype=np.uint8)
        receipt = pipeline.publish_capture(frame, frame.copy())
        result = pipeline.detect(receipt)
        self.assertFalse(result["perception_valid"])
        self.assertEqual(result["lane_type"], "none")
        self.assertFalse(result["crosswalk"])
        self.assertEqual(len(processor.calls), 1)

    def test_latest_frame_queue_drops_obsolete_capture_before_perception(self):
        pipeline, processor = self.make_pipeline(debug=False)
        first = np.full((4, 6, 3), 1, dtype=np.uint8)
        second = np.full((4, 6, 3), 2, dtype=np.uint8)
        stale_receipt = pipeline.publish_capture(first, first.copy())
        latest_receipt = pipeline.publish_capture(second, second.copy())
        result = pipeline.detect(latest_receipt)
        self.assertEqual(len(processor.calls), 1)
        np.testing.assert_array_equal(processor.calls[0][0], second)
        self.assertEqual(result["lane_type"], "both")
        with self.assertRaisesRegex(RuntimeError, "was not delivered"):
            pipeline.detect(stale_receipt)

    def test_slow_worker_replaces_pending_frames_and_processes_latest(self):
        class BlockingProcessor(FakeLaneProcessor):
            def __init__(self):
                super().__init__()
                self.first_started = threading.Event()
                self.release_first = threading.Event()
                self.latest_finished = threading.Event()

            def detect(self, frame, debug_frame=None):
                marker = int(frame[0, 0, 0])
                if marker == 1:
                    self.first_started.set()
                    if not self.release_first.wait(1.5):
                        raise RuntimeError("test timed out waiting to release first frame")
                result = super().detect(frame, debug_frame)
                if marker == 3:
                    self.latest_finished.set()
                return result

        processor = BlockingProcessor()
        config = SimpleNamespace(
            DEBUG=False, STREAM=False, MIDDLEWARE_MAX_FRAME_AGE_MS=5000
        )
        pipeline = PhysicalPerceptionPipeline(
            processor, mode="city", config=config
        )
        self.addCleanup(pipeline.shutdown)

        def frame(marker, sequence):
            data = np.full((4, 6, 3), marker, dtype=np.uint8)
            header = MessageHeader(
                timestamp_ns=pipeline.context.clock.now_ns(),
                sequence=sequence,
                frame_id="camera",
                source_node="/sensors/camera",
                valid=True,
                source_epoch="mailbox-test-epoch",
            )
            return ImageFrame(
                header=header,
                width=6,
                height=4,
                channels=3,
                encoding="rgb8",
                data=data,
            )

        # Feed the node's already-validated frame callback directly. Topic
        # transport/Executor scheduling is covered by the surrounding adapter
        # tests; this test isolates mailbox and worker backpressure semantics.
        pipeline.perception_node._on_frame(frame(1, 1))
        self.assertTrue(processor.first_started.wait(0.5))

        pipeline.perception_node._on_frame(frame(2, 2))
        deadline = time.monotonic() + 0.5
        mailbox = pipeline.perception_node.worker_diagnostics()["mailbox"]
        while mailbox["accepted"] < 2 and time.monotonic() < deadline:
            time.sleep(0.005)
            mailbox = pipeline.perception_node.worker_diagnostics()["mailbox"]
        self.assertGreaterEqual(mailbox["accepted"], 2)

        pipeline.perception_node._on_frame(frame(3, 3))
        deadline = time.monotonic() + 0.5
        mailbox = pipeline.perception_node.worker_diagnostics()["mailbox"]
        while mailbox["replaced"] < 1 and time.monotonic() < deadline:
            time.sleep(0.005)
            mailbox = pipeline.perception_node.worker_diagnostics()["mailbox"]
        self.assertEqual(mailbox["replaced"], 1)
        self.assertEqual(mailbox["pending"], 1)

        processor.release_first.set()
        self.assertTrue(processor.latest_finished.wait(1.0))
        processed_markers = [int(call[0][0, 0, 0]) for call in processor.calls]
        self.assertEqual(processed_markers, [1, 3])
        self.assertEqual(
            pipeline.perception_node.worker_diagnostics()["mailbox"]["taken"], 2
        )

    def test_detector_failure_is_reported_to_the_physical_cycle(self):
        pipeline, _ = self.make_pipeline(FakeLaneProcessor(fail=True), debug=False)
        frame = np.zeros((4, 6, 3), dtype=np.uint8)
        receipt = pipeline.publish_capture(frame, frame.copy())
        with self.assertRaisesRegex(RuntimeError, "synthetic detector failure"):
            pipeline.detect(receipt)
        self.assertEqual(pipeline.perception_node.last_error_sequence, receipt.sequence)
        self.assertGreater(
            pipeline.graph()["metrics"]["counters"].get(
                "perception.processing_errors", 0
            ),
            0,
        )

    def test_lane_detector_is_critical_and_reports_runtime_deactivation(self):
        faults = []
        processor = FakeLaneProcessor()
        config = SimpleNamespace(
            DEBUG=False,
            STREAM=False,
            MIDDLEWARE_LANE_HEARTBEAT_TIMEOUT_NS=350_000_000,
        )
        pipeline = PhysicalPerceptionPipeline(
            processor,
            mode="city",
            config=config,
            runtime_fault_handler=lambda node, reason, affected: faults.append(
                (node, reason, tuple(affected))
            ),
        )
        self.addCleanup(pipeline.shutdown)

        policy = pipeline.context.supervisor.snapshot()["nodes"][
            "/perception/city/lane_detector"
        ]
        self.assertTrue(policy["critical"])
        # Lane inference liveness is enforced by bounded frame requests and
        # capture freshness, not a Supervisor heartbeat that can expire while
        # OpenCV is legitimately using the worker thread.
        self.assertIsNone(policy["heartbeat_timeout_ns"])

        self.assertTrue(
            pipeline.context.supervisor.report_fault(
                "/perception/city/lane_detector", "synthetic lane heartbeat fault"
            )
        )
        self.assertFalse(pipeline.context.supervisor.snapshot()["started"])
        self.assertTrue(faults)
        self.assertEqual(faults[0][0], "/modes/city/runtime")
        self.assertEqual(faults[0][1], "mode bridge deactivated")
        self.assertFalse(pipeline.context.supervisor.snapshot()["nodes"][
            "/perception/city/lane_detector"
        ]["state"] == "active")

    def test_idle_lane_worker_uses_request_liveness_not_heartbeat_lease(self):
        class Processor:
            def detect(self, frame, debug_frame=None):
                return FakeLaneProcessor().detect(frame, debug_frame)

        pipeline = PhysicalPerceptionPipeline(
            Processor(),
            mode="city",
            config=SimpleNamespace(
                DEBUG=False,
                STREAM=False,
                MIDDLEWARE_LANE_HEARTBEAT_TIMEOUT_NS=250_000_000,
            ),
        )
        self.addCleanup(pipeline.shutdown)

        node_name = "/perception/city/lane_detector"
        snapshot = pipeline.context.supervisor.snapshot()
        self.assertIsNone(
            snapshot["nodes"][node_name]["heartbeat_timeout_ns"]
        )
        self.assertTrue(pipeline.perception_node.worker_diagnostics()["thread_alive"])

        deadline = time.monotonic() + 0.7
        while time.monotonic() < deadline:
            time.sleep(0.02)
            snapshot = pipeline.context.supervisor.snapshot()
            self.assertTrue(snapshot["started"], snapshot)
            self.assertEqual(snapshot["nodes"][node_name]["state"], "active", snapshot)
            self.assertTrue(pipeline.perception_node.worker_diagnostics()["thread_alive"])

        # Cancellation suspends pending perception work, not the worker itself.
        pipeline.perception_node.cancel_pending()
        deadline = time.monotonic() + 0.35
        while time.monotonic() < deadline:
            time.sleep(0.02)
            snapshot = pipeline.context.supervisor.snapshot()
            self.assertTrue(snapshot["started"], snapshot)
            self.assertEqual(snapshot["nodes"][node_name]["state"], "active", snapshot)
            self.assertTrue(pipeline.perception_node.worker_diagnostics()["thread_alive"])

    def test_slow_lane_detector_does_not_block_executor_dispatch(self):
        class BlockingProcessor:
            def __init__(self):
                self.started = threading.Event()
                self.release = threading.Event()

            def detect(self, frame, debug_frame=None):
                self.started.set()
                if not self.release.wait(1.0):
                    raise RuntimeError("test detector release timed out")
                return FakeLaneProcessor().detect(frame, debug_frame)

        processor = BlockingProcessor()
        pipeline = PhysicalPerceptionPipeline(
            processor,
            mode="city",
            config=SimpleNamespace(
                DEBUG=False, STREAM=False,
                MIDDLEWARE_MAX_FRAME_AGE_MS=1000,
            ),
            request_timeout_s=1.5,
        )
        self.addCleanup(pipeline.shutdown)
        frame = np.zeros((8, 10, 3), dtype=np.uint8)
        before = pipeline.runner.snapshot()["dispatch_count"]
        receipt = pipeline.publish_capture(frame, frame.copy())

        try:
            self.assertTrue(processor.started.wait(0.5))
            deadline = time.monotonic() + 0.25
            while (
                pipeline.runner.snapshot()["dispatch_count"] <= before + 1
                and time.monotonic() < deadline
            ):
                time.sleep(0.005)
            self.assertGreater(
                pipeline.runner.snapshot()["dispatch_count"],
                before + 1,
                "executor dispatch must continue while lane inference is blocked",
            )
        finally:
            processor.release.set()

        result = pipeline.detect(receipt)
        self.assertTrue(result["perception_valid"])
        self.assertEqual(pipeline.perception_node.last_processed_sequence, receipt.sequence)

    def test_arduino_telemetry_preserves_receive_time_and_rejects_stale_records(self):
        class FakeTelemetryConnection:
            enabled = True

            def __init__(self):
                self.records = []

            def telemetry_records(self, limit=1):
                return self.records[-limit:] if limit else list(self.records)

        connection = FakeTelemetryConnection()
        pipeline = PhysicalPerceptionPipeline(
            FakeLaneProcessor(),
            mode="city",
            config=SimpleNamespace(DEBUG=False, STREAM=False),
            arduino_connection=connection,
            telemetry_parser=lambda line: {"rpm": 123} if line.startswith("RPM") else None,
        )
        self.addCleanup(pipeline.shutdown)

        received_at = time.monotonic() - 0.25
        connection.records.append({
            "line": "RPM 123",
            "received_at": received_at,
        })
        published = []
        publisher = pipeline.telemetry_node.publisher
        original_publish = publisher.publish

        def capture_publish(message):
            accepted = original_publish(message)
            published.append((message, accepted))
            return accepted

        publisher.publish = capture_publish
        pipeline.telemetry_node._publish_new_records()
        self.assertEqual(len(published), 1)
        message, accepted = published[0]
        self.assertGreaterEqual(accepted, 1)
        pipeline.runner.wake()

        deadline = time.monotonic() + 0.5
        received = pipeline.latest_hardware_telemetry()
        while received is None and time.monotonic() < deadline:
            time.sleep(0.005)
            received = pipeline.latest_hardware_telemetry()
        self.assertIs(received, message)
        self.assertEqual(
            message.received_at_ns,
            int(received_at * 1_000_000_000),
        )
        age_ns = time.monotonic_ns() - message.header.timestamp_ns
        self.assertGreaterEqual(age_ns, 200_000_000)
        self.assertLess(age_ns, 400_000_000)
        self.assertEqual(dict(message.parsed_status), {"rpm": 123})

        stale = ArduinoTelemetry(
            header=MessageHeader(
                timestamp_ns=max(0, pipeline.context.clock.now_ns() - 1_500_000_000),
                sequence=message.header.sequence + 1,
                source_node=message.header.source_node,
                source_epoch=message.header.source_epoch,
            ),
            received_at_ns=message.received_at_ns,
            line="RPM 1",
            parsed_status={"rpm": 1},
        )
        pipeline._receive_hardware_telemetry(stale)
        self.assertIs(pipeline.latest_hardware_telemetry(), message)
        self.assertEqual(
            pipeline.context.metrics.snapshot()["counters"].get(
                "hardware.telemetry_rejected", 0
            ),
            1,
        )

        replay = ArduinoTelemetry(
            header=MessageHeader(
                timestamp_ns=pipeline.context.clock.now_ns(),
                sequence=message.header.sequence,
                source_node=message.header.source_node,
                source_epoch=message.header.source_epoch,
            ),
            received_at_ns=message.received_at_ns,
            line="RPM 2",
            parsed_status={"rpm": 2},
        )
        pipeline._receive_hardware_telemetry(replay)
        self.assertIs(pipeline.latest_hardware_telemetry(), message)
        self.assertEqual(
            pipeline.context.metrics.snapshot()["counters"].get(
                "hardware.telemetry_replayed", 0
            ),
            1,
        )

    def test_safety_critical_parameter_updates_require_confirmed_disarmed_controller(self):
        class Controller:
            without_arduino = True
            current_pwm = 0
            motion_inhibited = True
            _motion_release_required = True

            def hardware_ready(self):
                return True

        controller = Controller()
        processor = FakeLaneProcessor()
        pipeline = PhysicalPerceptionPipeline(
            processor,
            mode="city",
            config=SimpleNamespace(DEBUG=False, STREAM=False),
            controller=controller,
        )
        self.addCleanup(pipeline.shutdown)
        store = pipeline.context.parameters
        store.declare(
            "controller/max_pwm",
            100,
            descriptor=ParameterDescriptor(requires_disarmed=True),
        )

        store.set("controller/max_pwm", 90)
        self.assertEqual(store.get("controller/max_pwm"), 90)

        controller.motion_inhibited = False
        with self.assertRaises(PermissionError):
            store.set("controller/max_pwm", 80)
        self.assertEqual(store.get("controller/max_pwm"), 90)

        controller.motion_inhibited = True
        controller.current_pwm = 5
        with self.assertRaises(PermissionError):
            store.set("controller/max_pwm", 70)
        self.assertEqual(store.get("controller/max_pwm"), 90)

        controller.current_pwm = 0
        controller._motion_release_required = False
        with self.assertRaises(PermissionError):
            store.set("controller/max_pwm", 60)
        self.assertEqual(store.get("controller/max_pwm"), 90)

    def test_invalid_lane_worker_shutdown_timeout_uses_safe_default(self):
        pipeline = PhysicalPerceptionPipeline(
            FakeLaneProcessor(),
            mode="city",
            config=SimpleNamespace(
                DEBUG=False,
                STREAM=False,
                MIDDLEWARE_WORKER_SHUTDOWN_TIMEOUT_S="not-a-number",
            ),
        )

        errors = pipeline.shutdown()

        self.assertEqual(errors, ())
        self.assertTrue(pipeline.closed)
        self.assertTrue(pipeline.context.closed)

    def test_shutdown_is_idempotent_and_does_not_own_camera_hardware(self):
        pipeline, _ = self.make_pipeline()
        self.assertEqual(pipeline.shutdown(), ())
        self.assertEqual(pipeline.shutdown(), ())
        self.assertTrue(pipeline.closed)
        with self.assertRaisesRegex(RuntimeError, "closed"):
            pipeline.publish_capture(np.zeros((2, 2, 3), dtype=np.uint8))


    def test_lane_metadata_is_bounded_without_dropping_lane_control_fields(self):
        huge = list(range(4097))
        deep = 1
        for _ in range(18):
            deep = [deep]
        processor = FakeLaneProcessor(extra={
            "huge_metadata": huge,
            "deep_metadata": deep,
            "safe_metadata": {"state": "TRACKED", "track_id": 9},
        })
        pipeline, _ = self.make_pipeline(processor, debug=False)
        frame = np.zeros((6, 8, 3), dtype=np.uint8)
        receipt = pipeline.publish_capture(frame, frame.copy())
        result = pipeline.detect(receipt)

        self.assertTrue(result["perception_valid"])
        self.assertEqual(result["steering_angle"], 93.5)
        self.assertNotIn("huge_metadata", result)
        self.assertNotIn("deep_metadata", result)
        self.assertEqual(result["safe_metadata"], {"state": "TRACKED", "track_id": 9})

if __name__ == "__main__":
    unittest.main()
