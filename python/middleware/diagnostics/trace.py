"""Bounded metadata-only runtime tracing.

No image, tensor, NumPy array, or arbitrary object payload is accepted into the
trace. The recorder is deliberately independent of the control decision path.
"""
from collections import deque
from collections.abc import Mapping
from itertools import islice
import json
import math
from pathlib import Path
import threading
import time


class TraceRecorder:
    SUMMARY_EVENTS = {
        "frame_started",
        "frame_completed",
        "frame_rejected",
        "frame_timeout",
        "frame_superseded",
        "runtime_fault",
        "stage_completed",
        "lane_result_delivered",
        "control_input_accepted",
        "auxiliary_detector_result",
        "detector_decision_consumed",
        "obstacle_planner_decision",
        "actuator_command",
    }

    def __init__(self, mode="off", *, capacity=2048, clock=None):
        if mode not in ("off", "summary", "detailed"):
            raise ValueError("trace mode must be off, summary, or detailed")
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity < 1:
            raise ValueError("trace capacity must be a positive integer")
        self.mode = mode
        self.capacity = capacity
        self.clock = clock
        self._events = deque(maxlen=capacity)
        self._lock = threading.RLock()
        self._sequence = 0
        self._dropped = 0

    @staticmethod
    def _scalar_details(details):
        if details is None:
            return {}
        if not isinstance(details, dict):
            raise TypeError("trace details must be a dictionary of scalar values")
        result = {}
        for key, value in islice(details.items(), 24):
            if not isinstance(key, str):
                continue
            if isinstance(value, str):
                value = value[:160]
            elif isinstance(value, float):
                if not math.isfinite(value):
                    continue
            elif isinstance(value, int) and not isinstance(value, bool):
                if value.bit_length() > 63:
                    continue
            if value is None or isinstance(value, (str, int, float, bool)):
                result[key[:64]] = value
        return result

    @staticmethod
    def _frame_key_value(frame_key):
        if frame_key is None:
            return None
        data = frame_key
        as_dict = getattr(frame_key, "as_dict", None)
        if callable(as_dict):
            try:
                data = as_dict()
            except Exception:
                return None
        if isinstance(data, Mapping):
            run_id = data.get("run_id")
            source_epoch = data.get("source_epoch")
            sequence = data.get("sequence")
            return {
                "run_id": run_id[:64] if isinstance(run_id, str) else None,
                "source_epoch": source_epoch[:64] if isinstance(source_epoch, str) else None,
                "sequence": sequence if isinstance(sequence, int) and not isinstance(sequence, bool) and sequence >= 0 else None,
            }
        try:
            return {"value": str(frame_key)[:160]}
        except Exception:
            return None

    def record(
        self,
        event,
        *,
        frame_key=None,
        stage=None,
        timestamp_ns=None,
        duration_ns=None,
        outcome=None,
        details=None,
    ):
        if self.mode == "off":
            return False
        if not isinstance(event, str) or not event:
            raise ValueError("trace event must be a non-empty string")
        if self.mode == "summary" and event not in self.SUMMARY_EVENTS:
            return False
        if timestamp_ns is None:
            timestamp_ns = (
                self.clock.now_ns()
                if self.clock is not None and callable(getattr(self.clock, "now_ns", None))
                else time.monotonic_ns()
            )
        if isinstance(timestamp_ns, bool) or not isinstance(timestamp_ns, int) or timestamp_ns < 0 or timestamp_ns.bit_length() > 63:
            raise ValueError("timestamp_ns must be a non-negative integer")
        if duration_ns is not None and (
            isinstance(duration_ns, bool) or not isinstance(duration_ns, int) or duration_ns < 0 or duration_ns.bit_length() > 63
        ):
            raise ValueError("duration_ns must be a non-negative integer or None")

        entry = {
            "timestamp_ns": timestamp_ns,
            "event": event[:64],
            "stage": stage[:64] if isinstance(stage, str) else None,
            "frame": self._frame_key_value(frame_key),
            "duration_ns": duration_ns,
            "outcome": outcome[:64] if isinstance(outcome, str) else None,
            "details": self._scalar_details(details),
        }
        with self._lock:
            if len(self._events) == self.capacity:
                self._dropped += 1
            self._sequence += 1
            entry["sequence"] = self._sequence
            self._events.append(entry)
        return True

    def snapshot(self, *, limit=128):
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise ValueError("limit must be a non-negative integer")
        with self._lock:
            events = list(self._events)
            if limit:
                events = events[-limit:]
            else:
                events = []
            copied_events = []
            for item in events:
                copied = dict(item)
                if isinstance(item.get("frame"), dict):
                    copied["frame"] = dict(item["frame"])
                if isinstance(item.get("details"), dict):
                    copied["details"] = dict(item["details"])
                copied_events.append(copied)
            return {
                "mode": self.mode,
                "capacity": self.capacity,
                "count": len(self._events),
                "dropped": self._dropped,
                "latest_sequence": self._sequence,
                "events": tuple(copied_events),
            }

    def export_jsonl(self, path):
        """Write the retained trace window to a caller-selected JSONL file."""
        if not isinstance(path, str) or not path.strip():
            raise ValueError("trace path must be a non-empty string")
        snapshot = self.snapshot(limit=self.capacity)
        target = Path(path).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8", newline="\n") as stream:
            for event in snapshot["events"]:
                stream.write(json.dumps(event, ensure_ascii=False, allow_nan=False, separators=(",", ":")))
                stream.write("\n")
        return str(target)
