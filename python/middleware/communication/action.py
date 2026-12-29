"""Cooperative, cancellable actions without hidden worker threads."""
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
import inspect
import threading

from ..core.clock import SystemClock
from ..core.names import validate_endpoint_name


class ActionStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELED = "canceled"
    EXPIRED = "expired"


@dataclass
class ActionContext:
    goal_id: int
    clock: object
    deadline_ns: int | None
    feedback_type: type
    _cancel_event: object = field(default_factory=threading.Event, repr=False)
    _feedback: object = field(default_factory=lambda: deque(maxlen=32))
    _feedback_lock: object = field(default_factory=threading.Lock, repr=False)
    feedback_dropped: int = 0

    @property
    def cancel_requested(self):
        return self._cancel_event.is_set()

    def request_cancel(self):
        self._cancel_event.set()

    def publish_feedback(self, feedback):
        if not isinstance(feedback, self.feedback_type):
            raise TypeError(f"Action feedback must be {self.feedback_type.__name__}")
        with self._feedback_lock:
            if len(self._feedback) == self._feedback.maxlen:
                self.feedback_dropped += 1
            self._feedback.append(feedback)

    def is_expired(self):
        return self.deadline_ns is not None and self.clock.now_ns() >= self.deadline_ns


@dataclass
class ActionHandle:
    goal_id: int
    status: ActionStatus
    context: ActionContext
    action_name: str = ""
    result: object = None
    error: str | None = None
    _runner: object = None
    _lock: object = field(default_factory=threading.RLock, repr=False)
    # Generator advancement and close() must never execute concurrently.
    _runner_lock: object = field(default_factory=threading.RLock, repr=False)
    _callback_gate: object = field(default=None, repr=False)

    def cancel(self):
        with self._lock:
            if self.status in (ActionStatus.PENDING, ActionStatus.RUNNING):
                self.context.request_cancel()
                return True
            return False

    def take_feedback(self):
        with self.context._feedback_lock:
            items = tuple(self.context._feedback)
            self.context._feedback.clear()
            return items


