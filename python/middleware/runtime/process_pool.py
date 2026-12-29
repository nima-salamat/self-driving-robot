"""Opt-in bounded process pool for stateless auxiliary image detectors.

The lane tracker, controller, PID, emergency STOP and Arduino serial path
remain in their existing owners and are never submitted to this pool.
"""
from dataclasses import dataclass
import math
import multiprocessing as mp
import os
from pathlib import Path
import threading
import time


def _positive_count(value):
    if isinstance(value, bool):
        return None
    try:
        value = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if value > 0 else None


def _cpu_quota_count():
    """Return a conservative whole-CPU budget from common Linux cgroups."""
    try:
        quota, period = Path("/sys/fs/cgroup/cpu.max").read_text(
            encoding="ascii"
        ).split()[:2]
        if quota != "max":
            quota_value, period_value = float(quota), float(period)
            if quota_value > 0 and period_value > 0:
                # A fractional cgroup quota is not a full extra CPU slot.
                # Round down so the optional pool cannot oversubscribe it.
                return max(1, math.floor(quota_value / period_value))
    except (OSError, ValueError, IndexError):
        pass
    try:
        quota_value = float(Path(
            "/sys/fs/cgroup/cpu/cpu.cfs_quota_us"
        ).read_text(encoding="ascii").strip())
        period_value = float(Path(
            "/sys/fs/cgroup/cpu/cpu.cfs_period_us"
        ).read_text(encoding="ascii").strip())
        if quota_value > 0 and period_value > 0:
            return max(1, math.floor(quota_value / period_value))
    except (OSError, ValueError, OverflowError):
        pass
    return None


def _select_cpu_count(*candidates):
    valid = [item for item in (_positive_count(v) for v in candidates) if item]
    return max(1, min(valid)) if valid else 1


def available_cpu_count():
    """Count CPUs available to this process, not merely installed CPUs."""
    candidates = []
    process_count = getattr(os, "process_cpu_count", None)
    if callable(process_count):
        try:
            candidates.append(process_count())
        except Exception:
            pass
    affinity = getattr(os, "sched_getaffinity", None)
    if callable(affinity):
        try:
            candidates.append(len(affinity(0)))
        except Exception:
            pass
    try:
        candidates.append(os.cpu_count())
    except Exception:
        pass
    candidates.append(_cpu_quota_count())
    return _select_cpu_count(*candidates)


@dataclass(frozen=True)
class ProcessPoolPlan:
    requested: bool
    enabled: bool
    cpu_count: int
    reserved_cpu_slots: int
    worker_budget: int
    requested_max_workers: int | None
    worker_count: int
    active_detectors: tuple[str, ...]
    reason: str

    def snapshot(self):
        return {
            "requested": self.requested,
            "enabled": self.enabled,
            "backend": "process-pool" if self.enabled else "thread",
            "cpu_count": self.cpu_count,
            "reserved_cpu_slots": self.reserved_cpu_slots,
            "worker_budget": self.worker_budget,
            "requested_max_workers": self.requested_max_workers,
            "worker_count": self.worker_count,
            "active_detectors": list(self.active_detectors),
            "reason": self.reason,
        }


def resolve_process_pool_plan(
    *,
    requested,
    active_detectors,
    camera_backend="in-process",
    sign_backend="thread",
    sign_intra_op_threads=1,
    max_workers=None,
    cpu_count=None,
):
    """Reserve CPU capacity for the main process and existing process workers."""
    if not isinstance(requested, bool):
        raise TypeError("requested must be bool")
    if camera_backend not in {"in-process", "process"}:
        raise ValueError("camera_backend must be in-process or process")
    if sign_backend not in {"thread", "process"}:
        raise ValueError("sign_backend must be thread or process")
    if (
        isinstance(sign_intra_op_threads, bool)
        or not isinstance(sign_intra_op_threads, int)
        or sign_intra_op_threads < 1
    ):
        raise ValueError("sign_intra_op_threads must be a positive integer")
    if max_workers is not None and (
        isinstance(max_workers, bool)
        or not isinstance(max_workers, int)
        or not 1 <= max_workers <= 64
    ):
        raise ValueError("max_workers must be 1..64 or None")

    names = tuple(sorted({
        name.strip() for name in active_detectors
        if isinstance(name, str) and name.strip()
    }))
    cores = _positive_count(cpu_count) or available_cpu_count()
    reserved = 1  # main control / STOP / serial owner
    if camera_backend == "process":
        reserved += 1
    if sign_backend == "process":
        reserved += sign_intra_op_threads
    budget = max(0, cores - reserved)
    desired = min(
        len(names),
        max_workers if max_workers is not None else len(names),
    )
    count = min(desired, budget)

    if not requested:
        reason = "not_requested"
    elif not names:
        reason = "no_auxiliary_detectors_configured"
    elif count == 0:
        reason = "insufficient_cpu_budget"
    elif count < desired:
        reason = "worker_count_capped_by_cpu_budget"
    else:
        reason = "enabled"

    return ProcessPoolPlan(
        requested=requested,
        enabled=requested and count > 0,
        cpu_count=cores,
        reserved_cpu_slots=reserved,
        worker_budget=budget,
        requested_max_workers=max_workers,
        worker_count=count if requested else 0,
        active_detectors=names,
        reason=reason,
    )


