"""Runtime profile, bounded trace, and freshness contract tests."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from middleware import (
    FrameKey,
    FreshnessGuard,
    MiddlewareRuntimeOptions,
    PipelineCoordinator,
    TraceRecorder,
)
from utils.parser import parse_args


class MiddlewareRuntimeOptionsTests(unittest.TestCase):
    def test_balanced_profile_preserves_cooperative_defaults(self):
        options = MiddlewareRuntimeOptions.from_config(SimpleNamespace())
        self.assertTrue(options.enabled)
        self.assertEqual(options.profile, "balanced")
        self.assertEqual(options.executor, "cooperative")
        self.assertEqual(options.trace_mode, "off")
        self.assertTrue(options.telemetry_enabled)
        self.assertEqual(options.max_frame_age_ns, 250_000_000)

    def test_profiles_choose_only_documented_dispatch_and_trace_modes(self):
        low_latency = MiddlewareRuntimeOptions.from_config(
            SimpleNamespace(MIDDLEWARE_PROFILE="low-latency")
        )
        diagnostic = MiddlewareRuntimeOptions.from_config(
            SimpleNamespace(MIDDLEWARE_PROFILE="diagnostic")
        )
        self.assertEqual(low_latency.executor, "event-wakeup")
        self.assertEqual(low_latency.trace_mode, "off")
        self.assertEqual(diagnostic.executor, "cooperative")
        self.assertEqual(diagnostic.trace_mode, "detailed")

    def test_cli_overrides_config_and_validates_disabled_middleware(self):
        args = parse_args([
            "--mode", "city",
            "--no-middleware",
            "--middleware-profile", "diagnostic",
            "--middleware-executor", "event-wakeup",
            "--middleware-trace", "summary",
            "--middleware-max-frame-age-ms", "120",
            "--middleware-request-timeout-ms", "750",
            "--no-middleware-telemetry",
        ])
        config = SimpleNamespace(MIDDLEWARE_ENABLED=True)
        options = MiddlewareRuntimeOptions.from_config(
            config,
            overrides={
                "enabled": args.middleware_enabled,
                "profile": args.middleware_profile,
                "executor": args.middleware_executor,
                "trace_mode": args.middleware_trace,
                "max_frame_age_ms": args.middleware_max_frame_age_ms,
                "request_timeout_ms": args.middleware_request_timeout_ms,
                "telemetry_enabled": args.middleware_telemetry_enabled,
            },
        )
        self.assertFalse(options.enabled)
        self.assertEqual(options.executor, "event-wakeup")
        self.assertEqual(options.trace_mode, "summary")
        self.assertEqual(options.max_frame_age_ns, 120_000_000)
        self.assertEqual(options.request_timeout_s, 0.75)
        self.assertFalse(options.telemetry_enabled)

    def test_trace_file_requires_enabled_trace_mode(self):
        with self.assertRaisesRegex(ValueError, "requires trace_mode"):
            MiddlewareRuntimeOptions(trace_path="trace.jsonl")


class TraceRecorderTests(unittest.TestCase):
    def test_trace_is_bounded_and_excludes_non_scalar_payloads(self):
        trace = TraceRecorder("detailed", capacity=2)
        key = FrameKey("run-1", "camera-epoch", 4)
        trace.record("frame_started", frame_key=key)
        trace.record("stage_completed", frame_key=key, stage="lane", duration_ns=10)
        trace.record("frame_completed", frame_key=key, details={
            "safe": 1,
            "array": [1, 2, 3],
        })
        snapshot = trace.snapshot(limit=10)
        self.assertEqual(snapshot["count"], 2)
        self.assertEqual(snapshot["dropped"], 1)
        self.assertNotIn("array", snapshot["events"][-1]["details"])
        self.assertEqual(snapshot["events"][-1]["frame"]["sequence"], 4)

    def test_jsonl_export_contains_only_retained_metadata(self):
        trace = TraceRecorder("summary", capacity=4)
        trace.record("frame_started", frame_key=FrameKey("run", "epoch", 1))
        trace.record("stage_started", stage="lane")  # filtered in summary mode
        trace.record("frame_completed", outcome="completed")
        with TemporaryDirectory() as directory:
            path = Path(directory) / "trace.jsonl"
            written = trace.export_jsonl(str(path))
            self.assertEqual(written, str(path))
            rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([row["event"] for row in rows], ["frame_started", "frame_completed"])


class FreshnessGuardTests(unittest.TestCase):
    def test_rejects_future_stale_and_expired_samples(self):
        self.assertEqual(
            FreshnessGuard.check(110, now_ns=100, max_age_ns=20).reason,
            "future_timestamp",
        )
        self.assertEqual(
            FreshnessGuard.check(1, now_ns=100, max_age_ns=20).reason,
            "source_age_exceeded",
        )
        self.assertEqual(
            FreshnessGuard.check(
                95, now_ns=100, max_age_ns=20, deadline_ns=100
            ).reason,
            "pipeline_deadline_expired",
        )
        fresh = FreshnessGuard.check(95, now_ns=100, max_age_ns=20)
        self.assertTrue(fresh.fresh)
        self.assertEqual(fresh.age_ns, 5)

    def test_frame_coordinator_tracks_stages_and_bounds_history(self):
        trace = TraceRecorder("detailed", capacity=32)
        coordinator = PipelineCoordinator(trace=trace, max_frames=1)
        first = FrameKey("run", "camera", 1)
        second = FrameKey("run", "camera", 2)
        coordinator.begin_frame(first, captured_at_ns=100, deadline_ns=200)
        coordinator.start_stage(first, "lane_inference", timestamp_ns=110)
        coordinator.finish_stage(first, "lane_inference", outcome="ok", timestamp_ns=120)
        coordinator.finish_frame(first, status="completed", timestamp_ns=130)
        coordinator.begin_frame(second, captured_at_ns=140)
        snapshot = coordinator.snapshot(now_ns=150)
        self.assertEqual(snapshot["tracked_frames"], 1)
        self.assertEqual(snapshot["dropped_records"], 1)
        self.assertEqual(snapshot["frames"][0]["key"]["sequence"], 2)
        events = trace.snapshot(limit=32)["events"]
        self.assertTrue(any(event["event"] == "stage_completed" for event in events))


if __name__ == "__main__":
    unittest.main()
