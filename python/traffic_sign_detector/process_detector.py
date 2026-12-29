"""Process-isolated sign inference with a single replaceable latest-frame slot."""
from __future__ import annotations

import logging
import math
import multiprocessing as mp
import os
import queue
import signal
import threading
import time
from multiprocessing.shared_memory import SharedMemory

import numpy as np

from utils.logging_setup import configure_worker_logging, get_logging_context

logger = logging.getLogger(__name__)


def _replace_queue_item(target, item):
    """Keep the newest item in a bounded multiprocessing queue."""
    try:
        target.put_nowait(item)
        return True
    except queue.Full:
        # Multiprocessing.Queue has a feeder thread. The semaphore can report
        # Full just before the feeder has made the previous item readable.
        # Retry briefly rather than silently losing the newest camera frame.
        for _ in range(3):
            try:
                target.get(timeout=0.001)
                break
            except queue.Empty:
                continue
        else:
            return False
        try:
            target.put_nowait(item)
            return True
        except queue.Full:
            return False


def _make_detector(
    method,
    detector_factory=None,
    intra_op_num_threads=1,
    svm_temporal_tracking_enabled=False,
):
    method = str(method).lower()
    if not isinstance(svm_temporal_tracking_enabled, bool):
        raise ValueError("svm_temporal_tracking_enabled must be a boolean")
    if detector_factory is not None:
        detector = detector_factory()
    elif method == "svm":
        from traffic_sign_detector.svm_detector import TrafficSignDetector
        detector = TrafficSignDetector(
            temporal_tracking_enabled=svm_temporal_tracking_enabled
        )
    else:
        from traffic_sign_detector.yolo_detector import TrafficSignDetector
        detector = TrafficSignDetector(intra_op_num_threads=intra_op_num_threads)

    # Custom factories are used by tests/integrators; apply the SVM-only option
    # when the returned detector exposes the same opt-in interface.
    if method == "svm":
        setter = getattr(detector, "set_temporal_tracking_enabled", None)
        if callable(setter):
            setter(svm_temporal_tracking_enabled)
    return detector


