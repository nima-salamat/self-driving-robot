"""Topic registration, compatibility checks, routing, and publication."""
import threading

from ..core.clock import SystemClock
from ..core.names import validate_endpoint_name
from .publisher import Publisher
from .qos import (
    BackpressureError, DurabilityPolicy, LivelinessPolicy, QoSIncompatibleError,
    QoSProfile, ReliabilityPolicy, qos_compatibility,
)
from .subscription import Subscription


class TopicBus:
    """Callbacks are dispatched by an Executor, never from publish()."""

    def __init__(self, clock=None, *, schema_registry=None, metrics=None):
        self._lock = threading.RLock()
        self.clock = clock if clock is not None else SystemClock()
        self.schema_registry = schema_registry
        self.journal = None
        self.metrics = metrics
        if schema_registry is not None and not callable(getattr(schema_registry, "accepts", None)):
            raise TypeError("schema_registry must provide accepts()")
        if not callable(getattr(self.clock, "now_ns", None)):
            raise TypeError("clock must provide now_ns()")
        self._subscriptions = {}
        self._publishers = {}
        self._topic_types = {}
        self._ready_listeners = set()

    def add_ready_listener(self, callback):
        """Register a lightweight callback invoked after samples enter queues."""
        if not callable(callback):
            raise TypeError("ready listener must be callable")
        with self._lock:
            self._ready_listeners.add(callback)
        return callback

    def remove_ready_listener(self, callback):
        with self._lock:
            existed = callback in self._ready_listeners
            self._ready_listeners.discard(callback)
            return existed

    def _notify_ready(self):
        with self._lock:
            listeners = tuple(self._ready_listeners)
        for callback in listeners:
            try:
                callback()
            except Exception:
                # A wake notification is advisory and must never reject a sample.
                if self.metrics is not None:
                    self.metrics.try_increment("topic.ready_listener_errors")

    def _register_type(self, topic, message_type):
        validate_endpoint_name(topic, kind="topic")
        if not isinstance(message_type, type):
            raise TypeError("message_type must be a type")
        with self._lock:
            existing = self._topic_types.get(topic)
            if existing is not None and existing is not message_type:
                raise TypeError(f"Topic {topic} already uses {existing.__name__}")

    @staticmethod
    def _check_compatible(topic, offered, requested):
        compatible, reason = qos_compatibility(offered, requested)
        if not compatible:
            raise QoSIncompatibleError(
                f"Incompatible QoS for {topic}: {'; '.join(reason)}"
            )

    def _schema_contract(self, message_type, schema_name, schema_version):
        if schema_name is None and schema_version is None:
            return None
        if not isinstance(schema_name, str) or not isinstance(schema_version, str):
            raise ValueError("schema_name and schema_version must be provided together")
        if self.schema_registry is None:
            raise RuntimeError("This TopicBus has no SchemaRegistry")
        schema = self.schema_registry.get(schema_name, schema_version)
        if schema.message_type is not message_type:
            raise TypeError(
                f"Schema {schema_name}@{schema.version_string} expects "
                f"{schema.message_type.__name__}, got {message_type.__name__}"
            )
        return schema.name, schema.version_string

    def _check_schema_compatible(self, topic, offered, requested):
        if offered is None and requested is None:
            return
        if offered is None or requested is None:
            raise ValueError(
                f"Both endpoints on {topic} must declare a schema when either endpoint does"
            )
        compatible = self.schema_registry.accepts(
            requested[0], requested[1], offered[0], offered[1]
        )
        if not compatible:
            raise ValueError(
                f"Incompatible message schemas on {topic}: "
                f"publisher {offered[0]}@{offered[1]}, "
                f"subscriber {requested[0]}@{requested[1]}"
            )

    def create_publisher(
        self, topic, message_type, qos=None, *, schema_name=None, schema_version=None,
    ):
        qos = QoSProfile() if qos is None else qos
        if not isinstance(qos, QoSProfile):
            raise TypeError("qos must be a QoSProfile")
        schema = self._schema_contract(message_type, schema_name, schema_version)
        self._register_type(topic, message_type)
        with self._lock:
            existing = self._topic_types.get(topic)
            if existing is not None and existing is not message_type:
                raise TypeError(f"Topic {topic} already uses {existing.__name__}")
            for sub in self._subscriptions.get(topic, ()):
                self._check_compatible(topic, qos, sub.qos)
                self._check_schema_compatible(
                    topic, schema,
                    (sub.schema_name, sub.schema_version) if sub.schema_name is not None else None,
                )
            self._topic_types[topic] = message_type
            publisher = Publisher(
                self, topic, message_type, qos,
                schema_name=schema[0] if schema else None,
                schema_version=schema[1] if schema else None,
            )
            self._publishers.setdefault(topic, []).append(publisher)
        return publisher

    def subscribe(
        self, topic, message_type, callback, qos=None, *,
        schema_name=None, schema_version=None,
    ):
        if not callable(callback):
            raise TypeError("Subscription callback must be callable")
        if qos is None:
            qos = QoSProfile()
        if not isinstance(qos, QoSProfile):
            raise TypeError("qos must be a QoSProfile")
        self._register_type(topic, message_type)
        schema = self._schema_contract(message_type, schema_name, schema_version)
        with self._lock:
            existing = self._topic_types.get(topic)
            if existing is not None and existing is not message_type:
                raise TypeError(f"Topic {topic} already uses {existing.__name__}")
            for publisher in self._publishers.get(topic, ()):
                self._check_compatible(topic, publisher.qos, qos)
                self._check_schema_compatible(
                    topic,
                    (publisher.schema_name, publisher.schema_version)
                    if publisher.schema_name is not None else None,
                    schema,
                )
            self._topic_types[topic] = message_type
            sub = Subscription(
                topic, callback, message_type, qos,
                schema_name=schema[0] if schema else None,
                schema_version=schema[1] if schema else None,
                clock=self.clock, _bus=self,
            )
            self._subscriptions.setdefault(topic, []).append(sub)
        return sub

    def _set_subscription_enabled(self, subscription, enabled):
        # Use the same bus -> subscription lock order as publish(). A retained
        # snapshot and activation therefore form one atomic admission boundary.
        with self._lock:
            with subscription._lock:
                if subscription.closed and enabled:
                    raise RuntimeError("A closed subscription cannot be reactivated")
                replay = enabled and not subscription._enabled and (
                    subscription.qos.durability == DurabilityPolicy.TRANSIENT_LOCAL
                )
                if enabled and not subscription._enabled:
                    subscription.consecutive_failures = 0
                    subscription.last_error = None
                    if subscription.qos.deadline_ns is not None:
                        subscription._next_deadline_ns = (
                            self.clock.now_ns() + subscription.qos.deadline_ns
                        )
                subscription._enabled = enabled
            if replay:
                self._replay_retained(subscription)

    def _replay_retained(self, subscription):
        # Keep the bus lock until every historical sample has been admitted.
        # A concurrent publisher can only publish after replay finishes, so a
        # sample cannot be delivered once live and once from retained history.
        with self._lock:
            with subscription._lock:
                if subscription.closed or not subscription._enabled:
                    return 0
                publishers = tuple(self._publishers.get(subscription.topic, ()))
                retained = []
                for publisher in publishers:
                    if (
                        not publisher.closed
                        and publisher.qos.durability == DurabilityPolicy.TRANSIENT_LOCAL
                    ):
                        self._check_compatible(
                            subscription.topic, publisher.qos, subscription.qos
                        )
                        for published_ns, message, publisher_expiry_ns, _history_handle in tuple(
                            publisher._history or ()
                        ):
                            subscriber_expiry_ns = (
                                published_ns + subscription.qos.lifespan_ns
                                if subscription.qos.lifespan_ns is not None else None
                            )
                            expiries = [
                                value for value in (publisher_expiry_ns, subscriber_expiry_ns)
                                if value is not None
                            ]
                            retained.append((
                                published_ns,
                                message,
                                min(expiries) if expiries else None,
                            ))
                retained.sort(key=lambda item: item[0])
                accepted = 0
                replay_now_ns = self.clock.now_ns()
                for _, message, expires_at_ns in retained:
                    accepted += bool(subscription.enqueue(
                        message, now_ns=replay_now_ns, expires_at_ns=expires_at_ns
                    ))
                return accepted

    def publish(self, topic, message, *, publisher=None):
        if publisher is None:
            # Keep the public validation order: unknown topic/type errors are
            # reported before explaining that a live Publisher is required.
            with self._lock:
                expected = self._topic_types.get(topic)
                if expected is None:
                    raise LookupError(f"Topic has no registered type: {topic}")
                if not isinstance(message, expected):
                    raise TypeError(f"{topic} expects {expected.__name__}")
            raise RuntimeError("Publish through an active Publisher owned by a Node")
        if not isinstance(publisher, Publisher) or publisher.topic != topic:
            raise RuntimeError(f"Publisher for {topic} is inactive or mismatched")
        return self.publish_batch(((publisher, message),))[0]

    def publish_batch(self, publications):
        """Atomically admit a group of topic samples or publish none of them."""
        try:
            items = tuple(publications)
        except TypeError:
            raise TypeError("publications must be an iterable of (Publisher, message) pairs") from None
        if not items:
            raise ValueError("publications must not be empty")

        with self._lock:
            prepared = []
            subscriptions_by_id = {}
            for item in items:
                if not isinstance(item, (tuple, list)) or len(item) != 2:
                    raise TypeError("each publication must be a (Publisher, message) pair")
                publisher, message = item
                if not isinstance(publisher, Publisher):
                    raise TypeError("publication publisher must be a Publisher")
                topic = publisher.topic
                if (
                    publisher._bus is not self
                    or publisher._closed
                    or not publisher._enabled
                    or publisher not in self._publishers.get(topic, ())
                ):
                    raise RuntimeError(f"Publisher for {topic} is inactive or closed")
                expected = self._topic_types.get(topic)
                if expected is None:
                    raise LookupError(f"Topic has no registered type: {topic}")
                if not isinstance(message, expected):
                    raise TypeError(f"{topic} expects {expected.__name__}")
                if publisher.schema_name is not None:
                    self.schema_registry.validate(
                        publisher.schema_name, publisher.schema_version, message
                    )
                subscribers = tuple(self._subscriptions.get(topic, ()))
                prepared.append((publisher, message, subscribers))
                for sub in subscribers:
                    subscriptions_by_id[id(sub)] = sub

            locked = sorted(subscriptions_by_id.values(), key=id)
            for sub in locked:
                sub._lock.acquire()
            try:
                now_ns = self.clock.now_ns()
                for sub in locked:
                    sub._prune_stale_locked(now_ns)

                required_slots = {}
                for publisher, _, subscribers in prepared:
                    if publisher.qos.reliability == ReliabilityPolicy.RELIABLE:
                        for sub in subscribers:
                            if (
                                sub.qos.reliability == ReliabilityPolicy.RELIABLE
                                and sub.enabled
                                and not sub.closed
                            ):
                                required_slots[id(sub)] = required_slots.get(id(sub), 0) + 1
                for sub_id, needed in required_slots.items():
                    sub = subscriptions_by_id[sub_id]
                    if len(sub._queue) + needed > sub.qos.depth:
                        if self.metrics is not None:
                            self.metrics.try_increment("topic.backpressure_rejections")
                        raise BackpressureError(
                            f"Reliable publication on {sub.topic} rejected: "
                            "a reliable subscriber queue has insufficient capacity"
                        )

                accepted_counts = []
                for publisher, message, subscribers in prepared:
                    publisher._last_assert_ns = now_ns
                    publisher._liveliness_alive = True
                    if publisher.qos.deadline_ns is not None:
                        due_ns = publisher._next_deadline_ns
                        if due_ns is not None and now_ns >= due_ns:
                            missed = (now_ns - due_ns) // publisher.qos.deadline_ns + 1
                            publisher.deadline_misses += int(missed)
                        publisher._next_deadline_ns = now_ns + publisher.qos.deadline_ns

                    publisher_expiry_ns = (
                        now_ns + publisher.qos.lifespan_ns
                        if publisher.qos.lifespan_ns is not None else None
                    )
                    if publisher._history is not None:
                        publisher._append_history(now_ns, message, publisher_expiry_ns)

                    accepted = 0
                    for sub in subscribers:
                        subscriber_expiry_ns = (
                            now_ns + sub.qos.lifespan_ns
                            if sub.qos.lifespan_ns is not None else None
                        )
                        expiries = [
                            value for value in (publisher_expiry_ns, subscriber_expiry_ns)
                            if value is not None
                        ]
                        expires_at_ns = min(expiries) if expiries else None
                        accepted += bool(sub.enqueue(
                            message, now_ns=now_ns, expires_at_ns=expires_at_ns
                        ))
                    accepted_counts.append(accepted)
                    if self.metrics is not None:
                        self.metrics.try_increment("topic.messages_published")
                        self.metrics.try_increment("topic.samples_matched", len(subscribers))
                        self.metrics.try_increment("topic.samples_accepted", accepted)
            finally:
                for sub in reversed(locked):
                    sub._lock.release()

        if self.metrics is not None and len(prepared) > 1:
            self.metrics.try_increment("topic.publish_batches")
        journal = getattr(self, "journal", None)
        if journal is not None:
            for (publisher, message, subscribers), accepted in zip(prepared, accepted_counts):
                header = getattr(message, "header", None)
                source_sequence = getattr(header, "sequence", None)
                source_node = getattr(header, "source_node", "")
                try:
                    journal.record(
                        "topic_publish",
                        timestamp_ns=now_ns,
                        node=source_node if isinstance(source_node, str) else "",
                        topic=publisher.topic,
                        schema=publisher.schema_name or "",
                        schema_version=publisher.schema_version or "",
                        source_sequence=(
                            source_sequence
                            if isinstance(source_sequence, int)
                            and not isinstance(source_sequence, bool)
                            and source_sequence >= 0 else None
                        ),
                        details={
                            "accepted_subscribers": accepted,
                            "matched_subscribers": len(subscribers),
                            "reliability": publisher.qos.reliability.value,
                            "batch_size": len(prepared),
                        },
                    )
                except Exception:
                    # Diagnostics must never alter data-plane delivery semantics.
                    pass
        if any(accepted_counts):
            self._notify_ready()
        return tuple(accepted_counts)

    def unsubscribe(self, subscription):
        if not isinstance(subscription, Subscription):
            raise TypeError("subscription must be a Subscription")
        with self._lock:
            group = self._subscriptions.get(subscription.topic, [])
            if subscription not in group:
                return False
            group.remove(subscription)
            if not group:
                self._subscriptions.pop(subscription.topic, None)
            subscription._close()
            self._cleanup_topic(subscription.topic)
            return True

    def _unregister_publisher(self, publisher):
        with self._lock:
            if publisher._bus is not self:
                raise ValueError("Publisher belongs to another TopicBus")
            group = self._publishers.get(publisher.topic, [])
            if publisher in group:
                group.remove(publisher)
            publisher._enabled = False
            publisher._closed = True
            if publisher._history is not None:
                publisher._clear_history()
            if not group:
                self._publishers.pop(publisher.topic, None)
            self._cleanup_topic(publisher.topic)

    def _cleanup_topic(self, topic):
        if not self._subscriptions.get(topic) and not self._publishers.get(topic):
            self._topic_types.pop(topic, None)

    def subscriptions(self):
        with self._lock:
            return tuple(sub for group in self._subscriptions.values() for sub in group)

    def check_liveliness(self, *, now_ns=None):
        """Evaluate local publisher leases and return newly lost publishers."""
        now = self.clock.now_ns() if now_ns is None else now_ns
        if isinstance(now, bool) or not isinstance(now, int) or now < 0:
            raise ValueError("now_ns must be a non-negative integer")
        lost = []
        with self._lock:
            publishers = tuple(
                publisher for group in self._publishers.values() for publisher in group
            )
            for publisher in publishers:
                if publisher.closed or not publisher.enabled:
                    continue
                if publisher.qos.liveliness == LivelinessPolicy.AUTOMATIC:
                    publisher._last_assert_ns = now
                    publisher._liveliness_alive = True
                    continue
                lease = publisher.qos.liveliness_lease_duration_ns
                if lease is None or publisher._last_assert_ns is None:
                    continue
                if publisher._liveliness_alive and now - publisher._last_assert_ns >= lease:
                    publisher._liveliness_alive = False
                    publisher.liveliness_lost_count += 1
                    metrics = getattr(self, "metrics", None)
                    if metrics is not None:
                        metrics.try_increment("topic.publisher_liveliness_lost")
                    lost.append({
                        "topic": publisher.topic,
                        "publisher": publisher,
                        "timestamp_ns": now,
                        "count": publisher.liveliness_lost_count,
                    })
        return tuple(lost)

    def check_deadlines(self, *, now_ns=None):
        """Evaluate publisher deadline contracts and return newly missed intervals."""
        now = self.clock.now_ns() if now_ns is None else now_ns
        if isinstance(now, bool) or not isinstance(now, int) or now < 0:
            raise ValueError("now_ns must be a non-negative integer")
        missed_events = []
        with self._lock:
            publishers = tuple(
                publisher for group in self._publishers.values() for publisher in group
            )
            for publisher in publishers:
                if publisher.closed or not publisher.enabled:
                    continue
                deadline = publisher.qos.deadline_ns
                due_ns = publisher._next_deadline_ns
                if deadline is None or due_ns is None or now < due_ns:
                    continue
                missed = (now - due_ns) // deadline + 1
                publisher.deadline_misses += int(missed)
                metrics = getattr(self, "metrics", None)
                if metrics is not None:
                    metrics.try_increment("topic.publisher_deadline_misses", int(missed))
                publisher._next_deadline_ns = due_ns + int(missed) * deadline
                missed_events.append({
                    "topic": publisher.topic,
                    "publisher": publisher,
                    "timestamp_ns": now,
                    "count": publisher.deadline_misses,
                    "missed_intervals": int(missed),
                })
        return tuple(missed_events)

    @staticmethod
    def _subscription_stats(subscription):
        with subscription._lock:
            return {
                "queued_messages": len(subscription._queue),
                "dropped": subscription.dropped,
                "callback_errors": subscription.callback_errors,
                "deadline_misses": subscription.deadline_misses,
            }

    def describe(self):
        with self._lock:
            return {
                topic: {
                    "message_type": message_type.__name__,
                    "publishers": len(self._publishers.get(topic, ())),
                    "active_publishers": sum(pub._enabled and not pub._closed for pub in self._publishers.get(topic, ())),
                    "subscriptions": len(self._subscriptions.get(topic, ())),
                    "active_subscriptions": sum(
                        sub.enabled and not sub.closed for sub in self._subscriptions.get(topic, ())
                    ),
                    "queued_messages": sum(
                        self._subscription_stats(sub)["queued_messages"]
                        for sub in self._subscriptions.get(topic, ())
                    ),
                    "dropped": sum(
                        self._subscription_stats(sub)["dropped"]
                        for sub in self._subscriptions.get(topic, ())
                    ),
                    "callback_errors": sum(
                        self._subscription_stats(sub)["callback_errors"]
                        for sub in self._subscriptions.get(topic, ())
                    ),
                    "deadline_misses": sum(
                        self._subscription_stats(sub)["deadline_misses"]
                        for sub in self._subscriptions.get(topic, ())
                    ),
                    "publisher_deadline_misses": sum(
                        pub.deadline_misses for pub in self._publishers.get(topic, ())
                    ),
                    "schemas": tuple({
                        "name": pub.schema_name,
                        "version": pub.schema_version,
                    } for pub in self._publishers.get(topic, ())),
                    "qos": {
                        "publishers": tuple({
                            "reliability": pub.qos.reliability.value,
                            "durability": pub.qos.durability.value,
                            "depth": pub.qos.depth,
                            "schema_name": pub.schema_name,
                            "schema_version": pub.schema_version,
                            "deadline_ns": pub.qos.deadline_ns,
                            "lifespan_ns": pub.qos.lifespan_ns,
                            "deadline_misses": pub.deadline_misses,
                            "liveliness": pub.qos.liveliness.value,
                            "liveliness_lease_duration_ns": pub.qos.liveliness_lease_duration_ns,
                            "liveliness_alive": pub.liveliness_alive,
                            "liveliness_lost_count": pub.liveliness_lost_count,
                        } for pub in self._publishers.get(topic, ())),
                        "subscriptions": tuple({
                            "reliability": sub.qos.reliability.value,
                            "durability": sub.qos.durability.value,
                            "depth": sub.qos.depth,
                            "lifespan_ns": sub.qos.lifespan_ns,
                            "schema_name": sub.schema_name,
                            "schema_version": sub.schema_version,
                        } for sub in self._subscriptions.get(topic, ())),
                    },
                }
                for topic, message_type in self._topic_types.items()
            }
