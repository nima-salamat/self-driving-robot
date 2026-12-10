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
    """Action handlers are generators advanced by spin_once; no implicit threads."""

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
        self._goals = {}
        self._next_goal_id = 1
        self._cursor = 0

    def register(self, name, goal_type, feedback_type, result_type, handler, *, enabled=True):
        validate_endpoint_name(name, kind="action")
        if name in self._servers:
            raise ValueError(f"Action already registered: {name}")
        if not all(isinstance(t, type) for t in (goal_type, feedback_type, result_type)):
            raise TypeError("Action goal, feedback and result contracts must be types")
        if not callable(handler) or not inspect.isgeneratorfunction(handler):
            raise TypeError("Action handler must be a generator function; blocking handlers are not supported")
        if not isinstance(enabled, bool):
            raise TypeError("enabled must be bool")
        self._servers[name] = (goal_type, feedback_type, result_type, handler, enabled)

    def _set_enabled(self, name, enabled):
        if not isinstance(enabled, bool):
            raise TypeError("enabled must be bool")
        try:
            goal_type, feedback_type, result_type, handler, _ = self._servers[name]
        except KeyError:
            raise LookupError(f"Action unavailable: {name}") from None
        self._servers[name] = (goal_type, feedback_type, result_type, handler, enabled)
        if not enabled:
            for handle in self.active_goals():
                if handle.action_name == name:
                    handle.cancel()

    def unregister(self, name):
        self._servers.pop(name, None)
        for handle in self.active_goals():
            if handle.action_name == name:
                handle.cancel()

    def submit(self, name, goal, *, timeout_ns=None):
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
        if len(self.active_goals()) >= self.max_active_goals:
            raise RuntimeError("Maximum number of active action goals reached")
        self._prune_history()
        goal_id = self._next_goal_id
        self._next_goal_id += 1
        deadline = None if timeout_ns is None else self.clock.now_ns() + timeout_ns
        context = ActionContext(goal_id, self.clock, deadline, feedback_type=feedback_type)
        handle = ActionHandle(goal_id, ActionStatus.PENDING, context, action_name=name)
        handle._runner = (handler, goal, feedback_type, result_type)
        self._goals[goal_id] = handle
        if self.metrics is not None:
            self.metrics.try_increment("action.goals_submitted")
            self.metrics.try_set_gauge("action.active_goals", len(self.active_goals()))
        return handle

    def spin_once(self, max_steps=16):
        if isinstance(max_steps, bool) or not isinstance(max_steps, int) or max_steps < 1:
            raise ValueError("max_steps must be a positive integer")
        handles = tuple(self._goals.values())
        if not handles:
            return 0
        advanced = 0
        start = self._cursor % len(handles)
        next_cursor = start
        for offset in range(len(handles)):
            if advanced >= max_steps:
                break
            index = (start + offset) % len(handles)
            handle = handles[index]
            if handle.status not in (ActionStatus.PENDING, ActionStatus.RUNNING):
                continue
            if self._terminate_if_requested(handle):
                advanced += 1
                next_cursor = (index + 1) % len(handles)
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
            advanced += 1
            if self.metrics is not None:
                self.metrics.try_increment("action.steps")
                if handle.status != previous_status:
                    status_metric = {
                        ActionStatus.SUCCEEDED: "action.goals_succeeded",
                        ActionStatus.FAILED: "action.goals_failed",
                        ActionStatus.CANCELED: "action.goals_canceled",
                        ActionStatus.EXPIRED: "action.goals_expired",
                    }.get(handle.status)
                    if status_metric is not None:
                        self.metrics.try_increment(status_metric)
            next_cursor = (index + 1) % len(handles)
        self._cursor = next_cursor
        if self.metrics is not None:
            self.metrics.try_set_gauge("action.active_goals", len(self.active_goals()))
        return advanced

    def _terminate_if_requested(self, handle):
        terminalized = False
        with handle._lock:
            if handle.status not in (ActionStatus.PENDING, ActionStatus.RUNNING):
                return True
            if handle.context.cancel_requested:
                handle.status = ActionStatus.CANCELED
                terminalized = True
            elif handle.context.is_expired():
                handle.status = ActionStatus.EXPIRED
                terminalized = True
        if terminalized:
            self._close_runner(handle)
        return terminalized

    @staticmethod
    def _feedback(handle, feedback, feedback_type):
        if not isinstance(feedback, feedback_type):
            raise TypeError(f"Action feedback must be {feedback_type.__name__}")
        handle.context.publish_feedback(feedback)

    @staticmethod
    def _finish(handle, result, result_type):
        if not isinstance(result, result_type):
            raise TypeError(f"Action result must be {result_type.__name__}")
        terminalized = False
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
            ActionRegistry._close_runner(handle)
        return False

    @staticmethod
    def _close_runner(handle):
        runner = handle._runner[0] if handle._runner else None
        close = getattr(runner, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass

    def _prune_history(self):
        terminal = [
            key for key, handle in self._goals.items()
            if handle.status not in (ActionStatus.PENDING, ActionStatus.RUNNING)
        ]
        excess = max(0, len(self._goals) - self.history_limit + 1)
        for key in terminal[:excess]:
            self._goals.pop(key, None)

    def describe(self):
        active_by_action = {}
        for handle in self.active_goals():
            active_by_action[handle.action_name] = active_by_action.get(handle.action_name, 0) + 1
        return {
            name: {
                "enabled": enabled,
                "active_goals": active_by_action.get(name, 0),
            }
            for name, (_, _, _, _, enabled) in sorted(self._servers.items())
        }

    def dispatch_one(self):
        return self.spin_once(max_steps=1) > 0

    def cancel_all(self):
        canceled = 0
        for handle in self.active_goals():
            with handle._lock:
                if handle.status not in (ActionStatus.PENDING, ActionStatus.RUNNING):
                    continue
                handle.status = ActionStatus.CANCELED
            self._close_runner(handle)
            canceled += 1
        if self.metrics is not None:
            self.metrics.try_increment("action.goals_canceled", canceled)
            self.metrics.try_set_gauge("action.active_goals", len(self.active_goals()))
        return canceled

    def get(self, goal_id):
        return self._goals.get(goal_id)

    def active_goals(self):
        return tuple(h for h in self._goals.values()
                     if h.status in (ActionStatus.PENDING, ActionStatus.RUNNING))
