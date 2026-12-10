"""Fair cooperative callback executor with bounded work per spin."""
from time import monotonic_ns


class Executor:
    def __init__(self, bus, *, error_handler=None):
        self.bus = bus
        self.error_handler = error_handler
        self._cursor = 0
        self.callbacks_dispatched = 0
        self.callback_errors = 0

    def spin_once(self, max_callbacks=64, *, max_duration_ns=None):
        if max_callbacks < 1:
            return 0
        if max_duration_ns is not None and max_duration_ns < 0:
            raise ValueError("max_duration_ns cannot be negative")
        subscriptions = self.bus.subscriptions()
        if not subscriptions:
            return 0
        start_time = monotonic_ns()
        count = len(subscriptions)
        start = self._cursor % count
        dispatched = 0
        for offset in range(count):
            if dispatched >= max_callbacks:
                break
            if max_duration_ns is not None and monotonic_ns() - start_time >= max_duration_ns:
                break
            sub = subscriptions[(start + offset) % count]
            try:
                if sub.dispatch_one():
                    dispatched += 1
                    self.callbacks_dispatched += 1
            except Exception as exc:
                self.callback_errors += 1
                if self.error_handler is not None:
                    self.error_handler(sub, exc)
        self._cursor = (start + 1) % count
        return dispatched
