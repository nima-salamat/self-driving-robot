"""Admission gate and quiescence barrier for lifecycle-owned callbacks."""
import math
import threading
import time


class CallbackQuiescenceTimeout(TimeoutError):
    """Raised when callbacks do not leave before the lifecycle deadline."""

    def __init__(self, timeout_s, active_callbacks):
        self.timeout_s = float(timeout_s)
        self.active_callbacks = int(active_callbacks)
        super().__init__(
            "callback quiescence timed out after "
            f"{self.timeout_s:g}s with {self.active_callbacks} callback(s) still active"
        )


class CallbackGate:
    """Atomically admits callbacks and tracks their execution by thread.

    A Node closes this gate before disabling endpoints. Callbacks that entered
    before the close are counted until their finally blocks leave; later
    dispatch attempts are rejected. The gate starts closed and may only reopen
    after the previous generation has fully quiesced.
    """

    def __init__(self):
        self._condition = threading.Condition(threading.RLock())
        self._accepting = False
        self._in_flight = 0
        self._active_by_thread = {}

    @property
    def accepting(self):
        with self._condition:
            return self._accepting

    @property
    def in_flight(self):
        with self._condition:
            return self._in_flight

    def enter(self):
        """Admit one callback, or return False once lifecycle close begins."""
        thread_id = threading.get_ident()
        with self._condition:
            if not self._accepting:
                return False
            self._in_flight += 1
            self._active_by_thread[thread_id] = (
                self._active_by_thread.get(thread_id, 0) + 1
            )
            return True

    def leave(self):
        """Release one admission on the same thread that acquired it."""
        thread_id = threading.get_ident()
        with self._condition:
            count = self._active_by_thread.get(thread_id, 0)
            if count < 1 or self._in_flight < 1:
                raise RuntimeError("callback gate leave without a matching enter")
            if count == 1:
                del self._active_by_thread[thread_id]
            else:
                self._active_by_thread[thread_id] = count - 1
            self._in_flight -= 1
            if self._in_flight == 0:
                self._condition.notify_all()

    def close(self):
        """Stop admitting callbacks without interrupting admitted work."""
        with self._condition:
            self._accepting = False
            self._condition.notify_all()

    def open(self):
        """Start a new callback generation after the previous one is idle."""
        with self._condition:
            if self._in_flight:
                raise RuntimeError(
                    "cannot reopen callback gate while callbacks are still active"
                )
            self._accepting = True
            self._condition.notify_all()

    def active_on_current_thread(self):
        """Return whether the caller currently owns an admitted callback."""
        thread_id = threading.get_ident()
        with self._condition:
            return self._active_by_thread.get(thread_id, 0) > 0

    def ensure_not_in_callback(self):
        """Reject synchronous lifecycle transitions from this Node's callback."""
        if self.active_on_current_thread():
            raise RuntimeError(
                "Node lifecycle transitions cannot run inside the Node's "
                "subscription or timer callback; request the transition "
                "from another thread"
            )

    def wait_for_idle(self, timeout_s):
        """Wait for admitted callbacks, raising rather than cleaning up on timeout."""
        try:
            timeout = float(timeout_s)
        except (OverflowError, TypeError, ValueError):
            timeout = math.nan
        if (
            isinstance(timeout_s, bool)
            or not isinstance(timeout_s, (int, float))
            or not math.isfinite(timeout)
            or timeout < 0
        ):
            raise ValueError("timeout_s must be a finite non-negative number")
        deadline = time.monotonic() + timeout
        with self._condition:
            while self._in_flight:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise CallbackQuiescenceTimeout(timeout_s, self._in_flight)
                self._condition.wait(remaining)
        return True
