"""Bounded latest-frame handoff and managed worker lifecycle primitives."""
import math
import threading
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class MailboxPutResult:
    accepted: bool
    replaced: object = None


class LatestFrameMailbox:
    """A one-slot mailbox for replaceable sensor samples, never reliable commands."""

    _EMPTY = object()

    def __init__(self):
        self._condition = threading.Condition()
        self._item = self._EMPTY
        self._closed = False
        self._wake_pending = False
        self._accepted = 0
        self._replaced = 0
        self._taken = 0
        self._cleared = 0
        self._rejected_closed = 0

    def put(self, item):
        if item is None:
            raise ValueError("mailbox items cannot be None")
        with self._condition:
            if self._closed:
                self._rejected_closed += 1
                return MailboxPutResult(False, None)
            replaced = None
            if self._item is not self._EMPTY:
                replaced = self._item
                self._replaced += 1
            self._item = item
            self._accepted += 1
            self._condition.notify()
            return MailboxPutResult(True, replaced)

    def take(self, timeout=None):
        """Return the newest item, or None after timeout, wake, or close."""
        if timeout is not None:
            if (
                isinstance(timeout, bool)
                or not isinstance(timeout, (int, float))
                or not math.isfinite(float(timeout))
                or timeout < 0
            ):
                raise ValueError("timeout must be a finite non-negative number or None")
            deadline = time.monotonic() + float(timeout)
        else:
            deadline = None

        with self._condition:
            if self._wake_pending:
                self._wake_pending = False
                return None
            while self._item is self._EMPTY and not self._closed:
                if self._wake_pending:
                    self._wake_pending = False
                    return None
                if deadline is None:
                    self._condition.wait()
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._condition.wait(remaining)

            if self._item is self._EMPTY:
                return None
            item = self._item
            self._item = self._EMPTY
            self._taken += 1
            return item

    def clear(self):
        with self._condition:
            if self._item is self._EMPTY:
                return None
            item = self._item
            self._item = self._EMPTY
            self._cleared += 1
            self._condition.notify_all()
            return item

    def wake(self):
        """Wake a consumer even if it enters take() immediately after this call."""
        with self._condition:
            self._wake_pending = True
            self._condition.notify_all()

    def close(self):
        with self._condition:
            self._closed = True
            item = None
            if self._item is not self._EMPTY:
                item = self._item
                self._item = self._EMPTY
                self._cleared += 1
            self._condition.notify_all()
            return item

    def reopen(self):
        with self._condition:
            self._closed = False
            self._wake_pending = False
            self._condition.notify_all()

    def snapshot(self):
        with self._condition:
            return {
                "capacity": 1,
                "pending": 0 if self._item is self._EMPTY else 1,
                "closed": self._closed,
                "accepted": self._accepted,
                "replaced": self._replaced,
                "taken": self._taken,
                "cleared": self._cleared,
                "rejected_closed": self._rejected_closed,
            }


class WorkerManager:
    """Own one cooperative worker thread with bounded, observable shutdown.

    The target receives a stop Event and must return cooperatively. A blocked
    target cannot be forcibly interrupted; timeout is reported and a second
    worker is not started while the old thread is still alive.
    """

    def __init__(
        self,
        target,
        *,
        name="middleware-worker",
        wake=None,
        shutdown_timeout_s=0.5,
        daemon=True,
    ):
        if not callable(target):
            raise TypeError("target must be callable")
        if not isinstance(name, str) or not name:
            raise ValueError("name must be a non-empty string")
        if wake is not None and not callable(wake):
            raise TypeError("wake must be callable or None")
        if (
            isinstance(shutdown_timeout_s, bool)
            or not isinstance(shutdown_timeout_s, (int, float))
            or not math.isfinite(float(shutdown_timeout_s))
            or shutdown_timeout_s <= 0
        ):
            raise ValueError("shutdown_timeout_s must be finite and positive")
        if not isinstance(daemon, bool):
            raise TypeError("daemon must be a boolean")

        self.target = target
        self.name = name
        self.wake_callback = wake
        self.shutdown_timeout_s = float(shutdown_timeout_s)
        self.daemon = daemon
        self._lock = threading.RLock()
        self._thread = None
        self._stop_event = None
        self._starts = 0
        self._shutdown_timeouts = 0
        self._last_error = None
        self._last_started_at_ns = None
        self._last_stopped_at_ns = None
        self._last_shutdown_error = None

    @property
    def thread(self):
        with self._lock:
            return self._thread

    def _run(self, stop_event):
        try:
            self.target(stop_event)
        except Exception as exc:
            with self._lock:
                self._last_error = f"{type(exc).__name__}: {exc}"[:512]
        finally:
            with self._lock:
                self._last_stopped_at_ns = time.monotonic_ns()

    def start(self):
        with self._lock:
            current = self._thread
            if current is not None and current.is_alive():
                if self._stop_event is not None and self._stop_event.is_set():
                    raise RuntimeError(
                        f"worker {self.name!r} is still stopping; refusing a second thread"
                    )
                return False

            stop_event = threading.Event()
            thread = threading.Thread(
                target=self._run,
                args=(stop_event,),
                name=self.name,
                daemon=self.daemon,
            )
            self._thread = thread
            self._stop_event = stop_event
            self._last_error = None
            self._last_shutdown_error = None
            try:
                thread.start()
            except Exception:
                self._thread = None
                self._stop_event = None
                raise
            self._starts += 1
            self._last_started_at_ns = time.monotonic_ns()
            return True

    def stop(self, timeout_s=None):
        if timeout_s is None:
            timeout = self.shutdown_timeout_s
        else:
            if (
                isinstance(timeout_s, bool)
                or not isinstance(timeout_s, (int, float))
                or not math.isfinite(float(timeout_s))
                or timeout_s <= 0
            ):
                raise ValueError("timeout_s must be finite and positive")
            timeout = float(timeout_s)

        with self._lock:
            thread = self._thread
            stop_event = self._stop_event
            if thread is None or not thread.is_alive():
                return ()
            stop_event.set()

        errors = []
        if self.wake_callback is not None:
            try:
                self.wake_callback()
            except Exception as exc:
                errors.append(f"worker wake: {type(exc).__name__}: {exc}"[:512])

        if threading.current_thread() is thread:
            errors.append("worker cannot join its own thread")
            with self._lock:
                self._last_shutdown_error = errors[-1]
            return tuple(errors)

        thread.join(timeout)
        if thread.is_alive():
            message = (
                f"worker {self.name!r} shutdown timed out; its callback may be blocked"
            )
            with self._lock:
                self._shutdown_timeouts += 1
                self._last_shutdown_error = message
            errors.append(message)
        else:
            with self._lock:
                self._last_shutdown_error = errors[-1] if errors else None
        return tuple(errors)

    def snapshot(self):
        with self._lock:
            thread = self._thread
            alive = bool(thread is not None and thread.is_alive())
            stopping = bool(
                alive and self._stop_event is not None and self._stop_event.is_set()
            )
            return {
                "name": self.name,
                "state": "stopping" if stopping else "running" if alive else "stopped",
                "thread_alive": alive,
                "stop_requested": stopping,
                "starts": self._starts,
                "shutdown_timeouts": self._shutdown_timeouts,
                "last_error": self._last_error,
                "last_shutdown_error": self._last_shutdown_error,
                "last_started_at_ns": self._last_started_at_ns,
                "last_stopped_at_ns": self._last_stopped_at_ns,
            }
