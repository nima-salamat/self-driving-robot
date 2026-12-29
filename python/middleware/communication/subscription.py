"""Subscription queues, delivery ownership, and callback dispatch."""
from collections import deque
from dataclasses import dataclass, field
import threading
import time

from ..core.clock import SystemClock
from .qos import OverflowPolicy, QoSProfile


@dataclass
class Subscription:
    topic: str
    callback: object
    message_type: type
    qos: QoSProfile
    schema_name: str | None = None
    schema_version: str | None = None
    clock: object = field(default_factory=SystemClock, repr=False)
    _bus: object = field(default=None, repr=False)
    _callback_gate: object = field(default=None, init=False, repr=False)
    _enabled: bool = field(default=False, init=False, repr=False)
    _queue: object = field(default_factory=deque, init=False, repr=False)
    _lock: object = field(default_factory=threading.RLock, init=False, repr=False)
    _last_sequences: dict = field(default_factory=dict, init=False, repr=False)
    _sequence_epochs: dict = field(default_factory=dict, init=False, repr=False)
    _next_deadline_ns: int | None = field(default=None, init=False, repr=False)
    dropped: int = 0
    delivered: int = 0
    callback_errors: int = 0
    consecutive_failures: int = 0
    last_error: str | None = None
    last_callback_duration_ns: int = 0
    deadline_misses: int = 0
    closed: bool = False

    @property
    def enabled(self):
        with self._lock:
            return self._enabled

    @staticmethod
    def _release_lease(handle):
        if handle is not None:
            handle.release()

    def _record_metric(self, name, amount=1):
        metrics = getattr(self._bus, "metrics", None)
        record = getattr(metrics, "try_increment", None)
        if callable(record):
            try:
                record(name, amount)
            except Exception:
                # Observability must never affect queue ownership or delivery.
                pass

    def _set_enabled(self, enabled):
        if not isinstance(enabled, bool):
            raise TypeError("subscription enabled state must be bool")
        if self._bus is not None:
            self._bus._set_subscription_enabled(self, enabled)
            return
        with self._lock:
            if self.closed and enabled:
                raise RuntimeError("A closed subscription cannot be reactivated")
            if enabled and not self._enabled:
                self.consecutive_failures = 0
                self.last_error = None
                if self.qos.deadline_ns is not None:
                    self._next_deadline_ns = self.clock.now_ns() + self.qos.deadline_ns
            self._enabled = enabled

    def _can_accept_reliably(self):
        with self._lock:
            return self.closed or not self._enabled or len(self._queue) < self.qos.depth

    def _prune_stale_locked(self, now_ns):
        """Remove expired or over-age queued samples before capacity checks."""
        if not self._queue:
            return 0
        kept = deque()
        dropped = 0
        for enqueued_ns, message, expires_at_ns, lease_handle in self._queue:
            stale = (
                (expires_at_ns is not None and now_ns >= expires_at_ns)
                or now_ns < enqueued_ns
                or (
                    self.qos.max_queue_age_ns is not None
                    and now_ns - enqueued_ns > self.qos.max_queue_age_ns
                )
            )
            if not stale and self.qos.max_age_ns is not None:
                header = getattr(message, "header", None)
                source_ns = getattr(header, "timestamp_ns", None) if header is not None else None
                stale = (
                    isinstance(source_ns, bool)
                    or not isinstance(source_ns, int)
                    or source_ns < 0
                    or now_ns < source_ns
                    or now_ns - source_ns > self.qos.max_age_ns
                )
            if stale:
                dropped += 1
                self._release_lease(lease_handle)
            else:
                kept.append((enqueued_ns, message, expires_at_ns, lease_handle))
        if dropped:
            self._queue.clear()
            self._queue.extend(kept)
            self.dropped += dropped
            self._record_metric("topic.samples_dropped", dropped)
        return dropped

    def enqueue(self, message, *, now_ns=None, expires_at_ns=None):
        if not isinstance(message, self.message_type):
            raise TypeError(f"{self.topic} expects {self.message_type.__name__}")
        stamp = self.clock.now_ns() if now_ns is None else now_ns
        if isinstance(stamp, bool) or not isinstance(stamp, int) or stamp < 0:
            raise ValueError("enqueue timestamp must be a non-negative integer")
        if expires_at_ns is None and self.qos.lifespan_ns is not None:
            expires_at_ns = stamp + self.qos.lifespan_ns
        if expires_at_ns is not None and (
            isinstance(expires_at_ns, bool)
            or not isinstance(expires_at_ns, int)
            or expires_at_ns < 0
        ):
            raise ValueError("expires_at_ns must be a non-negative integer or None")
        with self._lock:
            if expires_at_ns is not None and stamp >= expires_at_ns:
                self.dropped += 1
                self._record_metric("topic.samples_dropped")
                return False
            if not self._enabled or self.closed:
                return False
            if len(self._queue) >= self.qos.depth:
                self.dropped += 1
                self._record_metric("topic.samples_dropped")
                if self.qos.overflow == OverflowPolicy.DROP_NEWEST:
                    return False
                _, _, _, dropped_lease = self._queue.popleft()
                self._release_lease(dropped_lease)
            if self.qos.deadline_ns is not None:
                if self._next_deadline_ns is not None and stamp >= self._next_deadline_ns:
                    missed = (stamp - self._next_deadline_ns) // self.qos.deadline_ns + 1
                    self.deadline_misses += int(missed)
                    self._record_metric("topic.subscription_deadline_misses", int(missed))
                self._next_deadline_ns = stamp + self.qos.deadline_ns
            acquire = getattr(message, "_acquire_queue_lease", None)
            lease_handle = acquire() if callable(acquire) else None
            self._queue.append((stamp, message, expires_at_ns, lease_handle))
            metrics = getattr(self._bus, "metrics", None)
            gauge = getattr(metrics, "try_set_gauge_max", None)
            if callable(gauge):
                try:
                    gauge("topic.queue_depth_high_water", len(self._queue))
                except Exception:
                    pass
            return True

    def take(self, *, now_ns=None):
        current = self.clock.now_ns() if now_ns is None else now_ns
        if isinstance(current, bool) or not isinstance(current, int) or current < 0:
            raise ValueError("current timestamp must be a non-negative integer")
        with self._lock:
            if not self.enabled or self.closed:
                return None
            if self.qos.deadline_ns is not None and self._next_deadline_ns is not None:
                if current >= self._next_deadline_ns:
                    missed = (current - self._next_deadline_ns) // self.qos.deadline_ns + 1
                    self.deadline_misses += int(missed)
                    self._record_metric("topic.subscription_deadline_misses", int(missed))
                    self._next_deadline_ns += int(missed) * self.qos.deadline_ns
            while self._queue:
                enqueued_ns, message, expires_at_ns, lease_handle = self._queue.popleft()

                def drop_current():
                    self.dropped += 1
                    self._record_metric("topic.samples_dropped")
                    self._release_lease(lease_handle)

                if expires_at_ns is not None and current >= expires_at_ns:
                    drop_current()
                    continue
                queue_age = current - enqueued_ns
                if queue_age < 0:
                    drop_current()
                    continue
                if self.qos.max_queue_age_ns is not None and queue_age > self.qos.max_queue_age_ns:
                    drop_current()
                    continue

                header = getattr(message, "header", None)
                if header is not None:
                    if getattr(header, "valid", True) is not True:
                        drop_current()
                        continue
                    if self.qos.max_age_ns is not None:
                        source_ns = getattr(header, "timestamp_ns", None)
                        if (
                            isinstance(source_ns, bool)
                            or not isinstance(source_ns, int)
                            or source_ns < 0
                        ):
                            drop_current()
                            continue
                        source_age = current - source_ns
                        if source_age < 0 or source_age > self.qos.max_age_ns:
                            drop_current()
                            continue
                    if self.qos.enforce_sequence:
                        sequence = getattr(header, "sequence", None)
                        source = getattr(header, "source_node", "")
                        frame = getattr(header, "frame_id", "")
                        epoch = getattr(header, "source_epoch", "")
                        if (
                            isinstance(sequence, bool)
                            or not isinstance(sequence, int)
                            or sequence < 0
                            or not isinstance(source, str)
                            or not source
                            or not isinstance(frame, str)
                            or not isinstance(epoch, str)
                            or not epoch
                        ):
                            drop_current()
                            continue
                        base_key = (source, frame)
                        previous_epoch = self._sequence_epochs.get(base_key)
                        if previous_epoch != epoch:
                            if previous_epoch is None and len(self._sequence_epochs) >= self.qos.max_sequence_sources:
                                drop_current()
                                continue
                            if previous_epoch is not None:
                                self._last_sequences.pop((source, frame, previous_epoch), None)
                            self._sequence_epochs[base_key] = epoch
                        key = (source, frame, epoch)
                        previous = self._last_sequences.get(key)
                        if previous is not None and sequence <= previous:
                            drop_current()
                            continue
                        self._last_sequences[key] = sequence
                elif self.qos.max_age_ns is not None or self.qos.enforce_sequence:
                    drop_current()
                    continue

                if lease_handle is not None:
                    attach = getattr(message, "_with_delivery_lease", None)
                    if callable(attach):
                        try:
                            return attach(lease_handle)
                        except Exception:
                            self._release_lease(lease_handle)
                            raise
                    self._release_lease(lease_handle)
                return message
        return None

    def dispatch_one(self):
        gate = self._callback_gate
        if gate is not None and not gate.enter():
            return False
        try:
            return self._dispatch_one_admitted()
        finally:
            if gate is not None:
                gate.leave()

    def _dispatch_one_admitted(self):
        message = self.take()
        if message is None:
            return False
        started = time.monotonic_ns()
        try:
            self.callback(message)
        except Exception as exc:
            with self._lock:
                self.callback_errors += 1
                self.consecutive_failures += 1
                self._record_metric("topic.callback_errors")
                self.last_error = f"{type(exc).__name__}: {exc}"
                trip_breaker = (
                    self.qos.max_consecutive_failures is not None
                    and self.consecutive_failures >= self.qos.max_consecutive_failures
                )
                if trip_breaker:
                    self._enabled = False
            if trip_breaker:
                self.clear()
            raise
        else:
            with self._lock:
                self.delivered += 1
                self.consecutive_failures = 0
                self.last_error = None
            self._record_metric("topic.samples_delivered")
        finally:
            release = getattr(message, "release", None)
            if callable(release):
                release()
            with self._lock:
                self.last_callback_duration_ns = time.monotonic_ns() - started
            metrics = getattr(self._bus, "metrics", None)
            observe = getattr(metrics, "try_observe_ns", None)
            if callable(observe):
                try:
                    observe("topic.callback_duration_ns", self.last_callback_duration_ns)
                except Exception:
                    pass
        return True

    def clear(self):
        with self._lock:
            count = len(self._queue)
            while self._queue:
                _, _, _, lease_handle = self._queue.popleft()
                self._release_lease(lease_handle)
            self.dropped += count
            self._record_metric("topic.samples_dropped", count)
            return count

    def discard_sequence(self, sequence, *, source_epoch=None):
        """Release queued messages with a matching message header sequence."""
        removed = []
        with self._lock:
            kept = deque()
            while self._queue:
                entry = self._queue.popleft()
                header = getattr(entry[1], "header", None)
                matches = getattr(header, "sequence", None) == sequence
                if source_epoch is not None:
                    matches = matches and getattr(header, "source_epoch", None) == source_epoch
                if matches:
                    removed.append(entry)
                else:
                    kept.append(entry)
            self._queue.extend(kept)
            self.dropped += len(removed)
            self._record_metric("topic.samples_dropped", len(removed))
        for _stamp, _message, _expires_at, lease_handle in removed:
            self._release_lease(lease_handle)
        return len(removed)

    def snapshot(self):
        """Return bounded queue and callback diagnostics without exposing messages."""
        with self._lock:
            return {
                "enabled": self._enabled,
                "closed": self.closed,
                "queue_depth": len(self._queue),
                "queue_capacity": self.qos.depth,
                "dropped": self.dropped,
                "delivered": self.delivered,
                "callback_errors": self.callback_errors,
                "consecutive_failures": self.consecutive_failures,
                "last_error": self.last_error,
                "last_callback_duration_ns": self.last_callback_duration_ns,
                "deadline_misses": self.deadline_misses,
            }

    def _close(self):
        with self._lock:
            self._enabled = False
            self.closed = True
            self.dropped += len(self._queue)
            self._record_metric("topic.samples_dropped", len(self._queue))
            while self._queue:
                _, _, _, lease_handle = self._queue.popleft()
                self._release_lease(lease_handle)
            self._last_sequences.clear()
            self._sequence_epochs.clear()
