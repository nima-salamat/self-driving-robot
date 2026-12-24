"""Measure the independent camera/sign execution matrix on a Linux robot.

Every trial adds --without-arduino. This is a camera/perception benchmark only:
it does not open the Arduino connection or issue motor/steering commands.
Stop other robot/camera processes before running so each trial can own the
camera. The default matrix compares all four backend combinations.
"""

from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import queue
import re
import shutil
import signal
import statistics
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone


_PAIR_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=([^\s]+)")
_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
_PERFORMANCE_PREFIXES = (
    "performance:",
    "performance sources:",
    "performance vision stages:",
    "performance sign stages:",
    "performance runtime stages:",
)
EXECUTION_MATRIX = (
    ("in-process", "thread"),
    ("process", "thread"),
    ("in-process", "process"),
    ("process", "process"),
)


def variant_name(camera_backend: str, sign_backend: str) -> str:
    """Return a stable key for one independent execution-backend pair."""
    return f"camera-{camera_backend}__sign-{sign_backend}"


def _performance_message(line: str) -> str | None:
    """Extract a performance message from raw output or the project's log format.

    Central logging emits:
    timestamp | LEVEL | ProcessName[pid] | logger | message
    while unit fixtures and third-party wrappers may supply the message alone.
    """
    candidate = str(line).strip()
    if candidate.startswith(_PERFORMANCE_PREFIXES):
        return candidate
    fields = candidate.split(" | ", 4)
    if (
        len(fields) == 5
        and fields[1] in _LOG_LEVELS
        and fields[4].startswith(_PERFORMANCE_PREFIXES)
    ):
        return fields[4].strip()
    return None


def parse_performance_line(line: str) -> dict[str, float | str]:
    """Parse key=value fields from raw or centrally formatted performance logs."""
    message = _performance_message(line)
    if message is None:
        return {}
    parsed: dict[str, float | str] = {}
    for key, raw in _PAIR_RE.findall(message):
        numeric = (
            raw[:-2] if raw.endswith("ms")
            else raw[:-1] if raw.endswith("%")
            else raw
        )
        try:
            value = float(numeric)
        except ValueError:
            parsed[key] = raw
            continue
        if math.isfinite(value):
            parsed[key] = value
    return parsed


def summarize_values(values: list[float]) -> dict[str, float | int] | None:
    """Summarize finite samples with nearest-rank p50/p95/p99 percentiles."""
    clean = []
    for value in values:
        try:
            numeric = float(value)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(numeric):
            clean.append(numeric)
    if not clean:
        return None
    ordered = sorted(clean)

    def nearest_rank(percent: float) -> float:
        index = min(
            len(ordered) - 1,
            max(0, math.ceil(len(ordered) * percent) - 1),
        )
        return ordered[index]

    return {
        "count": len(ordered),
        "mean": sum(ordered) / len(ordered),
        "median": float(statistics.median(ordered)),
        "p50": nearest_rank(0.50),
        "p95": nearest_rank(0.95),
        "p99": nearest_rank(0.99),
        "max": ordered[-1],
    }


def _trial_status(
    exit_code: int | None,
    performance_samples: int,
    camera_backend: str,
    sign_backend: str,
    latest_worker_status: str | None,
) -> str:
    """Require measurements and both requested execution backends to be live."""
    if exit_code != 0:
        return "exited"
    if performance_samples < 1:
        return "no_performance_samples"
    if not latest_worker_status:
        return "worker_status_missing"

    source = parse_performance_line(
        "performance sources: " + latest_worker_status
    )
    if source.get("camera_backend") != camera_backend:
        return "camera_backend_mismatch"
    if str(source.get("camera_alive", "")).strip().lower() not in {"true", "1"}:
        return "camera_worker_unavailable"
    if source.get("sign_worker") != sign_backend:
        return "sign_backend_mismatch"
    if str(source.get("sign_alive", "")).strip().lower() not in {"true", "1"}:
        return "sign_worker_unavailable"
    return "completed"


def _read_proc_stats(proc_root: Path) -> dict[int, dict[str, int]]:
    """Read Linux /proc process stats without third-party process libraries."""
    stats: dict[int, dict[str, int]] = {}
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return stats

    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "stat").read_text(encoding="utf-8")
            closing = raw.rfind(")")
            if closing < 0:
                continue
            # Fields after ')' begin with field 3 (state).
            fields = raw[closing + 2 :].split()
            if len(fields) < 22:
                continue
            pid = int(entry.name)
            stats[pid] = {
                "ppid": int(fields[1]),
                "cpu_ticks": int(fields[11]) + int(fields[12]),
                "rss_bytes": max(0, int(fields[21])) * os.sysconf("SC_PAGE_SIZE"),
            }
        except (OSError, ValueError, IndexError):
            continue
    return stats


