"""Hardware-free tests for the Raspberry Pi middleware microbenchmark."""
import unittest

from tools.benchmark_middleware import run_benchmark


class MiddlewareBenchmarkTests(unittest.TestCase):
    def test_microbenchmark_reports_all_dispatch_paths(self):
        report = run_benchmark(iterations=12, warmup=3, trace_mode="off")

        self.assertEqual(report["schema_version"], 1)
        self.assertEqual(report["benchmark"], "process_local_middleware_only")
        self.assertFalse(report["configuration"]["hardware_accessed"])
        self.assertEqual(report["configuration"]["iterations_per_phase"], 12)
        self.assertEqual(
            set(report["phases"]),
            {
                "subscription_publish_to_callback",
                "timer_due_to_callback",
                "service_call_round_trip",
                "action_generator_step",
            },
        )
        for phase in report["phases"].values():
            self.assertEqual(phase["samples"], 12)
            self.assertGreater(phase["throughput_per_second"], 0)
            self.assertGreaterEqual(
                phase["round_trip_latency_ns"]["p99"],
                phase["round_trip_latency_ns"]["min"],
            )

    def test_trace_modes_measure_callback_recording_and_report_ring_buffer_drops(self):
        off = run_benchmark(iterations=5, warmup=2, trace_mode="off")
        summary = run_benchmark(iterations=5, warmup=2, trace_mode="summary")
        detailed = run_benchmark(iterations=5, warmup=2, trace_mode="detailed")

        self.assertEqual(off["trace"]["mode"], "off")
        self.assertEqual(off["trace"]["total_events"], 0)
        self.assertEqual(off["trace"]["retained_events"], 0)
        self.assertEqual(off["trace"]["dropped_events"], 0)

        expected_per_phase = 7
        expected_total = expected_per_phase * 4
        expected_stages = {
            "benchmark_subscription",
            "benchmark_timer",
            "benchmark_service",
            "benchmark_action",
        }
        for report, mode in ((summary, "summary"), (detailed, "detailed")):
            with self.subTest(mode=mode):
                trace = report["trace"]
                self.assertEqual(trace["mode"], mode)
                self.assertEqual(trace["total_events"], expected_total)
                self.assertEqual(trace["retained_events"], expected_total)
                self.assertEqual(trace["dropped_events"], 0)
                self.assertEqual(set(trace["events_by_stage"]), expected_stages)
                self.assertEqual(
                    set(trace["events_by_stage"].values()),
                    {expected_per_phase},
                )

    def test_trace_report_distinguishes_retained_from_dropped_events(self):
        report = run_benchmark(
            iterations=513,
            warmup=0,
            trace_mode="detailed",
        )
        trace = report["trace"]
        self.assertEqual(trace["total_events"], 4 * 513)
        self.assertEqual(trace["retained_events"], trace["capacity"])
        self.assertEqual(
            trace["retained_events"] + trace["dropped_events"],
            trace["total_events"],
        )
        self.assertEqual(trace["dropped_events"], trace["total_events"] - trace["capacity"])

    def test_microbenchmark_rejects_unbounded_or_invalid_options(self):
        for kwargs in (
            {"iterations": 0},
            {"warmup": -1},
            {"iterations": 500_001},
            {"trace_mode": "unexpected"},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    run_benchmark(**kwargs)


if __name__ == "__main__":
    unittest.main()