class ActionRegistry:
    """Thread-safe goal registry with cooperative, single-threaded action steps.

    Submission/cancellation may come from application or dashboard threads.
    Generator code is only advanced by spin_once(); each goal serializes its
    own next()/close() operations so cancellation cannot close an executing
    generator or skip its cleanup/finally block.
    """

    def __init__(
        self, clock=None, *, max_active_goals=32, history_limit=256, metrics=None
    ):
        for name, value in (
            ("max_active_goals", max_active_goals),
            ("history_limit", history_limit),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        self.clock = clock if clock is not None else SystemClock()
        self.metrics = metrics
        if not callable(getattr(self.clock, "now_ns", None)):
            raise TypeError("clock must provide now_ns()")
        self.max_active_goals = max_active_goals
        self.history_limit = history_limit
        self._servers = {}
        self._server_callback_gates = {}
        self._goals = {}
        self._next_goal_id = 1
        self._cursor = 0
        self._lock = threading.RLock()
        self._spin_lock = threading.RLock()
        self._spinning = False

    def register(
        self, name, goal_type, feedback_type, result_type, handler, *,
        enabled=True, callback_gate=None,
    ):
        validate_endpoint_name(name, kind="action")
        if not all(isinstance(t, type) for t in (goal_type, feedback_type, result_type)):
            raise TypeError("Action goal, feedback and result contracts must be types")
        if not callable(handler) or not inspect.isgeneratorfunction(handler):
            raise TypeError("Action handler must be a generator function; blocking handlers are not supported")
        if not isinstance(enabled, bool):
            raise TypeError("enabled must be bool")
        if callback_gate is not None and not all(
            callable(getattr(callback_gate, method, None))
            for method in ("enter", "leave", "ensure_not_in_callback")
        ):
            raise TypeError("callback_gate must provide enter(), leave() and ensure_not_in_callback()")
        with self._lock:
            if name in self._servers:
                raise ValueError(f"Action already registered: {name}")
            self._servers[name] = (goal_type, feedback_type, result_type, handler, enabled)
            if callback_gate is not None:
                self._server_callback_gates[name] = callback_gate

    def _set_enabled(self, name, enabled):
        if not isinstance(enabled, bool):
            raise TypeError("enabled must be bool")
        with self._lock:
            try:
                goal_type, feedback_type, result_type, handler, _ = self._servers[name]
            except KeyError:
                raise LookupError(f"Action unavailable: {name}") from None
            callback_gate = self._server_callback_gates.get(name)
            if callback_gate is not None:
                callback_gate.ensure_not_in_callback()
            self._servers[name] = (goal_type, feedback_type, result_type, handler, enabled)
            affected = (
                tuple(
                    handle for handle in self._goals.values()
                    if handle.action_name == name
                    and self._is_active(handle)
                )
                if not enabled else ()
            )
        self._cancel_handles(affected, wait=(callback_gate is None))

    def unregister(self, name):
        with self._lock:
            callback_gate = self._server_callback_gates.get(name)
            if callback_gate is not None:
                callback_gate.ensure_not_in_callback()
            self._servers.pop(name, None)
            self._server_callback_gates.pop(name, None)
            affected = tuple(
                handle for handle in self._goals.values()
                if handle.action_name == name and self._is_active(handle)
            )
        self._cancel_handles(affected)

    def _cancel_handles(self, handles, *, wait=True):
        """Request cancellation and safely close goals when their runner is idle.

        Node-owned actions use non-blocking cancellation here: an executing
        generator is already inside its Node gate and will observe cancellation
        at the next yield boundary. The Node then waits on its common quiescence
        barrier before releasing any resource. Standalone registries preserve
        the original synchronous drain behavior.
        """
        for handle in handles:
            if handle.cancel():
                self._terminate_if_requested(handle, blocking=wait)

    @staticmethod
    def _is_active(handle):
        with handle._lock:
            return handle.status in (ActionStatus.PENDING, ActionStatus.RUNNING)

    def submit(self, name, goal, *, timeout_ns=None):
        with self._lock:
            try:
                goal_type, feedback_type, result_type, handler, enabled = self._servers[name]
            except KeyError:
                raise LookupError(f"Action unavailable: {name}") from None
            if not enabled:
                raise LookupError(f"Action inactive: {name}")
            if not isinstance(goal, goal_type):
                raise TypeError(f"{name} expects {goal_type.__name__}")
            if timeout_ns is not None and (
                isinstance(timeout_ns, bool) or not isinstance(timeout_ns, int) or timeout_ns < 1
            ):
                raise ValueError("timeout_ns must be a positive integer")
            callback_gate = self._server_callback_gates.get(name)
            if callback_gate is not None and not callback_gate.enter():
                raise LookupError(f"Action inactive: {name}")
            try:
                active_count = sum(
                    self._is_active(handle) for handle in self._goals.values()
                )
                if active_count >= self.max_active_goals:
                    raise RuntimeError("Maximum number of active action goals reached")
                self._prune_history_locked()
                goal_id = self._next_goal_id
                self._next_goal_id += 1
                deadline = None if timeout_ns is None else self.clock.now_ns() + timeout_ns
                context = ActionContext(goal_id, self.clock, deadline, feedback_type=feedback_type)
                handle = ActionHandle(goal_id, ActionStatus.PENDING, context, action_name=name)
                handle._callback_gate = callback_gate
                handle._runner = (handler, goal, feedback_type, result_type)
                self._goals[goal_id] = handle
                active_count += 1
            finally:
                if callback_gate is not None:
                    callback_gate.leave()
        if self.metrics is not None:
            self.metrics.try_increment("action.goals_submitted")
            self.metrics.try_set_gauge("action.active_goals", active_count)
        return handle

    def spin_once(self, max_steps=16):
        if isinstance(max_steps, bool) or not isinstance(max_steps, int) or max_steps < 1:
            raise ValueError("max_steps must be a positive integer")
        # A concurrent executor caller waits for the current pass. A recursive
        # call from inside an action is rejected instead of re-entering a
        # currently executing generator.
        with self._spin_lock:
            if self._spinning:
                raise RuntimeError("ActionRegistry.spin_once cannot be re-entered")
            self._spinning = True
            try:
                return self._spin_once_locked(max_steps)
            finally:
                self._spinning = False

    def _spin_once_locked(self, max_steps):
        with self._lock:
            handles = tuple(self._goals.values())
            if not handles:
                return 0
            start = self._cursor % len(handles)

        advanced = 0
        next_cursor = start
        for offset in range(len(handles)):
            if advanced >= max_steps:
                break
            index = (start + offset) % len(handles)
            handle = handles[index]
            callback_gate = handle._callback_gate
            if callback_gate is not None and not callback_gate.enter():
                continue
            try:
                with handle._runner_lock:
                    if self._terminate_if_requested(handle):
                        advanced += 1
                        next_cursor = (index + 1) % len(handles)
                        continue
                    with handle._lock:
                        if handle.status not in (ActionStatus.PENDING, ActionStatus.RUNNING):
                            continue
                        previous_status = handle.status
                        try:
                            if handle.status == ActionStatus.PENDING:
                                handler, goal, feedback_type, result_type = handle._runner
                                runner = handler(goal, handle.context)
                                if not inspect.isgenerator(runner):
                                    raise TypeError("Action handler must return a generator")
                                handle._runner = (runner, feedback_type, result_type)
                                handle.status = ActionStatus.RUNNING
                            else:
                                runner, feedback_type, result_type = handle._runner
                        except Exception as exc:
                            handle.status = ActionStatus.FAILED
                            handle.error = f"{type(exc).__name__}: {exc}"
                            self._close_runner(handle)
                            runner = None
                            feedback_type = result_type = None

                    if runner is not None:
                        try:
                            try:
                                feedback = next(runner)
                            except StopIteration as done:
                                if not self._terminate_if_requested(handle):
                                    self._finish(handle, done.value, result_type)
                            else:
                                if not self._terminate_if_requested(handle):
                                    self._feedback(handle, feedback, feedback_type)
                        except Exception as exc:
                            if not self._terminate_if_requested(handle):
                                with handle._lock:
                                    if handle.status in (ActionStatus.PENDING, ActionStatus.RUNNING):
                                        handle.status = ActionStatus.FAILED
                                        handle.error = f"{type(exc).__name__}: {exc}"
                                self._close_runner(handle)

                    with handle._lock:
                        current_status = handle.status

                advanced += 1
                if self.metrics is not None:
                    self.metrics.try_increment("action.steps")
                    if current_status != previous_status:
                        # CANCELED/EXPIRED are counted at their exact transition
                        # boundaries; account here only for success and failure.
                        status_metric = {
                            ActionStatus.SUCCEEDED: "action.goals_succeeded",
                            ActionStatus.FAILED: "action.goals_failed",
                        }.get(current_status)
                        if status_metric is not None:
                            self.metrics.try_increment(status_metric)
                next_cursor = (index + 1) % len(handles)
            finally:
                if callback_gate is not None:
                    callback_gate.leave()

        with self._lock:
            self._cursor = next_cursor
            active_count = sum(
                self._is_active(handle) for handle in self._goals.values()
            )
        if self.metrics is not None:
            self.metrics.try_set_gauge("action.active_goals", active_count)
        return advanced

    def _terminate_if_requested(
        self, handle, *, report_transition=False, blocking=True
    ):
        acquired = handle._runner_lock.acquire(blocking=blocking)
        if not acquired:
            return (False, False) if report_transition else False
        try:
            transitioned = False
            should_close = False
            with handle._lock:
                if handle.status not in (ActionStatus.PENDING, ActionStatus.RUNNING):
                    terminalized = True
                    should_close = handle.status in (
                        ActionStatus.CANCELED, ActionStatus.EXPIRED, ActionStatus.FAILED
                    )
                elif handle.context.cancel_requested:
                    handle.status = ActionStatus.CANCELED
                    terminalized = True
                    transitioned = True
                    should_close = True
                elif handle.context.is_expired():
                    handle.status = ActionStatus.EXPIRED
                    terminalized = True
                    transitioned = True
                    should_close = True
                else:
                    terminalized = False
            if should_close:
                self._close_runner(handle)
            if transitioned and self.metrics is not None:
                metric = (
                    "action.goals_canceled"
                    if handle.status == ActionStatus.CANCELED
                    else "action.goals_expired"
                )
                self.metrics.try_increment(metric)
            if report_transition:
                return terminalized, transitioned
            return terminalized
        finally:
            handle._runner_lock.release()

    @staticmethod
    def _feedback(handle, feedback, feedback_type):
        if not isinstance(feedback, feedback_type):
            raise TypeError(f"Action feedback must be {feedback_type.__name__}")
        handle.context.publish_feedback(feedback)

    def _finish(self, handle, result, result_type):
        if not isinstance(result, result_type):
            raise TypeError(f"Action result must be {result_type.__name__}")
        with handle._lock:
            if handle.status not in (ActionStatus.PENDING, ActionStatus.RUNNING):
                return False
            if handle.context.cancel_requested:
                handle.status = ActionStatus.CANCELED
                terminalized = True
            elif handle.context.is_expired():
                handle.status = ActionStatus.EXPIRED
                terminalized = True
            else:
                handle.result = result
                handle.status = ActionStatus.SUCCEEDED
                return True
        if terminalized:
            self._close_runner(handle)
            if self.metrics is not None:
                metric = (
                    "action.goals_canceled"
                    if handle.status == ActionStatus.CANCELED
                    else "action.goals_expired"
                )
                self.metrics.try_increment(metric)
        return False

    @staticmethod
    def _close_runner(handle):
        with handle._runner_lock:
            runner_state = handle._runner
            runner = runner_state[0] if runner_state else None
            close = getattr(runner, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    # In particular, do not discard a generator which is
                    # still executing. The next safe boundary will close it.
                    pass
            if not bool(getattr(runner, "gi_running", False)):
                handle._runner = None

    def _prune_history_locked(self):
        terminal = [
            key for key, handle in self._goals.items()
            if not self._is_active(handle)
        ]
        excess = max(0, len(self._goals) - self.history_limit + 1)
        for key in terminal[:excess]:
            self._goals.pop(key, None)

    def _prune_history(self):
        with self._lock:
            self._prune_history_locked()

    def describe(self):
        with self._lock:
            servers = tuple(sorted(self._servers.items()))
            handles = tuple(self._goals.values())
        active_by_action = {}
        for handle in handles:
            if self._is_active(handle):
                active_by_action[handle.action_name] = active_by_action.get(handle.action_name, 0) + 1
        return {
            name: {
                "enabled": enabled,
                "active_goals": active_by_action.get(name, 0),
            }
            for name, (_, _, _, _, enabled) in servers
        }

    def dispatch_one(self):
        return self.spin_once(max_steps=1) > 0

    def cancel_all(self):
        with self._lock:
            handles = tuple(self._goals.values())
        canceled = 0
        for handle in handles:
            if handle.cancel():
                # This waits for an in-flight next() call to reach its yield
                # boundary, then runs the generator's finally block safely.
                _terminalized, transitioned = self._terminate_if_requested(
                    handle, report_transition=True
                )
                if transitioned:
                    with handle._lock:
                        canceled += handle.status == ActionStatus.CANCELED
        if self.metrics is not None:
            self.metrics.try_set_gauge("action.active_goals", len(self.active_goals()))
        return canceled

    def get(self, goal_id):
        with self._lock:
            return self._goals.get(goal_id)

    def active_goals(self):
        with self._lock:
            return tuple(
                handle for handle in self._goals.values()
                if self._is_active(handle)
            )