_APRILTAG_FIELDS = (
    "AT_LEFT_ROI", "AT_TOP_ROI", "AT_RIGHT_ROI", "AT_BOTTOM_ROI",
    "DEBUG", "STREAM",
)
_TRAFFIC_FIELDS = (
    "TL_TOP_ROI", "TL_BOTTOM_ROI", "TL_LEFT_ROI", "TL_RIGHT_ROI",
    "TL_MIN_SATURATION", "TL_MIN_VALUE", "TL_MIN_CONTOUR_AREA",
    "TL_MIN_ACTIVE_BRIGHTNESS", "TL_RED_HUE_MIN", "TL_RED_HUE_MAX",
    "TL_RED_HUE_WRAP_MIN", "TL_GREEN_HUE_MIN", "TL_GREEN_HUE_MAX",
    "TL_RED_HSV_RANGES", "TL_GREEN_HSV_RANGES", "DEBUG",
)


def _safe_value(value):
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (tuple, list)):
        return tuple(_safe_value(item) for item in value)
    return None


def build_detector_specs(detectors):
    """Snapshot only serializable detector settings; never pickle live objects."""
    if not isinstance(detectors, dict):
        raise TypeError("detectors must be a mapping")
    specs = {}
    for kind, detector in detectors.items():
        if detector is None:
            continue
        if kind == "apriltag":
            config = getattr(detector, "config", None)
            defaults = {
                "AT_LEFT_ROI": 0.0, "AT_TOP_ROI": 0.0,
                "AT_RIGHT_ROI": 1.0, "AT_BOTTOM_ROI": 1.0,
                "DEBUG": False, "STREAM": False,
            }
            specs[kind] = {"config": {
                name: _safe_value(getattr(config, name, default))
                for name, default in defaults.items()
            }}
        elif kind == "traffic_light":
            config = getattr(detector, "config", None)
            if config is None:
                from modes.city import config_city
                config = config_city
            defaults = {
                "TL_TOP_ROI": 0.0, "TL_BOTTOM_ROI": 1.0,
                "TL_LEFT_ROI": 0.0, "TL_RIGHT_ROI": 1.0,
                "TL_MIN_SATURATION": 50, "TL_MIN_VALUE": 50,
                "TL_MIN_CONTOUR_AREA": 5.0, "TL_MIN_ACTIVE_BRIGHTNESS": 180,
                "DEBUG": False,
                "TL_RED_HSV_RANGES": (
                    ((0, 100, 100), (10, 255, 255)),
                    ((170, 100, 100), (180, 255, 255)),
                ),
                "TL_GREEN_HSV_RANGES": (((40, 50, 50), (90, 255, 255)),),
            }
            values = {
                name: _safe_value(getattr(config, name, default))
                for name, default in defaults.items()
            }
            hue_fields = (
                "TL_RED_HUE_MIN", "TL_RED_HUE_MAX", "TL_RED_HUE_WRAP_MIN",
                "TL_GREEN_HUE_MIN", "TL_GREEN_HUE_MAX",
            )
            # Preserve the source detector's selected HSV scheme: the
            # TrafficLightDetector uses tunable hue ranges only when all five
            # fields exist; otherwise it must retain configured HSV tuples.
            if all(hasattr(config, name) for name in hue_fields):
                values.update({
                    name: _safe_value(getattr(config, name))
                    for name in hue_fields
                })
            specs[kind] = {"config": values}
        elif kind == "object":
            lower, upper = getattr(detector, "lower", None), getattr(detector, "upper", None)
            if lower is None or upper is None:
                raise ValueError("object detector is missing HSV bounds")
            specs[kind] = {
                "lower_hsv": [int(item) for item in lower.reshape(-1).tolist()],
                "upper_hsv": [int(item) for item in upper.reshape(-1).tolist()],
                "min_area_percent": float(getattr(detector, "min_area_percent", 10.0)),
            }
        else:
            raise ValueError(f"unsupported detector kind: {kind!r}")
    return specs


