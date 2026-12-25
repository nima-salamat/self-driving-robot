"""Fair cooperative dispatcher for topic callbacks and periodic timers."""
from time import monotonic_ns
import threading

from .timers import Timer


class Executor:
    def __init__(
        self, bus, *, error_handler=None, max_timers=128,
        action_registry=None, supervisor=None, metrics=None,
    ):
        if isinstance(max_timers, bool) or not isinstance(max_timers, int) or max_timers < 1:
            raise ValueError("max_timers must be a positive integer")
        self.bus = bus
        self.error_handler = error_handler
        self.metrics = metrics if metrics is not None else getattr(bus, "metrics", None)
        self.supervisor = supervisor
        if supervisor is not None and not callable(getattr(supervisor, "check_health", None)):
            raise TypeError("supervisor must provide check_health()")
        self.max_timers = max_timers
        self._cursor = 0
        self._timers = []
        self._action_registries = []
        self.closed = False
        if action_registry is not None:
            self.add_action_registry(action_registry)
        self.callbacks_dispatched = 0
        self.callback_errors = 0
        # The executor is cooperative and single-dispatch: prevent two caller
        # threads from concurrently running subscription callbacks or timers.
        self._spin_lock = threading.RLock()
        self._spinning = False
        self._ownership_lock = threading.Lock()
        self._dispatch_owner = None
        self._dispatch_thread_id = None
        self._callback_observer = None

    def claim_dispatch_owner(self, owner, *, callback_observer=None):
        """Reserve dispatch for one managed owner before its thread starts."""
        if owner is None:
            raise ValueError("dispatch owner is required")
        with self._ownership_lock:
            if self.closed:
                raise RuntimeError("Executor is closed")
            if self._dispatch_owner is not None and self._dispatch_owner is not owner:
                raise RuntimeError("Executor already has a managed dispatch owner")
            if self._dispatch_owner is owner:
                return False
            self._dispatch_owner = owner
            self._dispatch_thread_id = None
            self._callback_observer = callback_observer
            return True

    def bind_dispatch_thread(self, owner):
        """Bind the reserved owner to its dispatch thread."""
        with self._ownership_lock:
            if self._dispatch_owner is not owner:
                raise RuntimeError("dispatch owner reservation was lost")
            thread_id = threading.get_ident()
            if self._dispatch_thread_id not in (None, thread_id):
                raise RuntimeError("Executor is bound to another dispatch thread")
            self._dispatch_thread_id = thread_id

    def release_dispatch_owner(self, owner):
        with self._ownership_lock:
            if self._dispatch_owner is not owner:
                return False
            if self._dispatch_thread_id == threading.get_ident() and self._spinning:
                raise RuntimeError("cannot release dispatch ownership during a callback")
            self._dispatch_owner = None
            self._dispatch_thread_id = None
            self._callback_observer = None
            return True

    def add_action_registry(self, registry):
        if self.closed:
            raise RuntimeError("Executor is closed")
        if not callable(getattr(registry, "dispatch_one", None)):
            raise TypeError("Action registry must provide dispatch_one()")
        if registry not in self._action_registries:
            self._action_registries.append(registry)
        return registry

    def remove_action_registry(self, registry):
        if registry not in self._action_registries:
            return False
        self._action_registries.remove(registry)
        return True

    def close(self):
        with self._ownership_lock:
            if self._dispatch_owner is not None:
                raise RuntimeError("Stop the managed Executor runner before closing it")
            # Keep owner claims excluded until close is complete. Dispatch takes
            # this lock only for its ownership check, then serializes on spin.
            with self._spin_lock:
                if self.closed:
                    return
                for timer in tuple(self._timers):
                    timer.close()
                self._timers.clear()
                self._action_registries.clear()
                self.closed = True

    def add_timer(
        self, period_ns, callback, *, start_immediately=False,
        max_consecutive_failures=None, initially_enabled=True,
        _callback_gate=None,
    ):
        if self.closed:
            raise RuntimeError("Executor is closed")
        if not isinstance(initially_enabled, bool):
            raise TypeError("initially_enabled must be bool")
        self._timers = [item for item in self._timers if not item.closed]
        if len(self._timers) >= self.max_timers:
            raise RuntimeError("Maximum number of executor timers reached")
        timer = Timer(
            period_ns, callback, self.bus.clock,
            start_immediately=start_immediately,
            max_consecutive_failures=max_consecutive_failures,
            metrics=self.metrics,
            initially_enabled=initially_enabled,
            _callback_gate=_callback_gate,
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
        with self._ownership_lock:
            if (
                self._dispatch_owner is not None
                and self._dispatch_thread_id != threading.get_ident()
            ):
                raise RuntimeError(
                    "Executor dispatch is owned by its managed runner thread"
                )
        started_ns = monotonic_ns()
        if self.metrics is not None:
            self.metrics.try_increment("executor.spin_calls")
        try:
            with self._spin_lock:
                if self._spinning:
                    raise RuntimeError("Executor.spin_once cannot be re-entered")
                self._spinning = True
                try:
                    return self._spin_once_impl(
                        max_callbacks=max_callbacks, max_duration_ns=max_duration_ns
                    )
                finally:
                    self._spinning = False
        finally:
            if self.metrics is not None:
                self.metrics.try_observe_ns(
                    "executor.spin_duration_ns", monotonic_ns() - started_ns
                )

    def _spin_once_impl(self, max_callbacks=64, *, max_duration_ns=None):
        if self.closed:
            raise RuntimeError("Executor is closed")
        if isinstance(max_callbacks, bool) or not isinstance(max_callbacks, int) or max_callbacks < 1:
            raise ValueError("max_callbacks must be a positive integer")
        if max_duration_ns is not None and (
            isinstance(max_duration_ns, bool)
            or not isinstance(max_duration_ns, int)
            or max_duration_ns < 0
        ):
            raise ValueError("max_duration_ns must be a non-negative integer")
        # Health checks run on the deterministic executor thread; isolate each
        # source so one faulty diagnostics hook cannot stop callback dispatch.
        missed_publishers = ()
        lost_publishers = ()
        try:
            missed_publishers = self.bus.check_deadlines()
        except Exception as exc:
            self._report_error(self.bus, exc)
        try:
            lost_publishers = self.bus.check_liveliness()
        except Exception as exc:
            self._report_error(self.bus, exc)

        journal = getattr(self.bus, "journal", None)
        if journal is not None:
            for event in missed_publishers:
                try:
                    journal.record(
                        "publisher_deadline_missed",
                        timestamp_ns=event["timestamp_ns"],
                        topic=event["topic"],
                        details={
                            "missed_intervals": event["missed_intervals"],
                            "total_misses": event["count"],
                        },
                    )
                except Exception:
                    pass
            for event in lost_publishers:
                try:
                    journal.record(
                        "publisher_liveliness_lost",
                        topic=event["topic"],
                        details={"lost_count": event["count"]},
                    )
                except Exception:
                    pass
        if self.supervisor is not None:
            try:
                self.supervisor.check_health()
            except Exception as exc:
                self._report_error(self.supervisor, exc)

        subscriptions = self.bus.subscriptions()
        self._timers = [timer for timer in self._timers if not timer.closed]
        tasks = [*self._timers, *subscriptions, *self._action_registries]
        if not tasks:
            return 0

        started = monotonic_ns()
        count = len(tasks)
        next_cursor = self._cursor % count
        dispatched = 0
        idle_tasks = 0
        one_shot_done = set()
        # Subscriptions may drain multiple queued samples in one spin. Timers
        # and action registries remain one-step-per-spin to preserve cooperative
        # cancellation and bounded action advancement.
        # Visit tasks round-robin until every task is observed idle in a full
        # pass or the caller's callback/time budget is exhausted. A subscription
        # can therefore drain multiple queued samples in one spin without
        # starving timers, other subscriptions, or action registries.
        while not self.closed and dispatched < max_callbacks and idle_tasks < count:
            if max_duration_ns is not None and monotonic_ns() - started >= max_duration_ns:
                break
            task_index = next_cursor
            next_cursor = (task_index + 1) % count
            task = tasks[task_index]
            one_shot = isinstance(task, Timer) or task in self._action_registries
            if one_shot and task_index in one_shot_done:
                did_dispatch = False
            else:
                try:
                    observer = self._callback_observer
                    observes_callback = observer is not None and self._task_has_callback(task)
                    if observes_callback:
                        try:
                            observer(True)
                        except Exception:
                            pass
                    try:
                        if isinstance(task, Timer):
                            errors_before = task.callback_errors
                            did_dispatch = task.dispatch_if_due()
                            if task.callback_errors > errors_before:
                                self._report_error(task, RuntimeError(task.last_error))
                        else:
                            did_dispatch = task.dispatch_one()
                    finally:
                        if observes_callback:
                            try:
                                observer(False)
                            except Exception:
                                pass
                except Exception as exc:
                    if one_shot:
                        one_shot_done.add(task_index)
                    self._report_error(task, exc)
                    dispatched += 1
                    self.callbacks_dispatched += 1
                    if self.metrics is not None:
                        self.metrics.try_increment("executor.callbacks_dispatched")
                    idle_tasks = 0
                    continue
                if one_shot:
                    one_shot_done.add(task_index)

            if did_dispatch:
                dispatched += 1
                self.callbacks_dispatched += 1
                if self.metrics is not None:
                    self.metrics.try_increment("executor.callbacks_dispatched")
                idle_tasks = 0
            else:
                idle_tasks += 1

        self._cursor = next_cursor
        return dispatched

    def _task_has_callback(self, task):
        if isinstance(task, Timer):
            return (
                task.enabled and not task.closed
                and self.bus.clock.now_ns() >= task.next_due_ns
            )
        active_goals = getattr(task, "active_goals", None)
        if callable(active_goals):
            try:
                return bool(active_goals())
            except Exception:
                return False
        queue = getattr(task, "_queue", None)
        lock = getattr(task, "_lock", None)
        if queue is not None:
            if lock is None:
                return bool(queue)
            with lock:
                return bool(queue)
        return True

    def _report_error(self, task, error):
        self.callback_errors += 1
        if self.metrics is not None:
            self.metrics.try_increment("executor.callback_errors")
        if self.error_handler is not None:
            try:
                self.error_handler(task, error)
            except Exception:
                # Diagnostics must never take down the dispatcher.
                pass
