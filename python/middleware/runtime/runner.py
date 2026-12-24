"""Single-owner managed thread for the cooperative middleware Executor."""
import threading
import time


class ExecutorRunner:
    """Continuously dispatch one Executor with bounded idle polling.

    Work is still cooperative: callback and timer budgets are checked between
    invocations and cannot interrupt a callback that is already blocking.
    """

    def __init__(
        self, executor, *, idle_wait_s=0.01, max_callbacks=64,
        max_duration_ns=5_000_000, shutdown_timeout_s=1.0, clock=None,
        wakeup_mode="polling",
    ):
        if not callable(getattr(executor, "spin_once", None)):
            raise TypeError("executor must provide spin_once()")
        if isinstance(idle_wait_s, bool) or not isinstance(idle_wait_s, (int, float)) or not 0.001 <= idle_wait_s <= 1.0:
            raise ValueError("idle_wait_s must be between 0.001 and 1 second")
        if isinstance(max_callbacks, bool) or not isinstance(max_callbacks, int) or max_callbacks < 1:
            raise ValueError("max_callbacks must be a positive integer")
        if isinstance(max_duration_ns, bool) or not isinstance(max_duration_ns, int) or max_duration_ns < 0:
            raise ValueError("max_duration_ns must be a non-negative integer")
        if isinstance(shutdown_timeout_s, bool) or not isinstance(shutdown_timeout_s, (int, float)) or shutdown_timeout_s <= 0:
            raise ValueError("shutdown_timeout_s must be positive")
        if wakeup_mode not in ("polling", "event-wakeup"):
            raise ValueError("wakeup_mode must be 'polling' or 'event-wakeup'")
        self.executor = executor
        self.idle_wait_s = float(idle_wait_s)
        self.wakeup_mode = wakeup_mode
        self._listener_registered = False
        self.max_callbacks = max_callbacks
        self.max_duration_ns = max_duration_ns
        self.shutdown_timeout_s = float(shutdown_timeout_s)
        self.clock = clock if clock is not None else executor.bus.clock
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._started_event = threading.Event()
        self._thread = None
        self._running = False
        self._callback_executing = False
        self._dispatch_count = 0
        self._dispatch_errors = 0
        self._callback_count = 0
        self._last_dispatch_at_ns = None
        self._last_callback_at_ns = None
        self._last_error = None
        self._shutdown_timed_out = False
        self._last_idle_duration_ns = 0
        self._shutdown_errors = []

    def _register_ready_listener(self):
        if self.wakeup_mode != "event-wakeup" or self._listener_registered:
            return
        add_listener = getattr(self.executor.bus, "add_ready_listener", None)
        if callable(add_listener):
            add_listener(self.wake)
            self._listener_registered = True

    def _unregister_ready_listener(self):
        if not self._listener_registered:
            return
        remove_listener = getattr(self.executor.bus, "remove_ready_listener", None)
        if callable(remove_listener):
            remove_listener(self.wake)
        self._listener_registered = False

    def start(self):
        self._register_ready_listener()
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                if self._stop_event.is_set():
                    raise RuntimeError("Executor runner is stopping")
                return False
            self.executor.claim_dispatch_owner(
                self, callback_observer=self._on_callback_state
            )
            self._last_executor_callback_count = self.executor.callbacks_dispatched
            self._stop_event.clear()
            self._wake_event.clear()
            self._started_event.clear()
            self._shutdown_timed_out = False
            self._thread = threading.Thread(
                target=self._run,
                name="middleware-executor",
                daemon=False,
            )
            try:
                self._thread.start()
            except Exception:
                self.executor.release_dispatch_owner(self)
                self._thread = None
                self._unregister_ready_listener()
                raise
        if not self._started_event.wait(1.0):
            self.stop()
            raise RuntimeError("Executor runner thread did not start")
        if not self.snapshot()["running"]:
            self.stop()
            raise RuntimeError("Executor runner exited during startup")
        return True

    def _run(self):
        try:
            self.executor.bind_dispatch_thread(self)
            with self._lock:
                self._running = True
            self._started_event.set()
            while not self._stop_event.is_set():
                before_errors = self.executor.callback_errors
                dispatched = 0
                try:
                    dispatched = self.executor.spin_once(
                        max_callbacks=self.max_callbacks,
                        max_duration_ns=self.max_duration_ns,
                    )
                    callback_total = self.executor.callbacks_dispatched
                    with self._lock:
                        self._dispatch_count += 1
                        self._last_dispatch_at_ns = self.clock.now_ns()
                        self._callback_count += max(
                            0, callback_total - self._last_executor_callback_count
                        )
                        self._last_executor_callback_count = callback_total
                    if self.executor.metrics is not None:
                        self.executor.metrics.try_increment("executor_runner.dispatches")
                    error_delta = max(0, self.executor.callback_errors - before_errors)
                    if error_delta:
                        with self._lock:
                            self._dispatch_errors += error_delta
                            self._last_error = f"Executor reported {error_delta} callback error(s)"[:512]
                        if self.executor.metrics is not None:
                            self.executor.metrics.try_increment(
                                "executor_runner.dispatch_errors", error_delta
                            )
                except Exception as exc:
                    with self._lock:
                        self._dispatch_errors += 1
                        self._last_error = self._format_error("", exc)
                    if self.executor.metrics is not None:
                        self.executor.metrics.try_increment("executor_runner.dispatch_errors")
                if dispatched == 0 and not self._stop_event.is_set():
                    idle_started = time.monotonic_ns()
                    self._wake_event.wait(self.idle_wait_s)
                    self._wake_event.clear()
                    idle_duration = time.monotonic_ns() - idle_started
                    with self._lock:
                        self._last_idle_duration_ns = idle_duration
                    if self.executor.metrics is not None:
                        self.executor.metrics.try_observe_ns(
                            "executor_runner.idle_duration_ns",
                            idle_duration,
                        )
        except Exception as exc:
            with self._lock:
                self._dispatch_errors += 1
                self._last_error = self._format_error("runner failure: ", exc)
            if self.executor.metrics is not None:
                self.executor.metrics.try_increment("executor_runner.dispatch_errors")
        finally:
            with self._lock:
                self._callback_executing = False
                self._running = False
            self._unregister_ready_listener()
            try:
                self.executor.release_dispatch_owner(self)
            except Exception as exc:
                with self._lock:
                    self._shutdown_errors.append(
                        f"dispatch owner release: {type(exc).__name__}: {exc}"
                    )
            self._started_event.set()

    def _on_callback_state(self, executing):
        with self._lock:
            self._callback_executing = bool(executing)
            if executing:
                self._last_callback_at_ns = self.clock.now_ns()

    @staticmethod
    def _format_error(prefix, error):
        return f"{prefix}{type(error).__name__}: {error}"[:512]

    def wake(self):
        """End the current idle wait after external work is submitted."""
        self._wake_event.set()

    def stop(self, timeout_s=None):
        thread = self._thread
        if thread is None or not thread.is_alive():
            self._unregister_ready_listener()
            return ()
        self._stop_event.set()
        self._wake_event.set()
        if threading.current_thread() is thread:
            message = "Executor runner cannot join its own dispatch thread"
            with self._lock:
                if message not in self._shutdown_errors:
                    self._shutdown_errors.append(message)
            if self.executor.metrics is not None:
                self.executor.metrics.try_increment("executor_runner.shutdown_timeouts")
            return (message,)
        timeout = self.shutdown_timeout_s if timeout_s is None else float(timeout_s)
        thread.join(max(0.0, timeout))
        if thread.is_alive():
            message = "Executor runner shutdown timed out; a callback may be blocked"
            with self._lock:
                self._shutdown_timed_out = True
                if message not in self._shutdown_errors:
                    self._shutdown_errors.append(message)
            if self.executor.metrics is not None:
                self.executor.metrics.try_increment("executor_runner.shutdown_timeouts")
            return (message,)
        return tuple(self._shutdown_errors)

    def snapshot(self):
        with self._lock:
            thread = self._thread
            return {
                "running": self._running,
                "thread_alive": bool(thread is not None and thread.is_alive()),
                "callback_executing": self._callback_executing,
                "dispatch_count": self._dispatch_count,
                "callback_count": self._callback_count,
                "dispatch_errors": self._dispatch_errors,
                "last_dispatch_at_ns": self._last_dispatch_at_ns,
                "last_callback_at_ns": self._last_callback_at_ns,
                "last_error": self._last_error,
                "shutdown_timed_out": self._shutdown_timed_out,
                "last_idle_duration_ns": self._last_idle_duration_ns,
                "shutdown_errors": tuple(self._shutdown_errors),
                "idle_wait_s": self.idle_wait_s,
                "wakeup_mode": self.wakeup_mode,
                "max_callbacks": self.max_callbacks,
                "max_duration_ns": self.max_duration_ns,
            }
