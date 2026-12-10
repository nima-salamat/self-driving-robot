"""Deterministic callback dispatcher; no background threads are created."""
class Executor:
    def __init__(self, bus):
        self.bus = bus
        self._cursor = 0

    def spin_once(self, max_callbacks=64):
        if max_callbacks < 1:
            return 0
        subscriptions = self.bus.subscriptions()
        if not subscriptions:
            return 0
        dispatched = 0
        count = len(subscriptions)
        start = self._cursor % count
        for offset in range(count):
            if dispatched >= max_callbacks:
                break
            subscription = subscriptions[(start + offset) % count]
            if subscription.dispatch_one():
                dispatched += 1
        self._cursor = (start + 1) % count
        return dispatched
