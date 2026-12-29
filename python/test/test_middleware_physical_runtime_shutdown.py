"""Physical-mode middleware teardown diagnostics."""
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import modes.city.config_city as city_config
from modes.city.behaviors.crosswalk import CrosswalkBehaviorMixin
from modes.physical_runtime import PhysicalModeRuntimeMixin
from middleware import FrameKey, MiddlewareContext, WorkerRegistry
from middleware.pipeline import PerceptionRequestTimeout


class _Runtime(PhysicalModeRuntimeMixin):
    @property
    def runtime_config(self):
        return self.config


class _Pipeline:
    def __init__(self, errors=()):
        self.context = SimpleNamespace(runner=None, closed=False)
        self.errors = tuple(errors)
        self.closed = False

    def shutdown(self):
        self.closed = True
        self.context.closed = True
        return self.errors


class _DetectorRuntime(_Runtime):
    def __init__(self, fail_timeout=True):
        self.config = SimpleNamespace()
        self.fail_timeout = fail_timeout
        self.stop_calls = 0

    def _detect_lane(self, frame, debug_frame=None):
        if self.fail_timeout:
            raise PerceptionRequestTimeout(sequence=1, timeout_s=0.01)
        return {"perception_valid": True}

    def _maintain_perception_safety_stop(self):
        self.stop_calls += 1
        return True