def _sign_worker(method, detector_factory, intra_op_num_threads,
                 svm_temporal_tracking_enabled, requests, results, ready,
                 ready_payload, stop_event, paused_event, requests_enabled,
                 idle_event, active_event, shared_memory_name, frame_lock,
                 frame_sequence, generation, request_event, log_queue=None,
                 log_level="INFO"):
    """Infer from a shared-memory latest-frame slot; queues carry metadata only."""
    configure_worker_logging(log_queue, level=log_level)
    # ONNX is an auxiliary task; let the main lane/control and camera workers
    # run first when all processes compete for the Pi's small CPU budget.
    try:
        os.nice(8)
    except (AttributeError, OSError):
        pass
    try:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    except (AttributeError, ValueError):
        pass

    shared_frame = None
    try:
        shared_frame = SharedMemory(name=shared_memory_name)
        try:
            import cv2
            cv2.setNumThreads(1)
        except Exception:
            logger.debug("Could not bound OpenCV threads in sign worker", exc_info=True)
        detector = _make_detector(
            method,
            detector_factory,
            intra_op_num_threads,
            svm_temporal_tracking_enabled,
        )
        ready_payload.put((True, None), timeout=2.0)
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"
        logger.exception("Process sign detector failed to initialize")
        if shared_frame is not None:
            try:
                shared_frame.close()
            except Exception:
                logger.debug("Could not close sign shared memory after startup failure", exc_info=True)
        try:
            ready_payload.put((False, detail), timeout=1.0)
        except Exception:
            pass
        ready.set()
        return
    ready.set()

    try:
        while not stop_event.is_set():
            request = None
            frame = None

            # Dequeue and publish the active/idle transition under the same lock
            # as submit()/pause(). Otherwise pause() can see idle after get()
            # removes a descriptor but before this worker marks itself active.
            with frame_lock:
                request_event.clear()
                try:
                    request = requests.get_nowait()
                except queue.Empty:
                    try:
                        # Queue.full() also accounts for an item reserved by the
                        # feeder but not yet readable from its pipe.
                        queued = requests.full()
                    except (NotImplementedError, OSError):
                        queued = False
                    if queued:
                        idle_event.clear()
                    else:
                        idle_event.set()

                if request is not None:
                    active_event.set()
                    idle_event.clear()
                    (
                        request_id, request_generation, frame_shape, submitted_at,
                        frame_captured_at, confidence_threshold,
                        svm_rejection_threshold, target_sign_types,
                    ) = request

                    request_is_current = (
                        int(request_generation) == int(generation.value)
                        and not paused_event.is_set()
                        and requests_enabled.is_set()
                        and not stop_event.is_set()
                        and int(frame_sequence.value) == int(request_id)
                    )
                    if request_is_current:
                        frame = np.ndarray(
                            tuple(frame_shape), dtype=np.uint8, buffer=shared_frame.buf
                        ).copy()

                    if frame is None:
                        active_event.clear()
                        try:
                            queued = requests.full()
                        except (NotImplementedError, OSError):
                            queued = False
                        if queued:
                            idle_event.clear()
                        else:
                            idle_event.set()
                        request = None

            if request is None:
                # Bounded polling also covers Queue feeder delays without making
                # the main control loop wait for an IPC queue to become readable.
                request_event.wait(0.01)
                continue

            started = time.monotonic()
            try:
                if str(method).lower() == "svm":
                    options = {}
                    if svm_rejection_threshold is not None:
                        options["svm_rejection_threshold"] = svm_rejection_threshold
                    result = detector.process_frame(frame, debug_frame=None, **options)
                else:
                    options = {}
                    if confidence_threshold is not None:
                        options["confidence_threshold"] = confidence_threshold
                    if target_sign_types is not None:
                        options["target_sign_types"] = target_sign_types
                    result = detector.process_frame(frame, debug_frame=None, **options)

                if not isinstance(result, dict):
                    raise TypeError("sign detector must return a dictionary")

                # Keep large image/mask results out of the control-process IPC.
                result = dict(result)
                result.pop("binary_mask", None)
                result.pop("debug_frame", None)
                completed_at = time.monotonic()
                _replace_queue_item(
                    results,
                    (
                        "ok", request_id, result, submitted_at, completed_at,
                        (completed_at - started) * 1000.0, None, frame_captured_at,
                    ),
                )
            except Exception as exc:
                completed_at = time.monotonic()
                detail = f"{type(exc).__name__}: {exc}"
                logger.exception("Process sign inference failed")
                _replace_queue_item(
                    results,
                    (
                        "error", request_id, None, submitted_at, completed_at,
                        (completed_at - started) * 1000.0, detail, frame_captured_at,
                    ),
                )
            finally:
                with frame_lock:
                    active_event.clear()
                    try:
                        queued = requests.full()
                    except (NotImplementedError, OSError):
                        queued = False
                    if queued:
                        idle_event.clear()
                        request_event.set()
                    else:
                        idle_event.set()
    finally:
        try:
            shared_frame.close()
        except Exception:
            logger.debug("Could not close sign shared memory in worker", exc_info=True)


