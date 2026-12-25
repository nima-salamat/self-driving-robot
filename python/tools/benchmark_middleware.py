"""Reproducible, hardware-free microbenchmark for the robot middleware.

Run from the repository root:
    python python/tools/benchmark_middleware.py --iterations 20000 --warmup 2000

This measures only process-local middleware dispatch overhead. It does not
exercise Picamera2, OpenCV lane detection, the Arduino serial link, or motors.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import platform
import statistics
import sys
import time
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from middleware import ManualClock, MiddlewareContext, QoSProfile


def _percentile(samples: list[int], percentile: float) -> int:
    if not samples:
        return 0
    values = sorted(samples)
    index = max(0, min(len(values) - 1, math.ceil(percentile / 100.0 * len(values)) - 1))
    return int(values[index])


def _summarize(samples: list[int], wall_elapsed_ns: int) -> dict[str, Any]:
    total_ns = max(1, int(wall_elapsed_ns))
    return {
        "samples": len(samples),
        "wall_elapsed_ms": round(total_ns / 1_000_000.0, 3),
        "throughput_per_second": round(len(samples) * 1_000_000_000.0 / total_ns, 2),
        "round_trip_latency_ns": {
            "min": int(min(samples)) if samples else 0,
            "median": int(statistics.median(samples)) if samples else 0,
            "p95": _percentile(samples, 95),
            "p99": _percentile(samples, 99),
            "max": int(max(samples)) if samples else 0,
        },
    }


def _cpu_model() -> str | None:
    try:
        with open("/proc/cpuinfo", "r", encoding="utf-8", errors="replace") as stream:
            for line in stream:
                key, separator, value = line.partition(":")
                if separator and key.strip().lower() in {
                    "model name", "hardware", "model"
                }:
                    value = value.strip()
                    if value:
                        return value[:160]
    except OSError:
        pass
    processor = platform.processor().strip()
    return processor[:160] if processor else None


def _thermal_zones() -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    root = Path("/sys/class/thermal")
    try:
        paths = sorted(root.glob("thermal_zone*/temp"))
    except OSError:
        return results
    for path in paths[:16]:
        try:
            raw = path.read_text(encoding="ascii").strip()
            milli_celsius = int(raw)
            celsius = milli_celsius / 1000.0 if abs(milli_celsius) >= 1000 else float(milli_celsius)
            results.append({
                "zone": path.parent.name,
                "temperature_c": round(celsius, 2),
            })
        except (OSError, ValueError, OverflowError):
            continue
    return results


def _peak_rss_bytes() -> int | None:
    try:
        import resource
        value = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        if value < 0:
            return None
        return value * 1024 if platform.system() == "Linux" else value
    except (ImportError, OSError, ValueError):
        return None


def _environment() -> dict[str, Any]:
    return {
        "platform": platform.platform(),
        "system": platform.system(),
        "machine": platform.machine(),
        "processor": _cpu_model(),
        "python": sys.version.split()[0],
        "python_implementation": platform.python_implementation(),
        "cpu_count": os.cpu_count(),
        "thermal_zones": _thermal_zones(),
    }


def run_benchmark(
    *,
    iterations: int = 10_000,
    warmup: int = 1_000,
    trace_mode: str = "off",
) -> dict[str, Any]:
    """Run subscription, timer, service and action dispatch microbenchmarks."""
    for name, value, minimum in (
        ("iterations", iterations, 1),
        ("warmup", warmup, 0),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
            raise ValueError(f"{name} must be an integer >= {minimum}")
    if iterations > 500_000 or warmup > 100_000:
        raise ValueError("benchmark bounds exceeded (iterations <= 500000, warmup <= 100000)")
    if trace_mode not in {"off", "summary", "detailed"}:
        raise ValueError("trace_mode must be off, summary or detailed")

    clock = ManualClock(0)
    context = MiddlewareContext(clock=clock, trace_mode=trace_mode)
    results: dict[str, Any] = {}

    def record_trace(stage: str) -> None:
        # Keep trace work inside the measured callback/handler path. With
        # trace_mode=off this is a cheap no-op; summary/detailed include the
        # actual metadata serialization, lock and bounded-ring update costs.
        context.trace.record(
            "stage_completed",
            stage=stage,
            timestamp_ns=clock.now_ns(),
            outcome="completed",
            details={"benchmark_phase": stage},
        )

    try:
        publisher_node = context.create_node("bench_publisher")
        subscriber_node = context.create_node("bench_subscriber")
        timer_node = context.create_node("bench_timer")
        service_node = context.create_node("bench_service")
        action_node = context.create_node("bench_action")

        qos = QoSProfile(depth=iterations + warmup + 1)
        publisher = publisher_node.create_publisher(
            "/benchmark/messages", int, qos=qos
        )
        received = 0

        def on_message(_message):
            nonlocal received
            received += 1
            record_trace("benchmark_subscription")

        subscriber_node.create_subscription(
            "/benchmark/messages", int, on_message, qos=qos
        )

        timer_ticks = 0

        def on_timer(_event):
            nonlocal timer_ticks
            timer_ticks += 1
            record_trace("benchmark_timer")

        timer = timer_node.create_timer(1, on_timer)

        def service_handler(value: int) -> int:
            record_trace("benchmark_service")
            return value + 1

        service_node.create_service(
            "/benchmark/service", int, int, service_handler
        )

        def action_handler(goal, _action_context):
            for index in range(goal):
                record_trace("benchmark_action")
                yield index
            return goal

        action_node.create_action(
            "/benchmark/action", int, int, int, action_handler
        )

        context.start()

        subscription_samples: list[int] = []

        def dispatch_message(value: int) -> int:
            started = time.perf_counter_ns()
            accepted = publisher.publish(value)
            if accepted != 1:
                raise RuntimeError(
                    f"benchmark publish accepted {accepted} subscriber(s), expected 1"
                )
            dispatched = context.executor.spin_once(max_callbacks=64)
            if dispatched < 1:
                raise RuntimeError("benchmark subscription message was not dispatched")
            return time.perf_counter_ns() - started

        for index in range(warmup):
            dispatch_message(index)
        received = 0
        wall_start = time.perf_counter_ns()
        for index in range(iterations):
            subscription_samples.append(dispatch_message(index))
        subscription_wall = time.perf_counter_ns() - wall_start
        if received != iterations:
            raise RuntimeError(
                f"subscription delivered {received}/{iterations} measured messages"
            )
        results["subscription_publish_to_callback"] = _summarize(
            subscription_samples, subscription_wall
        )

        timer_samples: list[int] = []
        for _ in range(warmup):
            clock.advance_ns(1)
            context.executor.spin_once(max_callbacks=64)
        timer_ticks = 0
        wall_start = time.perf_counter_ns()
        for _ in range(iterations):
            clock.advance_ns(1)
            started = time.perf_counter_ns()
            dispatched = context.executor.spin_once(max_callbacks=64)
            timer_samples.append(time.perf_counter_ns() - started)
            if dispatched < 1:
                raise RuntimeError("benchmark timer did not fire")
        timer_wall = time.perf_counter_ns() - wall_start
        if timer_ticks != iterations:
            raise RuntimeError(f"timer fired {timer_ticks}/{iterations} measured ticks")
        results["timer_due_to_callback"] = _summarize(timer_samples, timer_wall)
        timer._set_enabled(False)

        service_samples: list[int] = []
        for index in range(warmup):
            if context.services.call("/benchmark/service", index) != index + 1:
                raise RuntimeError("service warmup returned an invalid response")
        wall_start = time.perf_counter_ns()
        for index in range(iterations):
            started = time.perf_counter_ns()
            response = context.services.call("/benchmark/service", index)
            service_samples.append(time.perf_counter_ns() - started)
            if response != index + 1:
                raise RuntimeError("service returned an invalid response")
        service_wall = time.perf_counter_ns() - wall_start
        results["service_call_round_trip"] = _summarize(
            service_samples, service_wall
        )

        action_steps = warmup + iterations
        handle = context.actions.submit("/benchmark/action", action_steps)
        for _ in range(warmup):
            dispatched = context.executor.spin_once(max_callbacks=64)
            if dispatched < 1:
                raise RuntimeError("action warmup step was not dispatched")
            handle.take_feedback()
        action_samples: list[int] = []
        wall_start = time.perf_counter_ns()
        for _ in range(iterations):
            started = time.perf_counter_ns()
            dispatched = context.executor.spin_once(max_callbacks=64)
            action_samples.append(time.perf_counter_ns() - started)
            if dispatched < 1:
                raise RuntimeError("action step was not dispatched")
            handle.take_feedback()
        action_wall = time.perf_counter_ns() - wall_start
        # The final measured step yields its last feedback item; one extra
        # cooperative dispatch observes StopIteration and terminalizes the goal.
        context.executor.spin_once(max_callbacks=64)
        if handle.status.value != "succeeded":
            raise RuntimeError(f"action ended in unexpected state: {handle.status.value}")
        results["action_generator_step"] = _summarize(
            action_samples, action_wall
        )

        trace_snapshot = context.trace.snapshot(limit=context.trace.capacity)
        return {
            "schema_version": 1,
            "benchmark": "process_local_middleware_only",
            "environment": _environment(),
            "configuration": {
                "iterations_per_phase": iterations,
                "warmup_per_phase": warmup,
                "trace_mode": trace_mode,
                "hardware_accessed": False,
            },
            "phases": results,
            "middleware_metrics": context.metrics.snapshot(),
            "trace": {
                "mode": trace_snapshot["mode"],
                "capacity": trace_snapshot["capacity"],
                "retained_events": trace_snapshot["count"],
                "dropped_events": trace_snapshot["dropped"],
                "total_events": trace_snapshot["latest_sequence"],
                "events_by_stage": {
                    stage: sum(
                        1 for event in trace_snapshot["events"]
                        if event["stage"] == stage
                    )
                    for stage in (
                        "benchmark_subscription",
                        "benchmark_timer",
                        "benchmark_service",
                        "benchmark_action",
                    )
                },
            },
            "process_peak_rss_bytes": _peak_rss_bytes(),
        }
    finally:
        shutdown_errors = context.shutdown()
        if shutdown_errors:
            raise RuntimeError(
                "benchmark middleware shutdown failed: " + "; ".join(shutdown_errors)
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Benchmark process-local robot middleware without touching hardware."
    )
    parser.add_argument("--iterations", type=int, default=10_000)
    parser.add_argument("--warmup", type=int, default=1_000)
    parser.add_argument(
        "--trace-mode", choices=("off", "summary", "detailed"), default="off"
    )
    parser.add_argument(
        "--json", dest="json_path", type=Path,
        help="optional path to write the complete JSON report",
    )
    args = parser.parse_args(argv)
    report = run_benchmark(
        iterations=args.iterations,
        warmup=args.warmup,
        trace_mode=args.trace_mode,
    )
    rendered = json.dumps(report, indent=2, sort_keys=True)
    if args.json_path is not None:
        args.json_path.parent.mkdir(parents=True, exist_ok=True)
        args.json_path.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