class PhysicalRuntimeShutdownTests(unittest.TestCase):
    def make_runtime(self, pipeline):
        runtime = _Runtime()
        runtime.config = SimpleNamespace(middleware_context=pipeline.context)
        runtime._perception_middleware = pipeline
        runtime._last_camera_publish_receipt = object()
        return runtime

    def test_shutdown_cleanup_errors_are_logged_and_returned(self):
        pipeline = _Pipeline(("node /perception/sign/detector: worker did not stop",))
        runtime = self.make_runtime(pipeline)

        with self.assertLogs(
            "test_middleware_physical_runtime_shutdown", level="ERROR"
        ) as captured:
            errors = runtime._shutdown_perception_middleware()

        self.assertEqual(errors, pipeline.errors)
        self.assertIn("worker did not stop", captured.output[0])
        self.assertTrue(pipeline.closed)
        self.assertIsNone(runtime._perception_middleware)
        self.assertIsNone(runtime._last_camera_publish_receipt)
        self.assertFalse(hasattr(runtime.config, "middleware_context"))

    def test_clean_shutdown_returns_empty_tuple_without_error_log(self):
        pipeline = _Pipeline()
        runtime = self.make_runtime(pipeline)

        errors = runtime._shutdown_perception_middleware()

        self.assertEqual(errors, ())
        self.assertTrue(pipeline.closed)
        self.assertFalse(hasattr(runtime.config, "middleware_context"))

    def test_lane_request_timeout_latches_safe_hold_and_recovers_on_fresh_result(self):
        runtime = _DetectorRuntime(fail_timeout=True)

        self.assertIsNone(runtime._detect_lane_or_hold(object()))
        self.assertEqual(runtime.stop_calls, 1)
        self.assertTrue(
            runtime._mode_runtime_fault_perception_request_timeout
        )

        runtime.fail_timeout = False
        result = runtime._detect_lane_or_hold(object())
        self.assertEqual(result, {"perception_valid": True})
        self.assertEqual(runtime.stop_calls, 1)
        self.assertFalse(
            runtime._mode_runtime_fault_perception_request_timeout
        )

    def test_stop_helper_can_run_before_teardown(self):
        events = []

        class Control:
            def stop(self, reason=None):
                events.append(("stop", reason))
                return True

        runtime = _Runtime()
        runtime.config = SimpleNamespace()
        runtime.control = Control()
        self.assertTrue(runtime._stop_actuators_before_teardown())
        events.append(("middleware", None))
        self.assertEqual(
            events,
            [("stop", "runtime_shutdown"), ("middleware", None)],
        )

    def test_middleware_fault_latches_host_gate_without_background_serial_stop(self):
        calls = []

        class Control:
            def set_motion_inhibited(self, inhibited, reason=None):
                calls.append(("inhibit", inhibited, reason))
                return True

            def stop(self, reason=None):
                calls.append(("stop", reason))
                return True

        runtime = _Runtime()
        runtime.config = SimpleNamespace()
        runtime.control = Control()

        runtime._queue_middleware_runtime_fault(
            "/perception/city/lane_detector",
            "heartbeat_timeout",
            ("/modes/city/runtime",),
        )

        self.assertEqual(
            calls,
            [("inhibit", True, "middleware_critical_fault")],
        )
        self.assertTrue(runtime._middleware_fault_event.is_set())
        self.assertFalse(any(call[0] == "stop" for call in calls))

    def test_graph_restart_cannot_release_motion_before_confirmed_stop(self):
        class Supervisor:
            started = False

            def snapshot(self):
                return {"started": self.started}

        class Control:
            def set_motion_inhibited(self, inhibited, reason=None):
                return True

        class Runtime(_Runtime):
            def __init__(self):
                self.config = SimpleNamespace()
                self.control = Control()
                self._perception_safety_stop_confirmed = False
                self.stop_confirmed = False
                self.stop_calls = 0

            def _set_mode_runtime_fault(self, name, active, message):
                setattr(self, "_fault_" + name, bool(active))

            def _maintain_perception_safety_stop(self):
                self.stop_calls += 1
                self._perception_safety_stop_confirmed = self.stop_confirmed
                return self.stop_confirmed

        runtime = Runtime()
        supervisor = Supervisor()
        pipeline = SimpleNamespace(
            context=SimpleNamespace(supervisor=supervisor),
            _requests_cancelled=True,
            closed=False,
        )
        runtime._perception_middleware = pipeline
        runtime._queue_middleware_runtime_fault(
            "/perception/city/lane_detector",
            "heartbeat_timeout",
            ("/modes/city/runtime",),
        )

        self.assertTrue(runtime._consume_middleware_runtime_fault())
        self.assertTrue(runtime._middleware_runtime_fault_latched)
        self.assertFalse(runtime._perception_safety_stop_confirmed)

        supervisor.started = True
        pipeline._requests_cancelled = False
        self.assertTrue(runtime._consume_middleware_runtime_fault())
        self.assertTrue(runtime._middleware_runtime_fault_latched)

        runtime.stop_confirmed = True
        self.assertTrue(runtime._consume_middleware_runtime_fault())
        self.assertTrue(runtime._middleware_runtime_fault_latched)
        self.assertFalse(runtime._consume_middleware_runtime_fault())
        self.assertFalse(runtime._middleware_runtime_fault_latched)

    def test_runtime_registry_reports_mode_owned_camera_process(self):
        class CameraProcess:
            name = "camera-capture"
            pid = 4321

            def is_alive(self):
                return True

        runtime = _Runtime()
        runtime.config = SimpleNamespace(
            RUNTIME_EXECUTION_CONFIG=SimpleNamespace(camera_backend="process")
        )
        runtime.camera = SimpleNamespace(
            _shared_capture=SimpleNamespace(_process=CameraProcess()),
            frame_sequence=19,
            measured_frame_rate=24.0,
        )
        pipeline = SimpleNamespace(worker_registry=WorkerRegistry())

        runtime._register_runtime_worker_diagnostics(pipeline)

        by_name = {
            item["name"]: item
            for item in pipeline.worker_registry.snapshot()["workers"]
        }
        camera = by_name["camera_capture"]
        self.assertEqual(camera["state"], "running")
        self.assertEqual(camera["backend"], "process")
        self.assertEqual(camera["details"]["worker"]["pid"], 4321)
        self.assertEqual(camera["details"]["frame_sequence"], 19)
        self.assertEqual(by_name["stream_renderer"]["state"], "not_started")

    def test_lane_input_acceptance_records_the_original_camera_frame_key(self):
        context = MiddlewareContext(trace_mode="detailed")
        self.addCleanup(context.shutdown)
        frame_key = FrameKey("run-control", "camera-epoch", 23).as_dict()
        observed_contexts = []

        class Control:
            def set_motion_safety_context(self, value):
                observed_contexts.append(value)
                return True

        runtime = _Runtime()
        runtime.config = SimpleNamespace(middleware_context=context)
        runtime.control = Control()
        runtime._perception_middleware = SimpleNamespace(trace=context.trace)
        runtime._consume_middleware_runtime_fault = lambda: False
        runtime._set_mode_runtime_fault = lambda *args, **kwargs: None
        runtime._detect_lane = lambda frame, debug_frame=None: {
            "lane_type": "both",
            "perception_valid": True,
            "_middleware_safety_context": {
                "timestamp_ns": context.clock.now_ns(),
                "sequence": 23,
                "source_node": "/perception/city/lane_detector",
                "source_epoch": "lane-worker-epoch",
                "frame_key": frame_key,
            },
        }

        result = runtime._detect_lane_or_hold(object())

        self.assertTrue(result["perception_valid"])
        self.assertEqual(len(observed_contexts), 1)
        self.assertEqual(observed_contexts[0]["frame_key"], frame_key)
        event = next(
            item for item in context.trace.snapshot()["events"]
            if item["event"] == "control_input_accepted"
        )
        self.assertEqual(event["frame"], frame_key)
        self.assertEqual(event["details"]["lane_type"], "both")
        self.assertEqual(event["details"]["source_sequence"], 23)

    def test_apriltag_decision_consumption_uses_detector_frame_provenance(self):
        context = MiddlewareContext(trace_mode="detailed")
        self.addCleanup(context.shutdown)
        frame_key = FrameKey("run-tag", "camera-epoch", 41).as_dict()
        provenance = {
            "frame_key": frame_key,
            "detector": "apriltag",
            "detector_request_sequence": 12,
            "detector_source_epoch": "apriltag-epoch",
        }
        runtime = _Runtime()
        runtime.config = SimpleNamespace()
        runtime._perception_middleware = SimpleNamespace(
            closed=False, context=context, trace=context.trace
        )

        recorded = runtime._trace_auxiliary_decision_consumed(
            "apriltag",
            provenance,
            decision="tag_detected",
            details={"tag_id": 5, "stop_seen": False},
        )

        self.assertTrue(recorded)
        event = next(
            item for item in context.trace.snapshot()["events"]
            if item["event"] == "detector_decision_consumed"
        )
        self.assertEqual(event["frame"], frame_key)
        self.assertEqual(event["stage"], "apriltag_decision")
        self.assertEqual(event["outcome"], "tag_detected")
        self.assertEqual(event["details"]["detector_request_sequence"], 12)
        self.assertEqual(event["details"]["tag_id"], 5)
        self.assertFalse(event["details"]["stop_seen"])

    def test_object_detection_client_keeps_exact_capture_provenance_for_mode_consumer(self):
        context = MiddlewareContext(trace_mode="detailed")
        self.addCleanup(context.shutdown)
        frame_key = FrameKey("run-object", "camera-epoch", 62).as_dict()
        observed = []

        class ObjectClient:
            last_result_provenance = {
                "frame_key": frame_key,
                "detector": "object",
                "detector_request_sequence": 19,
            }

        class Pipeline:
            closed = False
            object_client = ObjectClient()

            def detect_object(self, frame, *, timestamp_ns, source_frame_key):
                observed.append((frame, timestamp_ns, source_frame_key))
                return True, 87.5, {"valid": True}

        runtime = _Runtime()
        runtime.config = SimpleNamespace()
        runtime._perception_middleware = Pipeline()
        runtime._camera_capture_timestamp_ns = lambda: 123_000_000
        runtime._current_camera_frame_key = lambda: frame_key
        frame = object()

        result = runtime._detect_object(frame)

        self.assertEqual(result, (True, 87.5, {"valid": True}))
        self.assertEqual(
            observed,
            [(frame, 123_000_000, frame_key)],
        )
        self.assertEqual(
            runtime._last_object_provenance["frame_key"], frame_key
        )
        self.assertEqual(
            runtime._last_object_provenance["detector_request_sequence"], 19
        )

    def test_city_traffic_light_decision_is_linked_to_camera_frame_and_dwell(self):
        context = MiddlewareContext(trace_mode="detailed")
        self.addCleanup(context.shutdown)
        frame_key = FrameKey("run-traffic", "camera-epoch", 73).as_dict()
        observed_calls = []

        class GreenWindow:
            window_size = 3
            required_green = 2
            green_count = 1

            def observe(self, color, token):
                observed_calls.append((color, token))
                return False

        probe_type = type(
            "CrosswalkProbe",
            (PhysicalModeRuntimeMixin, CrosswalkBehaviorMixin),
            {},
        )
        runtime = probe_type()
        runtime.config = SimpleNamespace(
            middleware_context=context,
            CROSSWALK_SLEEP=3.0,
            TRAFFIC_LIGHTS_ENABLED=True,
            TRAFFIC_LIGHT_WAIT_BEFORE_CHECK=False,
        )
        runtime._perception_middleware = SimpleNamespace(
            closed=False, context=context, trace=context.trace
        )
        runtime._last_traffic_light_provenance = {
            "frame_key": frame_key,
            "detector": "traffic_light",
            "detector_request_sequence": 29,
            "result_age_ns": 18_000_000,
        }
        runtime.traffic_light_window = GreenWindow()
        runtime._traffic_light_status = ""
        runtime._traffic_light_last_state = None
        runtime.crosswalk_time_start = time.monotonic() - 0.25
        runtime.last_tag = None
        runtime.camera = SimpleNamespace(
            last_capture_valid=True,
            last_capture_at=987.654,
        )
        runtime.control = SimpleNamespace(
            record_event=lambda *_args, **_kwargs: None
        )
        runtime.metrics = None
        runtime._shutdown_requested = lambda: False
        runtime._detect_traffic_light = lambda _frame: ("GREEN", None)

        # CrosswalkBehaviorMixin reads the live City module configuration,
        # not the runtime's generic config reference.
        with patch.object(city_config, "TRAFFIC_LIGHTS_ENABLED", True), patch.object(
            city_config, "TRAFFIC_LIGHT_WAIT_BEFORE_CHECK", False
        ), patch.object(city_config, "CROSSWALK_SLEEP", 3.0):
            # A first green result is only a candidate, not permission to move.
            self.assertFalse(runtime.check_crosswalk(object()))

        self.assertEqual(observed_calls, [("GREEN", 987.654)])
        event = next(
            item for item in context.trace.snapshot()["events"]
            if item["event"] == "detector_decision_consumed"
            and item["details"].get("detector") == "traffic_light"
        )
        self.assertEqual(event["frame"], frame_key)
        self.assertEqual(event["stage"], "traffic_light_decision")
        self.assertEqual(event["outcome"], "green_pending")
        self.assertEqual(event["details"]["detector_request_sequence"], 29)
        self.assertEqual(event["details"]["green_count"], 1)
        self.assertEqual(event["details"]["green_required"], 2)
        self.assertEqual(event["details"]["window_size"], 3)
        self.assertFalse(event["details"]["accepted_for_crossing"])
        self.assertFalse(event["details"]["dwell_complete"])

    def test_sign_decision_consumption_records_exact_detector_capture(self):
        context = MiddlewareContext(trace_mode="detailed")
        self.addCleanup(context.shutdown)
        frame_key = FrameKey("run-sign", "camera-epoch", 31).as_dict()

        class SignClient:
            def source_frame_key_for_request(self, request_id):
                return dict(frame_key) if request_id == 77 else None

        runtime = _Runtime()
        runtime.config = SimpleNamespace()
        runtime._perception_middleware = SimpleNamespace(
            closed=False,
            context=context,
            trace=context.trace,
        )
        runtime.sign_detector = SignClient()

        recorded = runtime._trace_sign_decision_consumed(
            77,
            {"text": "STOP", "confidence": 0.91},
            accepted=False,
            uncertain_stop_candidate=True,
            stop_seen=False,
            tag_id=None,
            phase="monitor",
            confidence_ok=False,
        )

        self.assertTrue(recorded)
        event = next(
            item for item in context.trace.snapshot()["events"]
            if item["event"] == "detector_decision_consumed"
        )
        self.assertEqual(event["frame"], frame_key)
        self.assertEqual(event["stage"], "sign_decision")
        self.assertEqual(event["outcome"], "uncertain_stop_candidate")
        self.assertEqual(event["details"]["detector_request_id"], 77)
        self.assertEqual(event["details"]["label"], "STOP")
        self.assertFalse(event["details"]["accepted"])
        self.assertTrue(event["details"]["uncertain_stop_candidate"])
        self.assertEqual(event["details"]["phase"], "monitor")
        self.assertFalse(event["details"]["confidence_ok"])

    def test_new_camera_capture_clears_previous_motion_safety_context(self):
        events = []
        frame = object()
        resized = object()

        class Control:
            def set_motion_safety_context(self, value):
                events.append(value)
                return True

        class Camera:
            def capture_frame(self, *, with_resize=True):
                events.append(("capture", with_resize))
                return frame, resized

        runtime = _Runtime()
        runtime.config = SimpleNamespace()
        runtime.control = Control()
        runtime.camera = Camera()

        captured_frame, captured_resized = runtime._capture_camera_frame()

        self.assertIs(captured_frame, frame)
        self.assertIs(captured_resized, resized)
        self.assertEqual(events, [None, ("capture", True)])
        self.assertIs(runtime._last_captured_frame, frame)
        self.assertIsNone(runtime._last_camera_publish_receipt)

    def test_shutdown_without_pipeline_is_a_noop(self):
        runtime = _Runtime()
        runtime.config = SimpleNamespace()

        self.assertEqual(runtime._shutdown_perception_middleware(), ())


if __name__ == "__main__":
    unittest.main()