class ProcessSignDetector:
    """API-compatible sign detector worker using spawn and latest-frame replacement.

    Frames are never accumulated: at most one request waits while one inference
    is running. New submissions replace that waiting request, so the worker picks
    up the newest available frame when its current inference finishes.
    """

    multiprocess = True
    STARTUP_TIMEOUT_S = 45.0

    def __init__(
        self, method="yolo", *, detector_factory=None, intra_op_num_threads=1,
        svm_temporal_tracking_enabled=False,
        max_frame_bytes=4 * 1024 * 1024,
    ):
        self.method = str(method).lower()
        if not isinstance(svm_temporal_tracking_enabled, bool):
            raise ValueError("svm_temporal_tracking_enabled must be a boolean")
        self.svm_temporal_tracking_enabled = svm_temporal_tracking_enabled
        self.intra_op_num_threads = int(intra_op_num_threads)
        if self.intra_op_num_threads < 1:
            raise ValueError("intra_op_num_threads must be a positive integer")
        self._max_frame_bytes = int(max_frame_bytes)
        if self._max_frame_bytes < 1:
            raise ValueError("max_frame_bytes must be a positive integer")
        self._context = mp.get_context("spawn")
        self._log_queue, self._log_level = get_logging_context()
        self._shared_frame = SharedMemory(create=True, size=self._max_frame_bytes)
        self._frame_lock = self._context.Lock()
        self._frame_sequence = self._context.Value("q", 0, lock=False)
        # Invalidates descriptors dequeued just before pause, even if the
        # detector is resumed before that worker reaches its pause check.
        self._generation = self._context.Value("q", 0, lock=False)
        self._submit_lock = threading.Lock()
        self._requests = self._context.Queue(maxsize=1)
        self._results = self._context.Queue(maxsize=1)
        self._ready_payload = self._context.Queue(maxsize=1)
        self._ready = self._context.Event()
        self._stop = self._context.Event()
        self._paused = self._context.Event()
        self._requests_enabled = self._context.Event()
        self._requests_enabled.set()
        self._idle = self._context.Event()
        self._idle.set()
        self._active = self._context.Event()
        self._request_event = self._context.Event()
        self._lock = threading.Lock()
        self._next_id = 0
        self._submitted = 0
        self._completed = 0
        self._failures = 0
        self._replaced = 0
        self._dropped = 0
        self._latest = None
        self._last_result_at = None
        self._last_submit_at = None
        self._last_latency_ms = None
        self._last_error = None
        self._closed = False
        self._resources_closed = False

        self._worker = self._context.Process(
            target=_sign_worker,
            name="robot-sign-detector",
            args=(
                self.method, detector_factory, self.intra_op_num_threads,
                self.svm_temporal_tracking_enabled,
                self._requests, self._results,
                self._ready, self._ready_payload, self._stop, self._paused,
                self._requests_enabled, self._idle, self._active,
                self._shared_frame.name, self._frame_lock, self._frame_sequence,
                self._generation, self._request_event, self._log_queue,
                self._log_level,
            ),
            daemon=True,
        )
        try:
            self._worker.start()
        except Exception:
            self.close()
            raise
        if not self._ready.wait(self.STARTUP_TIMEOUT_S):
            self.close()
            raise RuntimeError(
                f"Sign detector process did not initialize within "
                f"{self.STARTUP_TIMEOUT_S:.0f} seconds"
            )
        try:
            success, detail = self._ready_payload.get(timeout=1.0)
        except queue.Empty:
            self.close()
            raise RuntimeError("Sign detector process exited during initialization")
        if not success:
            self.close()
            raise RuntimeError(f"Sign detector process initialization failed: {detail}")
        logger.info(
            "Using multiprocessing traffic-sign inference "
            "(method=%s, intra_op_threads=%s, shared-memory frame slot)",
            self.method, self.intra_op_num_threads,
        )

    def submit(
        self, frame, debug_frame=None, confidence_threshold=None,
        target_sign_types=None, frame_captured_at=None,
        svm_rejection_threshold=None,
    ):
        if frame is None or self._closed:
            return None
        if self._paused.is_set() or not self._requests_enabled.is_set() or self._stop.is_set():
            return None

        source = np.asarray(frame)
        if source.dtype != np.uint8 or source.ndim != 3 or source.shape[2] != 3:
            detail = "sign frame must be a uint8 HxWx3 array"
            with self._lock:
                self._dropped += 1
                self._last_error = detail
            return None
        if source.size == 0 or source.nbytes > self._max_frame_bytes:
            detail = (
                f"sign frame needs {source.nbytes} bytes, shared slot capacity is "
                f"{self._max_frame_bytes}"
            )
            with self._lock:
                self._dropped += 1
                should_log = self._last_error != detail
                self._last_error = detail
            if should_log:
                logger.error("%s", detail)
            return None

        with self._submit_lock:
            if self._closed or self._paused.is_set() or not self._requests_enabled.is_set() or self._stop.is_set():
                return None

            submitted_at = time.monotonic()
            try:
                frame_captured_at = float(frame_captured_at)
                if not math.isfinite(frame_captured_at) or frame_captured_at <= 0:
                    frame_captured_at = submitted_at
            except (TypeError, ValueError):
                frame_captured_at = submitted_at

            with self._lock:
                self._next_id += 1
                request_id = self._next_id
                self._last_submit_at = submitted_at

            # Serialize shared-slot publication, queue replacement and the idle
            # flag under one short lock. The detector copies pixels under this
            # lock, but inference itself always runs outside it.
            with self._frame_lock:
                if self._paused.is_set() or not self._requests_enabled.is_set() or self._stop.is_set():
                    return None
                request = (
                    request_id,
                    int(self._generation.value),
                    tuple(int(dim) for dim in source.shape),
                    submitted_at,
                    frame_captured_at,
                    confidence_threshold,
                    svm_rejection_threshold,
                    tuple(target_sign_types) if target_sign_types is not None else None,
                )
                self._idle.clear()
                slot = np.ndarray(
                    source.shape, dtype=np.uint8, buffer=self._shared_frame.buf
                )
                np.copyto(slot, source)
                self._frame_sequence.value = request_id

                try:
                    replacing_waiting_frame = self._requests.full()
                except (NotImplementedError, OSError):
                    replacing_waiting_frame = False

                if not _replace_queue_item(self._requests, request):
                    with self._lock:
                        self._dropped += 1
                    # Wake the consumer to discard any queued descriptor which
                    # became stale after the shared latest-frame slot was updated.
                    self._request_event.set()
                    self._refresh_idle_locked()
                    return None

                with self._lock:
                    self._submitted += 1
                    if replacing_waiting_frame:
                        self._replaced += 1
                self._request_event.set()
            return request_id

    def _collect_results(self):
        # Health/status polling can overlap application shutdown. close() sets
        # _closed before closing the multiprocessing queues; a poll that already
        # passed this check may still race Queue.close(), so handle that below too.
        if self._closed:
            return

        newest = None
        while True:
            try:
                item = self._results.get_nowait()
            except queue.Empty:
                break
            except (EOFError, OSError, ValueError):
                if self._closed:
                    break
                raise
            newest = item

        if newest is None:
            return
        (
            kind, request_id, result, submitted_at, completed_at,
            latency_ms, error, frame_captured_at,
        ) = newest
        with self._lock:
            if kind == "error":
                self._failures += 1
                self._last_error = error
                self._last_latency_ms = latency_ms
                return
            self._latest = (
                request_id, result, submitted_at, completed_at, frame_captured_at
            )
            self._completed += 1
            self._last_result_at = completed_at
            self._last_latency_ms = latency_ms
            self._last_error = None

    def latest(self, max_age_s=None):
        self._collect_results()
        with self._lock:
            latest = self._latest
        if latest is None or max_age_s is None:
            return latest
        max_age_s = max(0.0, float(max_age_s))
        frame_captured_at = latest[4] if len(latest) >= 5 else latest[2]
        input_age_s = max(0.0, time.monotonic() - frame_captured_at)
        return latest if input_age_s < max_age_s else None

    def _refresh_idle_locked(self):
        """Keep idle truthful while a queued item is still in the Queue feeder."""
        if self._closed:
            self._idle.set()
            return
        try:
            queued = self._requests.full()
        except (NotImplementedError, EOFError, OSError, ValueError):
            queued = False
        if self._active.is_set() or queued:
            self._idle.clear()
        else:
            self._idle.set()
        if queued:
            self._request_event.set()

    def pause(self):
        with self._submit_lock:
            if self._closed:
                return
            with self._frame_lock:
                self._generation.value += 1
                self._paused.set()
                self._discard_waiting_requests_locked()
                self._refresh_idle_locked()

    def resume(self):
        with self._submit_lock:
            if self._closed:
                return
            with self._frame_lock:
                if not self._stop.is_set():
                    self._paused.clear()

    def pause_requests(self):
        with self._submit_lock:
            if self._closed:
                return
            with self._frame_lock:
                self._generation.value += 1
                self._requests_enabled.clear()
                self._discard_waiting_requests_locked()
                self._refresh_idle_locked()

    def resume_requests(self):
        with self._submit_lock:
            if self._closed:
                return
            with self._frame_lock:
                if not self._stop.is_set():
                    self._requests_enabled.set()

    def _discard_waiting_requests(self):
        with self._submit_lock:
            if self._closed:
                return
            with self._frame_lock:
                self._discard_waiting_requests_locked()
                self._refresh_idle_locked()

    def _discard_waiting_requests_locked(self):
        self._request_event.clear()
        if self._closed:
            return
        while True:
            try:
                self._requests.get_nowait()
            except queue.Empty:
                break
            except (EOFError, OSError, ValueError):
                if self._closed:
                    break
                raise

    def wait_until_idle(self, timeout=None):
        return self._idle.wait(timeout)

    def status(self):
        self._collect_results()
        now = time.monotonic()
        with self._lock:
            latest = self._latest
            last_result_at = self._last_result_at
            last_submit_at = self._last_submit_at
            counts = {
                "submitted": self._submitted,
                "completed": self._completed,
                "failures": self._failures,
                "replaced": self._replaced,
                "dropped": self._dropped,
                "last_latency_ms": self._last_latency_ms,
                "last_error": self._last_error,
            }
        if self._closed:
            queue_depth = 0
        else:
            try:
                queue_depth = self._requests.qsize()
            except (NotImplementedError, EOFError, OSError, ValueError):
                # A concurrent close can invalidate qsize() after the first
                # _closed check. Shutdown also sets idle, so this fallback is 0.
                queue_depth = 0 if self._closed else int(not self._idle.is_set())
        return {
            "worker_alive": self._worker.is_alive(),
            "frame_transport": "shared_memory",
            "shared_memory_frame_bytes": self._max_frame_bytes,
            "intra_op_num_threads": self.intra_op_num_threads,
            "paused": self._paused.is_set(),
            "requests_enabled": self._requests_enabled.is_set(),
            "queue_depth": queue_depth,
            **counts,
            "last_result_request_id": latest[0] if latest is not None else None,
            "last_result_age_s": (
                max(0.0, now - last_result_at) if last_result_at is not None else None
            ),
            "last_result_input_age_s": (
                max(
                    0.0,
                    now - (latest[4] if len(latest) >= 5 else latest[2]),
                ) if latest is not None else None
            ),
            "last_submit_age_s": (
                max(0.0, now - last_submit_at) if last_submit_at is not None else None
            ),
            "inference_in_flight": self._active.is_set() or queue_depth > 0,
        }

    def close(self):
        """Stop the worker before releasing IPC and shared-memory resources.

        Serialize shutdown with submit() so the shared frame slot cannot be
        closed/unlinked while a producer is still copying a new image into it.
        A process that survives terminate/kill keeps its resources allocated;
        a later close() call may retry the shutdown safely.
        """
        submit_lock = getattr(self, "_submit_lock", None)
        if submit_lock is None:
            logger.error(
                "Cannot safely close process sign detector: submit lock is unavailable"
            )
            return False

        # submit() takes this lock before _frame_lock. close() only takes the
        # submit lock, then signals/stops the process and waits for it to exit.
        # This preserves one lock order and prevents new shared-slot writes
        # before queue/shared-memory teardown begins.
        with submit_lock:
            if getattr(self, "_resources_closed", False):
                return True

            self._closed = True
            self._stop.set()
            self._request_event.set()
            self._paused.clear()
            self._requests_enabled.clear()
            self._idle.set()
            worker = getattr(self, "_worker", None)
            if worker is not None:
                try:
                    if worker.is_alive():
                        worker.join(timeout=3.0)
                    if worker.is_alive():
                        worker.terminate()
                        worker.join(timeout=1.0)
                    if worker.is_alive():
                        kill = getattr(worker, "kill", None)
                        if callable(kill):
                            kill()
                            worker.join(timeout=1.0)
                except Exception:
                    logger.exception("Failed to stop process sign detector")

                try:
                    still_alive = worker.is_alive()
                except Exception:
                    logger.exception("Could not verify process sign detector shutdown")
                    return False
                if still_alive:
                    logger.critical(
                        "Process sign detector is still alive after terminate/kill; "
                        "keeping its IPC queues and shared memory allocated for a safe retry"
                    )
                    return False

            for channel in (
                getattr(self, "_requests", None),
                getattr(self, "_results", None),
                getattr(self, "_ready_payload", None),
            ):
                if channel is not None:
                    try:
                        channel.cancel_join_thread()
                        channel.close()
                    except Exception:
                        logger.exception("Could not close a process sign detector IPC queue")

            shared_frame = getattr(self, "_shared_frame", None)
            if shared_frame is not None:
                try:
                    shared_frame.close()
                except Exception:
                    logger.debug("Could not close parent sign shared memory", exc_info=True)
                try:
                    shared_frame.unlink()
                except FileNotFoundError:
                    pass
                except Exception:
                    logger.exception("Could not unlink parent sign shared memory")

            self._resources_closed = True
            return True
