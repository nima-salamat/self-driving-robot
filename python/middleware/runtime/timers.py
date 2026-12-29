"""Drift-aware cooperative timers with missed-tick coalescing."""
from dataclasses import dataclass
import time


@dataclass(frozen=True)
class TimerEvent:
    scheduled_ns: int
    actual_ns: int
    missed_periods: int


class Timer:
    def __init__(
        self, period_ns, callback, clock, *,
        start_immediately=False, max_consecutive_failures=None, metrics=None,
        initially_enabled=True, _callback_gate=None,
    ):
        if isinstance(period_ns, bool) or not isinstance(period_ns, int) or period_ns < 1:
            raise ValueError("period_ns must be a positive integer")
        if not callable(callback):
            raise TypeError("timer callback must be callable")
        if not isinstance(start_immediately, bool):
            raise TypeError("start_immediately must be bool")
        if not isinstance(initially_enabled, bool):
            raise TypeError("initially_enabled must be bool")
        if not callable(getattr(clock, "now_ns", None)):
            raise TypeError("clock must provide now_ns()")
        if max_consecutive_failures is not None and (
            isinstance(max_consecutive_failures, bool)
            or not isinstance(max_consecutive_failures, int)
            or max_consecutive_failures < 1
        ):
            raise ValueError("max_consecutive_failures must be a positive integer")
        self.period_ns = period_ns
        self.callback = callback
        self.clock = clock
        self.metrics = metrics
        self.max_consecutive_failures = max_consecutive_failures
        now = clock.now_ns()
        self._start_immediately = bool(start_immediately)
        self.next_due_ns = now if self._start_immediately else now + period_ns
        self._enabled = initially_enabled
        self.closed = False
        self.fired = 0
        self.missed_periods = 0
        self.callback_errors = 0
        self.consecutive_failures = 0
        self.last_error = None
        self.last_duration_ns = 0
        self._callback_gate = _callback_gate

    @property
    def enabled(self):
        return self._enabled

    def _set_enabled(self, enabled):
        if not isinstance(enabled, bool):
            raise TypeError("timer enabled state must be bool")
        if self.closed and enabled:
            raise RuntimeError("A closed timer cannot be reactivated")
        if enabled and not self._enabled:
            now = self.clock.now_ns()
            self.next_due_ns = now if self._start_immediately else now + self.period_ns
            self.consecutive_failures = 0
            self.last_error = None
        self._enabled = enabled

    def dispatch_if_due(self):
        gate = self._callback_gate
        if gate is not None and not gate.enter():
            return False
        try:
            return self._dispatch_if_due_admitted()
        finally:
            if gate is not None:
                gate.leave()

    def _dispatch_if_due_admitted(self):
        if not self._enabled or self.closed:
            return False
        now = self.clock.now_ns()
        if now < self.next_due_ns:
            return False
        scheduled = self.next_due_ns
        missed = (now - scheduled) // self.period_ns
        self.next_due_ns = scheduled + (missed + 1) * self.period_ns
        event = TimerEvent(scheduled, now, int(missed))
        started = time.monotonic_ns()
        succeeded = False
        try:
            self.callback(event)
        except Exception as exc:
            self.callback_errors += 1
            self.consecutive_failures += 1
            self.last_error = f"{type(exc).__name__}: {exc}"
            if (
                self.max_consecutive_failures is not None
                and self.consecutive_failures >= self.max_consecutive_failures
            ):
                self._enabled = False
        else:
            succeeded = True
            self.fired += 1
            self.consecutive_failures = 0
            self.last_error = None
        finally:
            self.missed_periods += int(missed)
            self.last_duration_ns = time.monotonic_ns() - started
            if self.metrics is not None:
                self.metrics.try_observe_ns("timer.callback_duration_ns", self.last_duration_ns)
                if missed:
                    self.metrics.try_increment("timer.missed_periods", int(missed))
                if not succeeded:
                    self.metrics.try_increment("timer.callback_errors")
                else:
                    self.metrics.try_increment("timer.callbacks_fired")
        return True

    def close(self):
        self._enabled = False
        self.closed = True