def _process_tree_totals(
    root_pid: int, proc_root: Path = Path("/proc")
) -> dict[str, int | None] | None:
    """Aggregate CPU, RSS/PSS, process count and thread count for a process tree."""
    stats = _read_proc_stats(proc_root)
    if root_pid not in stats:
        return None

    descendants = {root_pid}
    changed = True
    while changed:
        changed = False
        for pid, item in stats.items():
            if item["ppid"] in descendants and pid not in descendants:
                descendants.add(pid)
                changed = True

    pss_total = 0
    pss_processes_found = 0
    thread_count = 0
    for pid in descendants:
        task_dir = proc_root / str(pid) / "task"
        try:
            thread_count += sum(1 for item in task_dir.iterdir() if item.name.isdigit())
        except OSError:
            pass
        try:
            for line in (proc_root / str(pid) / "smaps_rollup").read_text(
                encoding="utf-8", errors="replace"
            ).splitlines():
                if line.startswith("Pss:"):
                    pss_total += int(line.split()[1]) * 1024
                    pss_processes_found += 1
                    break
        except (OSError, ValueError, IndexError):
            continue

    return {
        "cpu_ticks": sum(stats[pid]["cpu_ticks"] for pid in descendants),
        "rss_bytes": sum(stats[pid]["rss_bytes"] for pid in descendants),
        "pss_bytes": (
            pss_total if pss_processes_found == len(descendants) else None
        ),
        "process_count": len(descendants),
        "thread_count": thread_count,
    }


def _proc_tree_sample(root_pid: int) -> dict[str, int | None] | None:
    try:
        return _process_tree_totals(root_pid)
    except (OSError, ValueError):
        return None


def _metric_summary(
    samples: list[dict[str, float | str]]
) -> dict[str, dict[str, float | int]]:
    numeric: dict[str, list[float]] = {}
    for sample in samples:
        for key, value in sample.items():
            if isinstance(value, (int, float)) and math.isfinite(float(value)):
                numeric.setdefault(key, []).append(float(value))
    return {
        key: summary
        for key, values in numeric.items()
        if (summary := summarize_values(values)) is not None
    }


def _read_cpu_temperature_c() -> float | None:
    """Read Raspberry Pi/Linux thermal-zone-0 temperature when exposed."""
    try:
        raw = Path("/sys/class/thermal/thermal_zone0/temp").read_text(
            encoding="ascii"
        ).strip()
        value = float(raw)
        temperature = value / 1000.0 if abs(value) > 1000 else value
        return temperature if math.isfinite(temperature) else None
    except (OSError, ValueError, OverflowError):
        return None


