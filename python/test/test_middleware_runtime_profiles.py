"""Runtime profile, bounded trace, and freshness contract tests."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from middleware.diagnostics.metrics import Metrics
from middleware import (
    FrameKey,
    FreshnessGuard,
    MiddlewareRuntimeOptions,
    PipelineCoordinator,
    TraceRecorder,
)
from utils.parser import parse_args
from modes.city import config_city
from modes.race import config_race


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

    def test_physical_city_and_race_default_to_low_latency_executor(self):
        for config in (config_city, config_race):
            with self.subTest(mode=config.MODE):
                self.assertEqual(config.MIDDLEWARE_PROFILE, "low-latency")
                options = MiddlewareRuntimeOptions.from_config(config)
                self.assertEqual(options.executor, "event-wakeup")
                self.assertEqual(options.trace_mode, "off")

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

    def test_jsonl_export_sanitizes_untrusted_metadata_for_strict_json(self):
        class UnsafeFrameKey:
            def as_dict(self):
                return {
                    "run_id": "r" * 200,
                    "source_epoch": object(),
                    "sequence": object(),
                }

        trace = TraceRecorder("detailed", capacity=4)
        trace.record("frame_completed", frame_key=UnsafeFrameKey(), details={
            "safe": 7,
            "nan": float("nan"),
            "positive_inf": float("inf"),
            "negative_inf": float("-inf"),
            "huge_integer": 10 ** 1000,
        })
        with TemporaryDirectory() as directory:
            path = Path(directory) / "strict-trace.jsonl"
            trace.export_jsonl(str(path))

            def reject_nonstandard_constant(value):
                raise ValueError(f"non-standard JSON constant: {value}")

            rows = [
                json.loads(line, parse_constant=reject_nonstandard_constant)
                for line in path.read_text(encoding="utf-8").splitlines()
            ]

        frame = rows[0]["frame"]
        self.assertEqual(frame["run_id"], "r" * 64)
        self.assertIsNone(frame["source_epoch"])
        self.assertIsNone(frame["sequence"])
        self.assertEqual(rows[0]["details"], {"safe": 7})

    def test_snapshot_nested_mutation_does_not_change_retained_trace(self):
        trace = TraceRecorder("detailed", capacity=4)
        trace.record(
            "frame_completed",
            frame_key=FrameKey("original-run", "camera-epoch", 4),
            details={"stage": "lane"},
        )

        snapshot = trace.snapshot()
        snapshot["events"][0]["frame"]["run_id"] = "mutated-run"
        snapshot["events"][0]["details"]["stage"] = "mutated"

        retained = trace.snapshot()["events"][0]
        self.assertEqual(retained["frame"]["run_id"], "original-run")
        self.assertEqual(retained["details"]["stage"], "lane")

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


class MetricsValidationTests(unittest.TestCase):
    def test_non_finite_and_unrepresentably_large_values_are_isolated(self):
        metrics = Metrics()

        self.assertFalse(metrics.try_set_gauge("oversized_gauge", 10 ** 1000))
        self.assertFalse(metrics.try_observe_ns("oversized_latency", 10 ** 1000))
        with self.assertRaises(ValueError):
            metrics.set_gauge("invalid_gauge", 10 ** 1000)
        with self.assertRaises(ValueError):
            metrics.observe_ns("invalid_latency", 10 ** 1000)

        self.assertEqual(metrics.snapshot()["dropped_measurements"], 2)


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

    def test_frame_terminal_status_is_immutable(self):
        trace = TraceRecorder("detailed", capacity=8)
        coordinator = PipelineCoordinator(trace=trace, max_frames=4)
        key = FrameKey("run", "camera", 9)
        coordinator.begin_frame(key, captured_at_ns=100, deadline_ns=200)

        self.assertTrue(coordinator.finish_frame(
            key, status="failed", reason="detector exception", timestamp_ns=120
        ))
        self.assertFalse(coordinator.finish_frame(
            key, status="superseded", reason="tracking window exceeded", timestamp_ns=130
        ))

        frame = coordinator.snapshot(now_ns=140)["frames"][0]
        self.assertEqual(frame["status"], "failed")
        self.assertEqual(frame["reason"], "detector exception")
        events = trace.snapshot(limit=8)["events"]
        terminal_events = [
            event["event"] for event in events
            if event["event"].startswith("frame_") and event["event"] != "frame_started"
        ]
        self.assertEqual(terminal_events, ["frame_failed"])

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