_PROCESS_DETECTORS = {}


def _initialize_process_worker(detector_specs, ready_queue):
    global _PROCESS_DETECTORS
    try:
        # Pool processes are the parallel layer. Do not start nested OpenCV,
        # BLAS or NumExpr pools that oversubscribe small SBCs.
        for key in (
            "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
            "NUMEXPR_NUM_THREADS",
        ):
            os.environ[key] = "1"
        import cv2
        cv2.setNumThreads(1)
        from types import SimpleNamespace
        from vision.apriltag import ApriltagDetector
        from vision.object_detector import ObjectDetector
        from vision.traffic_light import TrafficLightDetector

        detectors = {}
        for kind, spec in detector_specs.items():
            if kind == "apriltag":
                detectors[kind] = ApriltagDetector(SimpleNamespace(**spec["config"]))
            elif kind == "traffic_light":
                detectors[kind] = TrafficLightDetector(SimpleNamespace(**spec["config"]))
            elif kind == "object":
                detectors[kind] = ObjectDetector(
                    lower_hsv=tuple(spec["lower_hsv"]),
                    upper_hsv=tuple(spec["upper_hsv"]),
                    min_area_percent=spec["min_area_percent"],
                )
        _PROCESS_DETECTORS = detectors
        ready_queue.put(("ready", os.getpid(), None))
    except BaseException as exc:
        try:
            ready_queue.put(("error", os.getpid(), f"{type(exc).__name__}: {exc}"[:512]))
        except Exception:
            pass
        raise


def _run_process_detector(kind, frame, debug_frame):
    detector = _PROCESS_DETECTORS.get(kind)
    if detector is None:
        raise RuntimeError(f"worker has no {kind!r} detector")
    if kind == "apriltag":
        tags, rendered, largest, coordinate = detector.detect(frame, debug_frame)
        return {
            "tags": tags, "debug_frame": rendered,
            "largest_tag": largest, "coordinate": coordinate,
        }
    if kind == "traffic_light":
        color, rendered = detector.detect(frame)
        return {
            "color": color,
            "debug_frame": rendered,
            "detections": tuple(getattr(detector, "last_detections", ()) or ()),
            "roi": (
                tuple(detector.last_roi)
                if getattr(detector, "last_roi", None) is not None else None
            ),
        }
    if kind == "object":
        detected, percent, mask = detector.detect(frame)
        return {
            "detected": bool(detected),
            "percent": float(percent),
            "component": detector.localize(frame, mask),
        }
    raise RuntimeError(f"unsupported detector kind: {kind!r}")


class ProcessPoolUnavailable(RuntimeError):
    """The optional process pool is closed or broken."""


class ProcessPoolTaskTimeout(TimeoutError):
    """An auxiliary detector task exceeded its process-pool deadline."""


class ProcessPoolTaskInterrupted(ProcessPoolUnavailable):
    """A submitted detector task lost its process pool before returning."""


