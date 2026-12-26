"""Per-frame identity, freshness validation, and bounded pipeline coordination."""
from collections import OrderedDict
from dataclasses import dataclass, field
import threading
import time


class PerceptionRequestTimeout(RuntimeError):
    """The lane request exceeded its pipeline deadline; a new frame may recover."""

    recoverable_perception_timeout = True

    def __init__(
        self, *, sequence=None, timeout_s=None, worker_diagnostics=None
    ):
        self.sequence = sequence
        self.timeout_s = timeout_s
        self.worker_diagnostics = (
            dict(worker_diagnostics)
            if isinstance(worker_diagnostics, dict) else None
        )
        detail = "lane perception request timed out"
        if sequence is not None:
            detail += f" for frame {sequence}"
        if timeout_s is not None:
            detail += f" after {float(timeout_s):.3f}s"
        super().__init__(detail)


class PerceptionFrameRejected(RuntimeError):
    """A captured frame is unusable, but the perception runtime can continue."""

    recoverable_perception_frame = True

    def __init__(
        self, reason, *, sequence=None, terminal_status="rejected", message=None
    ):
        if terminal_status not in {"rejected", "superseded"}:
            raise ValueError("terminal_status must be rejected or superseded")
        self.reason = str(reason)[:256]
        self.sequence = sequence
        self.terminal_status = terminal_status
        detail = message if message is not None else self.reason
        if message is None and sequence is not None:
            detail = f"frame {sequence}: {detail}"
        super().__init__(detail)


@dataclass(frozen=True)
class FrameKey:
    run_id: str
    source_epoch: str
    sequence: int

    def __post_init__(self):
        if not isinstance(self.run_id, str) or not self.run_id:
            raise ValueError("run_id must be a non-empty string")
        if not isinstance(self.source_epoch, str) or not self.source_epoch:
            raise ValueError("source_epoch must be a non-empty string")
        if (
            isinstance(self.sequence, bool)
            or not isinstance(self.sequence, int)
            or self.sequence < 0
        ):
            raise ValueError("sequence must be a non-negative integer")

    def as_dict(self):
        return {
            "run_id": self.run_id,
            "source_epoch": self.source_epoch,
            "sequence": self.sequence,
        }


@dataclass(frozen=True)
class FreshnessResult:
    fresh: bool
    reason: str
    age_ns: int | None = None


