import math
import os
from pathlib import Path
import tempfile
import unittest

from tools.benchmark_multiprocessing import (
    EXECUTION_MATRIX,
    _make_command,
    _process_tree_totals,
    _trial_status,
    _performance_message,
    parse_performance_line,
    summarize_values,
    variant_name,
)


class MultiprocessingBenchmarkParsingTests(unittest.TestCase):
    def test_parses_numeric_performance_metrics(self):
        parsed = parse_performance_line(
            "performance: fps=29.5 loop_mean=30.0ms loop_p95=35.2ms loop_p99=45.0ms"
        )
        self.assertEqual(parsed["fps"], 29.5)
        self.assertEqual(parsed["loop_mean"], 30.0)

    def test_parses_stage_and_string_source_values(self):
        parsed = parse_performance_line(
            "performance sources: camera_fps=58.0 sign_worker=process sign_alive=True sign_queue=0"
        )
        self.assertEqual(parsed["camera_fps"], 58.0)
        self.assertEqual(parsed["sign_worker"], "process")
        self.assertEqual(parsed["sign_alive"], "True")
        self.assertEqual(parsed["sign_queue"], 0.0)
        stages = parse_performance_line(
            "performance vision stages: lane_p50_ms=8.0 lane_p95_ms=12.5 lane_p99_ms=20.0"
        )
        self.assertEqual(stages["lane_p95_ms"], 12.5)

    def test_parses_project_central_logging_format(self):
        raw = (
            "2026-12-24 19:06:05 | INFO | MainProcess[2048] | utils.fps | "
            "performance: fps=29.5 loop_p95=35.2ms"
        )
        parsed = parse_performance_line(raw)

        self.assertEqual(parsed["fps"], 29.5)
        self.assertEqual(parsed["loop_p95"], 35.2)
        self.assertEqual(
            _performance_message(raw),
            "performance: fps=29.5 loop_p95=35.2ms",
        )

    def test_extracts_centrally_logged_worker_status(self):
        raw = (
            "2026-12-24 19:06:06 | INFO | MainProcess[2048] | utils.fps | "
            "performance sources: camera_fps=29.5 sign_worker=process sign_alive=True sign_queue=0"
        )
        message = _performance_message(raw)

        self.assertIsNotNone(message)
        self.assertTrue(message.startswith("performance sources:"))
        parsed = parse_performance_line(message)
        self.assertEqual(parsed["sign_worker"], "process")
        self.assertEqual(parsed["sign_alive"], "True")

    def test_ignores_non_performance_lines(self):
        self.assertEqual(parse_performance_line("INFO camera initialized"), {})

    def test_nearest_rank_summary_handles_tail_latency(self):
        result = summarize_values(list(range(1, 101)))
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result["median"], 50.5)
        self.assertEqual(result["p50"], 50)
        self.assertEqual(result["p95"], 95)
        self.assertEqual(result["p99"], 99)
        self.assertEqual(result["max"], 100)

    def test_trial_requires_samples_and_both_selected_workers_to_be_live(self):
        healthy = (
            "camera_backend=in-process camera_alive=True camera_fps=30.0 "
            "sign_worker=process sign_alive=True sign_queue=0"
        )
        self.assertEqual(
            _trial_status(0, 1, "in-process", "process", healthy), "completed"
        )
        self.assertEqual(
            _trial_status(0, 0, "in-process", "process", healthy),
            "no_performance_samples",
        )
        self.assertEqual(
            _trial_status(0, 1, "process", "process", healthy),
            "camera_backend_mismatch",
        )
        camera_dead = healthy.replace("camera_alive=True", "camera_alive=False")
        self.assertEqual(
            _trial_status(0, 1, "in-process", "process", camera_dead),
            "camera_worker_unavailable",
        )
        sign_mismatch = healthy.replace("sign_worker=process", "sign_worker=thread")
        self.assertEqual(
            _trial_status(0, 1, "in-process", "process", sign_mismatch),
            "sign_backend_mismatch",
        )
        sign_dead = healthy.replace("sign_alive=True", "sign_alive=False")
        self.assertEqual(
            _trial_status(0, 1, "in-process", "process", sign_dead),
            "sign_worker_unavailable",
        )
        self.assertEqual(
            _trial_status(0, 1, "in-process", "process", None),
            "worker_status_missing",
        )
        self.assertEqual(
            _trial_status(1, 10, "in-process", "process", healthy), "exited"
        )
        self.assertEqual(
            _trial_status(-2, 0, "in-process", "process", None), "exited"
        )

    def test_execution_matrix_covers_all_independent_backend_pairs(self):
        self.assertEqual(
            EXECUTION_MATRIX,
            (
                ("in-process", "thread"),
                ("process", "thread"),
                ("in-process", "process"),
                ("process", "process"),
            ),
        )
        self.assertEqual(
            variant_name("process", "thread"),
            "camera-process__sign-thread",
        )

    def test_commands_select_backends_independently_and_disable_arduino(self):
        camera_only = _make_command(
            "race", 30.0, "process", "thread"
        )
        self.assertIn("--without-arduino", camera_only)
        self.assertEqual(
            camera_only[camera_only.index("--camera-execution") + 1],
            "process",
        )
        self.assertEqual(
            camera_only[camera_only.index("--sign-execution") + 1],
            "thread",
        )
        self.assertNotIn("--multiprocess", camera_only)
        self.assertNotIn("--sign-intra-op-threads", camera_only)

        sign_only = _make_command(
            "race", 30.0, "in-process", "process", 3
        )
        self.assertEqual(
            sign_only[sign_only.index("--camera-execution") + 1],
            "in-process",
        )
        self.assertEqual(
            sign_only[sign_only.index("--sign-execution") + 1],
            "process",
        )
        self.assertEqual(
            sign_only[sign_only.index("--sign-intra-op-threads") + 1],
            "3",
        )
        with self.assertRaises(ValueError):
            _make_command("race", 30.0, "in-process", "thread", 2)

    def test_process_tree_sampling_includes_pss_and_thread_count(self):
        with tempfile.TemporaryDirectory() as temporary:
            proc_root = Path(temporary)

            def add_process(pid, parent_pid, user_ticks, system_ticks, rss_pages, pss_kb, threads):
                process_dir = proc_root / str(pid)
                task_dir = process_dir / "task"
                task_dir.mkdir(parents=True)
                for thread_id in range(pid, pid + threads):
                    (task_dir / str(thread_id)).mkdir()
                fields = ["S", str(parent_pid)] + ["0"] * 20
                fields[11] = str(user_ticks)
                fields[12] = str(system_ticks)
                fields[21] = str(rss_pages)
                (process_dir / "stat").write_text(
                    f"{pid} (robot (worker)) " + " ".join(fields),
                    encoding="utf-8",
                )
                (process_dir / "smaps_rollup").write_text(
                    f"Rss: {rss_pages * 4} kB\nPss: {pss_kb} kB\n",
                    encoding="utf-8",
                )

            add_process(101, 1, 10, 5, 8, 600, 2)
            add_process(102, 101, 7, 3, 4, 250, 3)

            snapshot = _process_tree_totals(101, proc_root)

            self.assertEqual(snapshot["process_count"], 2)
            self.assertEqual(snapshot["thread_count"], 5)
            self.assertEqual(snapshot["cpu_ticks"], 25)
            self.assertEqual(snapshot["pss_bytes"], 850 * 1024)
            self.assertEqual(
                snapshot["rss_bytes"],
                12 * os.sysconf("SC_PAGE_SIZE"),
            )

    def test_empty_and_nonfinite_samples_are_safe(self):
        self.assertIsNone(summarize_values([]))
        self.assertEqual(summarize_values([1.0, float("nan"), 3.0])["count"], 2)


if __name__ == "__main__":
    unittest.main()