class ProcessPerceptionPool:
    """Shared spawn-based pool with bounded submissions and explicit teardown."""

    def __init__(
        self, detector_specs, *, max_workers, task_timeout_s=2.0,
        startup_timeout_s=15.0,
    ):
        if not isinstance(detector_specs, dict) or not detector_specs:
            raise ValueError("detector_specs must not be empty")
        if (
            isinstance(max_workers, bool) or not isinstance(max_workers, int)
            or not 1 <= max_workers <= len(detector_specs)
        ):
            raise ValueError("max_workers must be between 1 and detector count")
        for name, value in (("task_timeout_s", task_timeout_s),
                            ("startup_timeout_s", startup_timeout_s)):
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(float(value)) or value <= 0):
                raise ValueError(f"{name} must be finite and positive")

        self.detector_specs = dict(detector_specs)
        self.max_workers = max_workers
        self.task_timeout_s = float(task_timeout_s)
        self.startup_timeout_s = float(startup_timeout_s)
        self._lock = threading.RLock()
        self._slots = threading.BoundedSemaphore(len(self.detector_specs))
        self._pending_capacity = len(self.detector_specs)
        self._pool = None
        self._ready_queue = None
        self._closed = False
        self._broken = False
        self._started = False
        self._worker_pids = []
        self._submitted = self._completed = self._failed = self._timed_out = 0
        self._last_error = None
        self.start()

    def start(self):
        with self._lock:
            if self._closed or self._broken:
                raise ProcessPoolUnavailable("process pool cannot be restarted")
            if self._started:
                return False
            context = mp.get_context("spawn")
            ready_queue = context.Queue()
            pool = None
            try:
                pool = context.Pool(
                    processes=self.max_workers,
                    initializer=_initialize_process_worker,
                    initargs=(self.detector_specs, ready_queue),
                )
                deadline = time.monotonic() + self.startup_timeout_s
                pids = []
                for _ in range(self.max_workers):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("process-pool startup timed out")
                    try:
                        status, pid, detail = ready_queue.get(timeout=remaining)
                    except Exception as exc:
                        raise TimeoutError("process-pool worker initialization timed out") from exc
                    if status != "ready":
                        raise RuntimeError(
                            f"process-pool worker {pid} failed initialization: {detail}"
                        )
                    pids.append(int(pid))
                self._pool, self._ready_queue = pool, ready_queue
                self._worker_pids = pids
                self._started = True
                return True
            except Exception:
                if pool is not None:
                    try:
                        pool.terminate()
                        pool.join()
                    except Exception:
                        pass
                try:
                    ready_queue.close()
                    ready_queue.join_thread()
                except Exception:
                    pass
                self._broken = True
                raise

    def run(self, kind, frame, debug_frame=None):
        if kind not in self.detector_specs:
            raise ValueError(f"detector {kind!r} is not registered")
        if frame is None:
            raise ValueError("frame cannot be None")
        if not self._slots.acquire(timeout=self.task_timeout_s):
            raise ProcessPoolUnavailable("process-pool submission capacity exhausted")
        try:
            with self._lock:
                if self._closed or self._broken or self._pool is None:
                    raise ProcessPoolUnavailable(self._last_error or "process pool unavailable")
                pool = self._pool
                self._submitted += 1
                try:
                    async_result = pool.apply_async(
                        _run_process_detector, (kind, frame, debug_frame)
                    )
                except Exception as exc:
                    self._failed += 1
                    self._last_error = f"{type(exc).__name__}: {exc}"[:512]
                    raise ProcessPoolUnavailable(self._last_error) from exc

            deadline = time.monotonic() + self.task_timeout_s
            while True:
                with self._lock:
                    if self._closed or self._broken or self._pool is not pool:
                        raise ProcessPoolTaskInterrupted(
                            self._last_error or "process pool stopped during inference"
                        )
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    reason = (
                        f"{kind} process-pool inference timed out after "
                        f"{self.task_timeout_s:.3f}s"
                    )
                    self._break_pool(reason)
                    raise ProcessPoolTaskTimeout(reason)
                try:
                    value = async_result.get(timeout=min(0.05, remaining))
                except mp.TimeoutError:
                    continue
                except Exception as exc:
                    with self._lock:
                        self._failed += 1
                        self._last_error = f"{type(exc).__name__}: {exc}"[:512]
                    raise
                with self._lock:
                    self._completed += 1
                return value
        finally:
            self._slots.release()

    def _break_pool(self, reason):
        with self._lock:
            if self._closed or self._broken:
                return
            self._broken = True
            self._closed = True
            self._timed_out += 1
            self._last_error = str(reason)[:512]
            pool, ready_queue = self._pool, self._ready_queue
            self._pool = self._ready_queue = None
        self._terminate(pool, ready_queue)

    @staticmethod
    def _terminate(pool, ready_queue):
        if pool is not None:
            try:
                pool.terminate()
                pool.join()
            except Exception:
                pass
        if ready_queue is not None:
            try:
                ready_queue.close()
                ready_queue.join_thread()
            except Exception:
                pass

    def snapshot(self):
        with self._lock:
            state = (
                "broken" if self._broken else
                "stopped" if self._closed else
                "running" if self._started else "not_started"
            )
            return {
                "backend": "process-pool",
                "state": state,
                "available": state == "running",
                "worker_count": self.max_workers,
                "worker_pids": list(self._worker_pids),
                "detectors": sorted(self.detector_specs),
                "submitted": self._submitted,
                "completed": self._completed,
                "failed": self._failed,
                "timed_out": self._timed_out,
                "pending_capacity": self._pending_capacity,
                "last_error": self._last_error,
            }

    def shutdown(self):
        with self._lock:
            if self._closed and self._pool is None:
                return ()
            self._closed = True
            pool, ready_queue = self._pool, self._ready_queue
            self._pool = self._ready_queue = None
        self._terminate(pool, ready_queue)
        return ()