def _read_throttle_status() -> str | None:
    """Return the raw Raspberry Pi vcgencmd throttle flags when available."""
    executable = shutil.which("vcgencmd")
    if executable is None:
        return None
    try:
        result = subprocess.run(
            [executable, "get_throttled"],
            capture_output=True,
            text=True,
            timeout=1.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    value = result.stdout.strip()
    return value if result.returncode == 0 and value else None


def _reader(pipe, output_queue: queue.Queue) -> None:
    try:
        for line in pipe:
            output_queue.put((time.monotonic(), line.rstrip("\r\n")))
    finally:
        output_queue.put((time.monotonic(), None))


def _make_command(
    mode: str,
    target_fps: float,
    camera_backend: str = "in-process",
    sign_backend: str = "thread",
    sign_threads: int | None = None,
) -> list[str]:
    """Build a backend-explicit, actuator-disabled runtime command."""
    if camera_backend not in {"in-process", "process"}:
        raise ValueError("camera_backend must be in-process or process")
    if sign_backend not in {"thread", "process"}:
        raise ValueError("sign_backend must be thread or process")
    if sign_threads is not None and sign_backend != "process":
        raise ValueError("sign_threads requires the process sign backend")

    root = Path(__file__).resolve().parents[2]
    command = [
        sys.executable,
        str(root / "python" / "main.py"),
        "--mode", mode,
        "--without-arduino",
        "--performance",
        "--target-fps", str(target_fps),
        "--log-level", "INFO",
        "--camera-execution", camera_backend,
        "--sign-execution", sign_backend,
    ]
    if sign_backend == "process" and sign_threads is not None:
        command.extend(["--sign-intra-op-threads", str(sign_threads)])
    return command


def run_trial(
    *,
    mode: str,
    target_fps: float,
    camera_backend: str,
    sign_backend: str,
    sign_threads: int,
    warmup_seconds: float,
    duration_seconds: float,
) -> dict:
    key = variant_name(camera_backend, sign_backend)
    command = _make_command(
        mode, target_fps, camera_backend, sign_backend,
        sign_threads if sign_backend == "process" else None,
    )
    root = Path(__file__).resolve().parents[2]
    environment = os.environ.copy()
    environment["PYTHONUNBUFFERED"] = "1"

    started = time.monotonic()
    measured_from = started + warmup_seconds
    ends_at = measured_from + duration_seconds
    output_queue: queue.Queue = queue.Queue()
    lines: list[str] = []
    perf_samples: list[dict[str, float | str]] = []
    cpu_samples: list[float] = []
    rss_samples_mb: list[float] = []
    pss_samples_mb: list[float] = []
    process_samples: list[float] = []
    thread_samples: list[float] = []
    temperature_samples: list[float] = []
    previous_tree = None
    previous_sample_at = None
    reader_finished = False
    return_code = None
    first_performance_at = None
    graceful_shutdown_seconds = None
    throttle_before = _read_throttle_status()

    def consume_line(line_at: float, line: str | None) -> None:
        nonlocal reader_finished, first_performance_at
        if line is None:
            reader_finished = True
            return
        lines.append(line)
        if len(lines) > 500:
            del lines[: len(lines) - 500]
        message = _performance_message(line)
        if message is not None:
            if first_performance_at is None:
                first_performance_at = line_at
            if line_at >= measured_from:
                parsed = parse_performance_line(message)
                if parsed:
                    perf_samples.append(parsed)

    print(
        f"[benchmark] {key} warmup={warmup_seconds:.0f}s "
        f"measured={duration_seconds:.0f}s",
        flush=True,
    )
    print("[benchmark] " + " ".join(command), flush=True)

    try:
        process = subprocess.Popen(
            command,
            cwd=root,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            bufsize=1,
        )
    except OSError as exc:
        return {
            "variant": key,
            "camera_backend": camera_backend,
            "sign_backend": sign_backend,
            "status": "launch_error",
            "error": f"{type(exc).__name__}: {exc}",
            "command": command,
        }

    assert process.stdout is not None
    reader = threading.Thread(
        target=_reader, args=(process.stdout, output_queue), daemon=True
    )
    reader.start()

    next_proc_sample = started
    next_temperature_sample = started
    try:
        while time.monotonic() < ends_at and process.poll() is None:
            now = time.monotonic()
            while True:
                try:
                    line_at, line = output_queue.get_nowait()
                except queue.Empty:
                    break
                consume_line(line_at, line)

            if now >= next_proc_sample:
                current = _proc_tree_sample(process.pid)
                if current is not None:
                    if previous_tree is not None and previous_sample_at is not None:
                        interval = now - previous_sample_at
                        delta_ticks = max(
                            0, current["cpu_ticks"] - previous_tree["cpu_ticks"]
                        )
                        if interval > 0 and now >= measured_from:
                            try:
                                ticks_per_second = os.sysconf("SC_CLK_TCK")
                            except (ValueError, OSError):
                                ticks_per_second = 100
                            cpu_samples.append(
                                (delta_ticks / ticks_per_second) / interval * 100.0
                            )
                    if now >= measured_from:
                        rss_samples_mb.append(current["rss_bytes"] / (1024.0 * 1024.0))
                        process_samples.append(float(current["process_count"]))
                        thread_samples.append(float(current["thread_count"]))
                        if current["pss_bytes"] is not None:
                            pss_samples_mb.append(
                                current["pss_bytes"] / (1024.0 * 1024.0)
                            )
                    previous_tree = current
                    previous_sample_at = now
                next_proc_sample = now + 1.0

            if now >= next_temperature_sample:
                temperature = _read_cpu_temperature_c()
                if now >= measured_from and temperature is not None:
                    temperature_samples.append(temperature)
                next_temperature_sample = now + 1.0

            time.sleep(0.025)

        # SIGINT asks the application's existing shutdown path to close capture
        # and child workers. No motor or Arduino command is sent by this runner.
        if process.poll() is None:
            shutdown_started = time.monotonic()
            process.send_signal(signal.SIGINT)
            try:
                return_code = process.wait(timeout=10)
                graceful_shutdown_seconds = time.monotonic() - shutdown_started
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    return_code = process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    return_code = process.wait(timeout=2)
        else:
            return_code = process.returncode
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        reader.join(timeout=2.0)
        while True:
            try:
                line_at, line = output_queue.get_nowait()
            except queue.Empty:
                break
            consume_line(line_at, line)
        if process.stdout:
            process.stdout.close()

    statuses = []
    for line in lines:
        message = _performance_message(line)
        if message is not None and message.startswith("performance sources:"):
            statuses.append(message.split("performance sources:", 1)[1].strip())
    measured_end = time.monotonic()
    return {
        "variant": key,
        "camera_backend": camera_backend,
        "sign_backend": sign_backend,
        "target_fps": target_fps,
        "sign_intra_op_threads": sign_threads if sign_backend == "process" else None,
        "warmup_seconds": warmup_seconds,
        "duration_seconds": duration_seconds,
        "status": _trial_status(
            return_code,
            len(perf_samples),
            camera_backend,
            sign_backend,
            statuses[-1] if statuses else None,
        ),
        "exit_code": return_code,
        "elapsed_seconds": measured_end - started,
        "startup_to_first_performance_seconds": (
            max(0.0, first_performance_at - started)
            if first_performance_at is not None else None
        ),
        "graceful_shutdown_seconds": graceful_shutdown_seconds,
        "performance_samples": len(perf_samples),
        "metrics": _metric_summary(perf_samples),
        "process_tree_cpu_pct": summarize_values(cpu_samples),
        "process_tree_rss_mb": summarize_values(rss_samples_mb),
        "process_tree_pss_mb": summarize_values(pss_samples_mb),
        "process_tree_count": summarize_values(process_samples),
        "process_tree_thread_count": summarize_values(thread_samples),
        "cpu_temperature_c": summarize_values(temperature_samples),
        "throttle_status_before": throttle_before,
        "throttle_status_after": _read_throttle_status(),
        "latest_worker_status": statuses[-1] if statuses else None,
        "performance_lines": [
            line for line in lines if _performance_message(line) is not None
        ],
        "last_log_lines": lines[-60:],
        "command": command,
        "reader_finished": reader_finished,
    }


def _summarize_trials(trials: list[dict], key: str) -> dict:
    selected = [
        trial for trial in trials
        if trial["variant"] == key and trial["status"] == "completed"
    ]
    summaries: dict[str, object] = {"successful_trials": len(selected)}
    metric_keys = sorted({
        name for trial in selected for name in trial.get("metrics", {})
    })
    for name in metric_keys:
        medians = [
            float(trial["metrics"][name]["median"])
            for trial in selected if name in trial.get("metrics", {})
        ]
        summaries[name] = summarize_values(medians)

    summary_fields = (
        "process_tree_cpu_pct",
        "process_tree_rss_mb",
        "process_tree_pss_mb",
        "process_tree_count",
        "process_tree_thread_count",
        "cpu_temperature_c",
        "startup_to_first_performance_seconds",
        "graceful_shutdown_seconds",
        "elapsed_seconds",
        "performance_samples",
    )
    for name in summary_fields:
        values = []
        for trial in selected:
            value = trial.get(name)
            if isinstance(value, dict) and value.get("median") is not None:
                values.append(float(value["median"]))
            elif isinstance(value, (int, float)):
                values.append(float(value))
        summaries[name] = summarize_values(values)
    return summaries


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Benchmark all four independent camera/sign backend combinations "
            "on a Linux robot. Every trial uses --without-arduino."
        )
    )
    parser.add_argument("--mode", choices=("city", "race"), default="city")
    parser.add_argument("--target-fps", type=float, default=30.0)
    parser.add_argument("--warmup-seconds", type=float, default=10.0)
    parser.add_argument("--duration-seconds", type=float, default=30.0)
    parser.add_argument("--cooldown-seconds", type=float, default=5.0)
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument("--sign-intra-op-threads", type=int, default=2)
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="JSON output path (default: output/runtime-execution-benchmark-<timestamp>.json)",
    )
    args = parser.parse_args(argv)

    if not sys.platform.startswith("linux") or not Path("/proc/self/stat").exists():
        parser.error("This benchmark runner requires Linux /proc (for Raspberry Pi OS).")
    if not math.isfinite(args.target_fps) or args.target_fps <= 0:
        parser.error("--target-fps must be positive and finite.")
    if args.warmup_seconds < 0 or not math.isfinite(args.warmup_seconds):
        parser.error("--warmup-seconds must be finite and non-negative.")
    if args.duration_seconds < 5 or not math.isfinite(args.duration_seconds):
        parser.error("--duration-seconds must be at least 5.")
    if args.cooldown_seconds < 0 or not math.isfinite(args.cooldown_seconds):
        parser.error("--cooldown-seconds must be finite and non-negative.")
    if args.rounds < 1:
        parser.error("--rounds must be at least 1.")
    if not 1 <= args.sign_intra_op_threads <= 64:
        parser.error("--sign-intra-op-threads must be between 1 and 64.")

    trials = []
    temperature_start = _read_cpu_temperature_c()
    throttle_start = _read_throttle_status()
    for round_index in range(args.rounds):
        rotation = (round_index // 2) % len(EXECUTION_MATRIX)
        variants = list(EXECUTION_MATRIX[rotation:] + EXECUTION_MATRIX[:rotation])
        if round_index % 2:
            variants.reverse()
        for variant_index, (camera_backend, sign_backend) in enumerate(variants):
            trial = run_trial(
                mode=args.mode,
                target_fps=args.target_fps,
                camera_backend=camera_backend,
                sign_backend=sign_backend,
                sign_threads=args.sign_intra_op_threads,
                warmup_seconds=args.warmup_seconds,
                duration_seconds=args.duration_seconds,
            )
            trials.append(trial)
            metrics = trial.get("metrics", {})
            fps = metrics.get("fps", {}).get("median")
            loop_p95 = metrics.get("loop_p95_ms", {}).get("median")
            cpu = (trial.get("process_tree_cpu_pct") or {}).get("median")
            pss = (trial.get("process_tree_pss_mb") or {}).get("median")
            temperature = (trial.get("cpu_temperature_c") or {}).get("max")
            print(
                f"[result] {trial['variant']} status={trial['status']} "
                f"fps_median={fps if fps is not None else 'n/a'} "
                f"loop_p95_ms_median={loop_p95 if loop_p95 is not None else 'n/a'} "
                f"cpu_pct_median={cpu if cpu is not None else 'n/a'} "
                f"pss_mb_median={pss if pss is not None else 'n/a'} "
                f"temperature_c_max={temperature if temperature is not None else 'n/a'}",
                flush=True,
            )
            is_last = (
                round_index == args.rounds - 1
                and variant_index == len(variants) - 1
            )
            if args.cooldown_seconds and not is_last:
                time.sleep(args.cooldown_seconds)

    root = Path(__file__).resolve().parents[2]
    output_path = args.output or (
        root / "output" /
        (
            "runtime-execution-benchmark-"
            + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            + ".json"
        )
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    names = [variant_name(*variant) for variant in EXECUTION_MATRIX]
    report = {
        "schema_version": 2,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "host": {
            "platform": sys.platform,
            "python": sys.version,
            "machine": os.uname().machine if hasattr(os, "uname") else None,
            "cpu_count": os.cpu_count(),
            "cpu_temperature_c_start": temperature_start,
            "cpu_temperature_c_end": _read_cpu_temperature_c(),
            "throttle_status_before": throttle_start,
            "throttle_status_after": _read_throttle_status(),
        },
        "configuration": {
            "mode": args.mode,
            "target_fps": args.target_fps,
            "warmup_seconds": args.warmup_seconds,
            "duration_seconds": args.duration_seconds,
            "cooldown_seconds": args.cooldown_seconds,
            "rounds": args.rounds,
            "without_arduino": True,
            "sign_intra_op_threads_for_process_trials": args.sign_intra_op_threads,
            "matrix": [
                {"variant": variant_name(*pair),
                 "camera_backend": pair[0], "sign_backend": pair[1]}
                for pair in EXECUTION_MATRIX
            ],
        },
        "summaries": {
            name: _summarize_trials(trials, name)
            for name in names
        },
        "trials": trials,
    }
    output_path.write_text(
        json.dumps(report, indent=2, sort_keys=True), encoding="utf-8"
    )
    print(f"[benchmark] JSON report: {output_path}", flush=True)

    successful = all(
        report["summaries"][name]["successful_trials"] == args.rounds
        for name in names
    )
    return 0 if successful else 2


if __name__ == "__main__":
    raise SystemExit(main())