class FreshnessGuard:
    """Fail-closed timestamp and deadline checks using one monotonic clock domain."""

    @staticmethod
    def check(
        timestamp_ns,
        *,
        now_ns,
        max_age_ns,
        deadline_ns=None,
    ):
        for name, value in (("timestamp_ns", timestamp_ns), ("now_ns", now_ns)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if (
            isinstance(max_age_ns, bool)
            or not isinstance(max_age_ns, int)
            or max_age_ns < 1
        ):
            raise ValueError("max_age_ns must be a positive integer")
        if deadline_ns is not None and (
            isinstance(deadline_ns, bool)
            or not isinstance(deadline_ns, int)
            or deadline_ns < 0
        ):
            raise ValueError("deadline_ns must be a non-negative integer or None")

        if timestamp_ns > now_ns:
            return FreshnessResult(False, "future_timestamp", None)
        age_ns = now_ns - timestamp_ns
        if deadline_ns is not None and now_ns >= deadline_ns:
            return FreshnessResult(False, "pipeline_deadline_expired", age_ns)
        if age_ns > max_age_ns:
            return FreshnessResult(False, "source_age_exceeded", age_ns)
        return FreshnessResult(True, "fresh", age_ns)

    @classmethod
    def check_header(cls, header, *, now_ns, max_age_ns, deadline_ns=None):
        timestamp_ns = getattr(header, "timestamp_ns", None)
        valid = getattr(header, "valid", True)
        if valid is not True:
            return FreshnessResult(False, "invalid_message_header", None)
        return cls.check(
            timestamp_ns,
            now_ns=now_ns,
            max_age_ns=max_age_ns,
            deadline_ns=deadline_ns,
        )


@dataclass
class _FrameRecord:
    key: FrameKey
    captured_at_ns: int
    deadline_ns: int | None
    status: str = "pending"
    reason: str | None = None
    stages: dict = field(default_factory=dict)
    created_monotonic_ns: int = field(default_factory=time.monotonic_ns)


class PipelineCoordinator:
    """Tracks a bounded set of frames across capture, queue, inference and mode wait."""

    def __init__(self, *, trace=None, max_frames=128):
        if isinstance(max_frames, bool) or not isinstance(max_frames, int) or max_frames < 1:
            raise ValueError("max_frames must be a positive integer")
        self.trace = trace
        self.max_frames = max_frames
        self._frames = OrderedDict()
        self._lock = threading.RLock()
        self._dropped_records = 0

    def begin_frame(self, key, *, captured_at_ns, deadline_ns=None):
        if not isinstance(key, FrameKey):
            raise TypeError("key must be a FrameKey")
        if isinstance(captured_at_ns, bool) or not isinstance(captured_at_ns, int) or captured_at_ns < 0:
            raise ValueError("captured_at_ns must be a non-negative integer")
        if deadline_ns is not None and (
            isinstance(deadline_ns, bool) or not isinstance(deadline_ns, int) or deadline_ns < 0
        ):
            raise ValueError("deadline_ns must be a non-negative integer or None")
        with self._lock:
            self._frames[key] = _FrameRecord(key, captured_at_ns, deadline_ns)
            self._frames.move_to_end(key)
            while len(self._frames) > self.max_frames:
                self._frames.popitem(last=False)
                self._dropped_records += 1
        if self.trace is not None:
            self.trace.record(
                "frame_started",
                frame_key=key,
                timestamp_ns=captured_at_ns,
                details={"deadline_ns": deadline_ns},
            )
        return key

    def _record_for(self, key):
        with self._lock:
            return self._frames.get(key)

    def start_stage(self, key, stage, *, timestamp_ns=None):
        if not isinstance(stage, str) or not stage:
            raise ValueError("stage must be a non-empty string")
        record = self._record_for(key)
        if record is None:
            return False
        started = time.monotonic_ns()
        with self._lock:
            record.stages[stage] = {
                "started_monotonic_ns": started,
                "started_at_ns": timestamp_ns,
                "ended_at_ns": None,
                "duration_ns": None,
                "outcome": "running",
            }
        if self.trace is not None:
            self.trace.record(
                "stage_started",
                frame_key=key,
                stage=stage,
                timestamp_ns=timestamp_ns,
            )
        return True

    def finish_stage(
        self,
        key,
        stage,
        *,
        outcome="ok",
        timestamp_ns=None,
        details=None,
    ):
        record = self._record_for(key)
        if record is None:
            return False
        ended = time.monotonic_ns()
        with self._lock:
            stage_record = record.stages.get(stage)
            if stage_record is None:
                stage_record = {
                    "started_monotonic_ns": ended,
                    "started_at_ns": timestamp_ns,
                }
            duration_ns = max(0, ended - stage_record["started_monotonic_ns"])
            stage_record.update({
                "ended_at_ns": timestamp_ns,
                "duration_ns": duration_ns,
                "outcome": str(outcome),
            })
            record.stages[stage] = stage_record
        if self.trace is not None:
            self.trace.record(
                "stage_completed",
                frame_key=key,
                stage=stage,
                timestamp_ns=timestamp_ns,
                duration_ns=duration_ns,
                outcome=str(outcome),
                details=details,
            )
        return True

    def finish_frame(self, key, *, status="completed", reason=None, timestamp_ns=None):
        if status not in ("completed", "rejected", "timeout", "superseded", "cancelled", "failed"):
            raise ValueError("unsupported frame terminal status")
        with self._lock:
            record = self._frames.get(key)
            if record is None or record.status != "pending":
                return False
            record.status = status
            record.reason = str(reason)[:160] if reason is not None else None
        event = {
            "completed": "frame_completed",
            "rejected": "frame_rejected",
            "timeout": "frame_timeout",
            "superseded": "frame_superseded",
            "cancelled": "frame_cancelled",
            "failed": "frame_failed",
        }[status]
        if self.trace is not None:
            self.trace.record(
                event,
                frame_key=key,
                timestamp_ns=timestamp_ns,
                outcome=status,
                details={"reason": record.reason} if record.reason else None,
            )
        return True

    def snapshot(self, *, now_ns=None, limit=32):
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise ValueError("limit must be a non-negative integer")
        with self._lock:
            records = list(self._frames.values())[-limit:] if limit else []
            frames = []
            for record in records:
                age = (
                    max(0, now_ns - record.captured_at_ns)
                    if now_ns is not None else None
                )
                frames.append({
                    "key": record.key.as_dict(),
                    "captured_at_ns": record.captured_at_ns,
                    "deadline_ns": record.deadline_ns,
                    "age_ns": age,
                    "status": record.status,
                    "reason": record.reason,
                    "stages": {
                        name: {
                            "started_at_ns": stage.get("started_at_ns"),
                            "ended_at_ns": stage.get("ended_at_ns"),
                            "duration_ns": stage.get("duration_ns"),
                            "outcome": stage.get("outcome"),
                        }
                        for name, stage in record.stages.items()
                    },
                })
            return {
                "max_frames": self.max_frames,
                "tracked_frames": len(self._frames),
                "dropped_records": self._dropped_records,
                "frames": tuple(frames),
            }
