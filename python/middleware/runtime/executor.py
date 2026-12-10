"""Fair cooperative dispatcher for topic callbacks and periodic timers."""
from time import monotonic_ns

from .timers import Timer


class Executor:
    def __init__(self, bus, *, error_handler=None, max_timers=128):
        if isinstance(max_timers, bool) or not isinstance(max_timers, int) or max_timers < 1:
            raise ValueError("max_timers must be a positive integer")
        self.bus = bus
        self.error_handler = error_handler
        self.max_timers = max_timers
        self._cursor = 0
        self._timers = []
        self.callbacks_dispatched = 0
        self.callback_errors = 0

    def add_timer(
        self, period_ns, callback, *, start_immediately=False,
        max_consecutive_failures=None,
    ):
        self._timers = [item for item in self._timers if not item.closed]
        if len(self._timers) >= self.max_timers:
            raise RuntimeError("Maximum number of executor timers reached")
        timer = Timer(
            period_ns, callback, self.bus.clock,
            start_immediately=start_immediately,
            max_consecutive_failures=max_consecutive_failures,
        )
        self._timers.append(timer)
        return timer

    def remove_timer(self, timer):
        if timer not in self._timers:
            return False
        self._timers.remove(timer)
        timer.close()
        return True

    def spin_once(self, max_callbacks=64, *, max_duration_ns=None):
        if isinstance(max_callbacks, bool) or not isinstance(max_callbacks, int) or max_callbacks < 1:
            raise ValueError("max_callbacks must be a positive integer")
        if max_duration_ns is not None and (
            isinstance(max_duration_ns, bool)
            or not isinstance(max_duration_ns, int)
            or max_duration_ns < 0
        ):
            raise ValueError("max_duration_ns must be a non-negative integer")
        subscriptions = self.bus.subscriptions()
        self._timers = [timer for timer in self._timers if not timer.closed]
        tasks = [*self._timers, *subscriptions]
        if not tasks:
            return 0
        started = monotonic_ns()
        count = len(tasks)
        start = self._cursor % count
        dispatched = 0
        next_cursor = (start + 1) % count
        for offset in range(count):
            if dispatched >= max_callbacks:
                break
            if max_duration_ns is not None and monotonic_ns() - started >= max_duration_ns:
                break
            task_index = (start + offset) % count
            task = tasks[task_index]
            try:
                if isinstance(task, Timer):
                    errors_before = task.callback_errors
                    did_dispatch = task.dispatch_if_due()
                    if task.callback_errors > errors_before:
                        self.callback_errors += 1
                        if self.error_handler is not None:
                            try:
                                self.error_handler(task, RuntimeError(task.last_error))
                            except Exception:
                                pass
                else:
                    did_dispatch = task.dispatch_one()
            except Exception as exc:
                self.callback_errors += 1
                dispatched += 1
                self.callbacks_dispatched += 1
                next_cursor = (task_index + 1) % count
                if self.error_handler is not None:
                    try:
                        self.error_handler(task, exc)
                    except Exception:
                        # Diagnostics must never take down the dispatcher.
                        pass
                continue
            if did_dispatch:
                dispatched += 1
                self.callbacks_dispatched += 1
                next_cursor = (task_index + 1) % count
        self._cursor = next_cursor
        return dispatched
