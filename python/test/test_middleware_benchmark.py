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
