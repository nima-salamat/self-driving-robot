import logging
import math
import queue
import threading
import time


class AsyncSignDetector:
    """Single-worker latest-frame adapter for an existing sign detector."""

    def __init__(self, detector):
        self.detector = detector
        self._requests = queue.Queue(maxsize=1)
        self._lock = threading.Lock()
        self._latest = None  # (request_id, result, submitted_at, completed_at, frame_captured_at)
        self._next_id = 0
        self._submitted = 0
        self._completed = 0
        self._failures = 0
        self._replaced = 0
        self._dropped = 0
        self._last_result_at = None
        self._last_submit_at = None
        self._last_latency_ms = None
        self._last_error = None
        self._stop = threading.Event()
        self._closed = False
        self._paused = False  # phase-owned pause, managed by pause()/resume()
        self._requests_enabled = True  # operator-owned gate, independent of phase state
        self._hide_rejected_debug = False
        self._active = False
        self._idle_event = threading.Event()
        self._idle_event.set()
        self._worker = threading.Thread(
            target=self._run,
            name="sign-detector",
            daemon=True,
        )
        self._worker.start()

    def submit(
        self, frame, debug_frame=None, confidence_threshold=None,
        svm_rejection_threshold=None, target_sign_types=None,
        frame_captured_at=None,
    ):
        if frame is None:
            return None
        submitted_at = time.monotonic()
        try:
            frame_captured_at = float(frame_captured_at)
            if not math.isfinite(frame_captured_at) or frame_captured_at <= 0:
                frame_captured_at = submitted_at
        except (TypeError, ValueError):
            frame_captured_at = submitted_at
        with self._lock:
            if self._closed or self._paused or not self._requests_enabled or self._stop.is_set():
                return None
            self._next_id += 1
            request_id = self._next_id
            self._last_submit_at = submitted_at
            request = (
                request_id, frame, debug_frame, submitted_at,
                confidence_threshold, svm_rejection_threshold,
                target_sign_types, frame_captured_at,
            )
            try:
                self._requests.put_nowait(request)
            except queue.Full:
                try:
                    self._requests.get_nowait()
                    self._requests.task_done()
                    self._replaced += 1
                except queue.Empty:
                    pass
                try:
                    self._requests.put_nowait(request)
                except queue.Full:
                    self._dropped += 1
                    return None
            self._submitted += 1
            self._idle_event.clear()
            return request_id

    def _discard_queued_requests_locked(self):
        while True:
            try:
                self._requests.get_nowait()
            except queue.Empty:
                break
            else:
                self._requests.task_done()
        if not self._active and self._requests.empty():
            self._idle_event.set()

    def pause(self):
        """Stop accepting requests and discard queued frames at a phase boundary."""
        with self._lock:
            if self._closed:
                return
            self._paused = True
            self._discard_queued_requests_locked()

    def resume(self):
        """Clear the phase pause; the independent operator request gate still applies."""
        with self._lock:
            if not self._closed and not self._stop.is_set():
                self._paused = False

    def pause_requests(self):
        """Reject new inference requests and discard queued frames without changing phase state."""
        with self._lock:
            if self._closed:
                return
            self._requests_enabled = False
            self._discard_queued_requests_locked()

    def resume_requests(self):
        """Re-enable operator-gated inference requests; phase pause still takes precedence."""
        with self._lock:
            if not self._closed and not self._stop.is_set():
                self._requests_enabled = True

    def set_debug_overlay_options(self, *, hide_rejected=False):
        """Update presentation-only sign diagnostics without changing inference."""
        with self._lock:
            self._hide_rejected_debug = bool(hide_rejected)

    def wait_until_idle(self, timeout=None):
        """Wait for any inference already in flight to finish."""
        return self._idle_event.wait(timeout)

    def latest(self, max_age_s=None):
        with self._lock:
            latest = self._latest

        if latest is None or max_age_s is None:
            return latest

        max_age_s = max(0.0, float(max_age_s))
        frame_captured_at = latest[4] if len(latest) >= 5 else latest[2]
        input_age_s = max(0.0, time.monotonic() - frame_captured_at)
        return latest if input_age_s < max_age_s else None

    def _run(self):
        logger = logging.getLogger(__name__)
        while not self._stop.is_set():
            try:
                (request_id, frame, debug_frame, submitted_at,
                 confidence_threshold, svm_rejection_threshold, target_sign_types,
                 frame_captured_at) = self._requests.get(timeout=0.1)
            except queue.Empty:
                continue

            with self._lock:
                should_process = not self._paused and self._requests_enabled and not self._stop.is_set()
                if should_process:
                    self._active = True
                    self._idle_event.clear()
            if not should_process:
                self._requests.task_done()
                with self._lock:
                    if not self._active and self._requests.empty():
                        self._idle_event.set()
                continue

            started = time.monotonic()
            try:
                with self._lock:
                    hide_rejected_debug = self._hide_rejected_debug
                overlay_setter = getattr(
                    self.detector, "set_debug_overlay_options", None
                )
                if callable(overlay_setter):
                    overlay_setter(hide_rejected=hide_rejected_debug)

                if (
                    confidence_threshold is None
                    and svm_rejection_threshold is None
                    and target_sign_types is None
                ):
                    result = self.detector.process_frame(frame, debug_frame=debug_frame)
                else:
                    options = {}
                    if confidence_threshold is not None:
                        options["confidence_threshold"] = confidence_threshold
                    if svm_rejection_threshold is not None:
                        options["svm_rejection_threshold"] = svm_rejection_threshold
                    if target_sign_types is not None:
                        options["target_sign_types"] = target_sign_types
                    result = self.detector.process_frame(
                        frame,
                        debug_frame=debug_frame,
                        **options,
                    )
                completed_at = time.monotonic()
                inference_ms = (completed_at - started) * 1000.0
                with self._lock:
                    self._latest = (
                        request_id,
                        result,
                        submitted_at,
                        completed_at,
                        frame_captured_at,
                    )
                    self._completed += 1
                    self._last_result_at = completed_at
                    self._last_latency_ms = (completed_at - started) * 1000.0
                    self._last_error = None
            except Exception as exc:
                with self._lock:
                    self._failures += 1
                    self._last_error = f"{type(exc).__name__}: {exc}"
                logger.exception("Asynchronous sign detection failed")
            finally:
                self._requests.task_done()
                with self._lock:
                    self._active = False
                    if self._requests.empty():
                        self._idle_event.set()

    def status(self):
        with self._lock:
            last_result_age_s = (
                max(0.0, time.monotonic() - self._last_result_at)
                if self._last_result_at is not None
                else None
            )
            return {
                "worker_alive": self._worker.is_alive(),
                "closed": self._closed,
                "paused": self._paused,
                "requests_enabled": self._requests_enabled,
                "queue_depth": self._requests.qsize(),
                "submitted": self._submitted,
                "completed": self._completed,
                "failures": self._failures,
                "replaced": self._replaced,
                "dropped": self._dropped,
                "last_result_request_id": (
                    self._latest[0] if self._latest is not None else None
                ),
                "last_result_age_s": last_result_age_s,
                "last_result_input_age_s": (
                    max(
                        0.0,
                        time.monotonic() - (
                            self._latest[4] if len(self._latest) >= 5 else self._latest[2]
                        ),
                    )
                    if self._latest is not None
                    else None
                ),
                "last_submit_age_s": (
                    max(0.0, time.monotonic() - self._last_submit_at)
                    if self._last_submit_at is not None
                    else None
                ),
                "inference_in_flight": self._active or not self._requests.empty(),
                "last_latency_ms": self._last_latency_ms,
                "last_error": self._last_error,
            }
    def close(self, timeout_s=1.0):
        """Stop the worker and report whether its thread actually terminated.

        Inference cannot be safely interrupted inside a Python thread. A timeout
        therefore leaves the daemon worker to finish its current call and makes
        the incomplete shutdown visible to the caller.
        """
        if (
            isinstance(timeout_s, bool)
            or not isinstance(timeout_s, (int, float))
            or not math.isfinite(timeout_s)
            or timeout_s < 0
        ):
            raise ValueError("timeout_s must be a finite non-negative number")

        # Close the request gate and publish the stop event under the same
        # lock used by submit()/resume(). No caller can reopen the worker in
        # the gap between draining queued frames and signaling shutdown.
        with self._lock:
            if not self._closed:
                self._closed = True
                self._paused = True
                self._requests_enabled = False
                self._discard_queued_requests_locked()
                self._stop.set()
        if self._worker is threading.current_thread():
            return False
        if self._worker.is_alive():
            self._worker.join(timeout=float(timeout_s))
        stopped = not self._worker.is_alive()
        if not stopped:
            logging.getLogger(__name__).error(
                "Async sign detector thread did not stop within %.3f seconds; "
                "it will exit after the current inference returns",
                float(timeout_s),
            )
        return stopped
