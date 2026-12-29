"""Hardware-free regression and contract tests for the middleware."""
import math
import threading
import unittest

from middleware import (
    ActionRegistry, ActionStatus, Executor, LifecycleState, ManualClock, Metrics,
    MiddlewareContext, Node, NodeRegistry, ParameterStore, QoSProfile, ReliabilityPolicy, ServiceRegistry, ServiceTimeout,
    StateConflict, StateStore, TopicBus,
)
from middleware.messages import ImageFrame, MessageHeader, MotionCommand


class Stamped:
    def __init__(self, header):
        self.header = header


class MiddlewareTests(unittest.TestCase):
    def setUp(self):
        self.clock = ManualClock(1_000)
        self.bus = TopicBus(clock=self.clock)

    def _active_pair(self, callback, *, qos=None, message_type=int):
        producer = Node("producer", self.bus)
        consumer = Node("consumer", self.bus)
        publisher = producer.create_publisher("/test/value", message_type, qos=qos)
        subscription = consumer.create_subscription(
            "/test/value", message_type, callback, qos=qos
        )
        producer.configure()
        consumer.configure()
        producer.activate()
        consumer.activate()
        return producer, consumer, publisher, subscription

    def test_executor_drains_backlog_fairly_within_callback_budget(self):
        profile = QoSProfile(depth=4)
        writer_a = Node("writer_a", self.bus)
        writer_b = Node("writer_b", self.bus)
        reader_a = Node("reader_a", self.bus)
        reader_b = Node("reader_b", self.bus)
        pub_a = writer_a.create_publisher("/queue/a", int, qos=profile)
        pub_b = writer_b.create_publisher("/queue/b", int, qos=profile)
        events = []
        reader_a.create_subscription(
            "/queue/a", int, lambda value: events.append(("a", value)), qos=profile
        )
        reader_b.create_subscription(
            "/queue/b", int, lambda value: events.append(("b", value)), qos=profile
        )
        for node in (writer_a, writer_b, reader_a, reader_b):
            node.configure()
            node.activate()
        for value in (1, 2, 3):
            pub_a.publish(value)
            pub_b.publish(value)

        executor = Executor(self.bus)
        self.assertEqual(executor.spin_once(max_callbacks=6), 6)
        self.assertEqual(events, [
            ("a", 1), ("b", 1), ("a", 2),
            ("b", 2), ("a", 3), ("b", 3),
        ])

    def test_service_timeout_uses_the_context_injected_clock(self):
        context = MiddlewareContext(clock=self.clock)
        node = context.create_node("clocked_service")

        def slow_handler(value):
            self.clock.advance_ns(11)
            return value

        node.create_service("/clocked/slow", int, int, slow_handler)
        node.configure()
        node.activate()
        with self.assertRaises(ServiceTimeout):
            context.services.call("/clocked/slow", 7, timeout_s=1e-8)
        context.shutdown()

    def test_executor_isolates_health_check_failures(self):
        received = []
        _, _, publisher, _ = self._active_pair(received.append)
        publisher.publish(17)

        def fail_deadlines():
            raise RuntimeError("deadline checker failed")

        def fail_liveliness():
            raise RuntimeError("liveliness checker failed")

        self.bus.check_deadlines = fail_deadlines
        self.bus.check_liveliness = fail_liveliness

        class BrokenSupervisor:
            def check_health(self):
                raise RuntimeError("supervisor failed")

        errors = []
        executor = Executor(
            self.bus,
            supervisor=BrokenSupervisor(),
            error_handler=lambda task, error: errors.append(str(error)),
        )
        self.assertEqual(executor.spin_once(), 1)
        self.assertEqual(received, [17])
        self.assertEqual(
            errors,
            ["deadline checker failed", "liveliness checker failed", "supervisor failed"],
        )

    def test_reliable_publish_prunes_expired_queue_entries_before_backpressure(self):
        profile = QoSProfile(depth=1, lifespan_ns=10)
        writer = Node("expiry_writer", self.bus)
        reader = Node("expiry_reader", self.bus)
        publisher = writer.create_publisher("/expiry/data", int, qos=profile)
        subscription = reader.create_subscription(
            "/expiry/data", int, lambda _: None, qos=profile
        )
        writer.configure()
        reader.configure()
        writer.activate()
        reader.activate()

        self.assertEqual(publisher.publish(1), 1)
        self.clock.advance_ns(10)
        self.assertEqual(publisher.publish(2), 1)
        self.assertEqual(subscription.take(), 2)
        self.assertEqual(subscription.dropped, 1)

    def test_clock_dependencies_are_validated_at_construction(self):
        with self.assertRaises(TypeError):
            TopicBus(clock=object())
        with self.assertRaises(TypeError):
            ActionRegistry(clock=object())
        with self.assertRaises(TypeError):
            MiddlewareContext(clock=object())

    def test_context_provides_node_scoped_atomic_parameters(self):
        context = MiddlewareContext(clock=self.clock)
        camera = context.create_node("camera_node")
        lane = context.create_node("lane_node")
        camera.declare_parameter("fps", 60, validator=lambda value: value > 0)
        camera.declare_parameter("exposure", 100)
        lane.declare_parameter("fps", 30, validator=lambda value: value > 0)
        self.assertEqual(camera.get_parameter("fps"), 60)
        self.assertEqual(lane.get_parameter("fps"), 30)
        camera.set_parameters({"fps": 45, "exposure": 200})
        self.assertEqual(context.parameters.get("camera_node/fps"), 45)
        self.assertEqual(camera.get_parameter("exposure"), 200)
        camera.configure()
        camera.activate()
        with self.assertRaises(RuntimeError):
            camera.set_parameter("fps", 20)
        camera.deactivate()
        camera.set_parameter("fps", 20)
        self.assertEqual(camera.get_parameter("fps"), 20)
        context.shutdown()

    def test_context_integrates_node_services_actions_and_executor(self):
        context = MiddlewareContext(clock=self.clock)
        node = context.create_node("runtime_node")
        node.create_service("/runtime/add", int, int, lambda value: value + 1)
        def action(goal, action_context):
            yield "started"
            return goal + 5
        node.create_action("/runtime/action", int, str, int, action)
        node.configure()
        with self.assertRaises(LookupError):
            context.services.call("/runtime/add", 1)
        node.activate()
        self.assertEqual(context.services.call("/runtime/add", 1), 2)
        graph = context.graph()
        self.assertEqual(graph["nodes"][0]["services"], ("/runtime/add",))
        self.assertEqual(graph["nodes"][0]["actions"], ("/runtime/action",))
        self.assertTrue(graph["services"]["/runtime/add"]["enabled"])
        self.assertTrue(graph["actions"]["/runtime/action"]["enabled"])
        handle = context.actions.submit("/runtime/action", 10)
        self.assertEqual(context.executor.spin_once(), 1)
        self.assertEqual(handle.take_feedback(), ("started",))
        self.assertEqual(context.executor.spin_once(), 1)
        self.assertEqual(handle.status, ActionStatus.SUCCEEDED)
        self.assertEqual(handle.result, 15)
        node.deactivate()
        with self.assertRaises(LookupError):
            context.services.call("/runtime/add", 1)
        with self.assertRaises(LookupError):
            context.actions.submit("/runtime/action", 10)
        node.activate()
        node.shutdown()
        self.assertIs(context.nodes.get("runtime_node"), node)
        self.assertEqual(context.shutdown(), ())
        self.assertEqual(context.nodes.nodes(), ())
        with self.assertRaises(RuntimeError):
            context.create_node("after_shutdown")

    def test_node_deactivation_cancels_owned_action_goals(self):
        context = MiddlewareContext(clock=self.clock)
        node = context.create_node("action_lifecycle")
        def action(goal, action_context):
            yield "running"
            yield "next"
            return goal
        node.create_action("/lifecycle/action", int, str, int, action)
        node.configure()
        node.activate()
        handle = context.actions.submit("/lifecycle/action", 7)
        context.executor.spin_once()
        node.deactivate()
        context.executor.spin_once()
        self.assertEqual(handle.status, ActionStatus.CANCELED)
        node.shutdown()
        context.shutdown()

    def test_node_cleanup_survives_externally_removed_endpoint(self):
        context = MiddlewareContext(clock=self.clock)
        node = context.create_node("endpoint_owner")
        node.create_service("/owner/status", int, int, lambda value: value)
        node.configure()
        context.services.unregister("/owner/status")
        node.shutdown()
        self.assertEqual(node.state, LifecycleState.FINALIZED)
        self.assertTrue(any("set service" in item for item in node.cleanup_errors))
        context.shutdown()

    def test_node_shutdown_cancels_owned_action_goals(self):
        context = MiddlewareContext(clock=self.clock)
        node = context.create_node("action_owner")
        def action(goal, action_context):
            try:
                yield "running"
                yield "still-running"
            finally:
                pass
        node.create_action("/owned/action", int, str, int, action)
        node.configure()
        node.activate()
        handle = context.actions.submit("/owned/action", 1)
        context.executor.spin_once()
        node.shutdown()
        # Shutdown cancels an idle suspended goal synchronously; there is no
        # deferred executor step left to dispatch after Node resources close.
        self.assertEqual(context.executor.spin_once(), 0)
        self.assertEqual(handle.status, ActionStatus.CANCELED)
        context.shutdown()

    def test_qos_profiles_reject_invalid_bounds(self):
        for kwargs in (
            {"depth": 0}, {"max_age_ns": -1}, {"max_queue_age_ns": -1},
            {"max_consecutive_failures": 0}, {"max_sequence_sources": 0},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    QoSProfile(**kwargs)

    def test_publisher_is_gated_by_lifecycle(self):
        node = Node("publisher", self.bus)
        publisher = node.create_publisher("/test/value", int)
        with self.assertRaises(RuntimeError):
            publisher.publish(1)
        with self.assertRaises(AttributeError):
            publisher.enabled = True
        node.configure()
        node.activate()
        self.assertEqual(publisher.publish(2), 0)
        self.assertEqual(node.state, LifecycleState.ACTIVE)

    def test_latest_queue_drops_oldest(self):
        received = []
        _, _, publisher, sub = self._active_pair(received.append, qos=QoSProfile(depth=1, reliability=ReliabilityPolicy.BEST_EFFORT))
        publisher.publish(10)
        publisher.publish(20)
        self.assertEqual(sub.dropped, 1)
        self.assertEqual(Executor(self.bus).spin_once(), 1)
        self.assertEqual(received, [20])

    def test_drop_newest_policy(self):
        received = []
        _, _, publisher, sub = self._active_pair(
            received.append, qos=QoSProfile(depth=1, overflow="drop_newest", reliability=ReliabilityPolicy.BEST_EFFORT)
        )
        publisher.publish(10)
        publisher.publish(20)
        Executor(self.bus).spin_once()
        self.assertEqual(received, [10])
        self.assertEqual(sub.dropped, 1)

    def test_topic_names_and_types_are_enforced(self):
        with self.assertRaises(ValueError):
            self.bus.create_publisher("relative/topic", int)
        with self.assertRaises(ValueError):
            self.bus.create_publisher("/bad//topic", int)
        self.bus.create_publisher("/test/value", int)
        with self.assertRaises(TypeError):
            self.bus.create_publisher("/test/value", str)
        with self.assertRaises(TypeError):
            self.bus.publish("/test/value", "wrong type")
        with self.assertRaises(RuntimeError):
            self.bus.publish("/test/value", 1)

    def test_message_age_is_measured_from_source_timestamp(self):
        received = []
        _, _, publisher, sub = self._active_pair(
            received.append, qos=QoSProfile(depth=2, max_age_ns=50), message_type=Stamped
        )
        publisher.publish(Stamped(MessageHeader(timestamp_ns=900, sequence=1)))
        self.assertEqual(Executor(self.bus).spin_once(), 0)
        self.assertEqual(received, [])
        self.assertEqual(sub.dropped, 1)

    def test_future_timestamp_is_rejected_by_age_policy(self):
        received = []
        _, _, publisher, sub = self._active_pair(
            received.append, qos=QoSProfile(depth=2, max_age_ns=50), message_type=Stamped
        )
        publisher.publish(Stamped(MessageHeader(timestamp_ns=1100, sequence=1)))
        self.assertEqual(Executor(self.bus).spin_once(), 0)
        self.assertEqual(sub.dropped, 1)

    def test_freshness_policy_rejects_missing_or_malformed_header_timestamp(self):
        class BadStamped:
            header = type("Header", (), {"timestamp_ns": "not-an-int"})()
        received = []
        _, _, publisher, sub = self._active_pair(
            received.append, qos=QoSProfile(depth=1, max_age_ns=50), message_type=BadStamped
        )
        publisher.publish(BadStamped())
        self.assertEqual(Executor(self.bus).spin_once(), 0)
        self.assertEqual(received, [])
        self.assertEqual(sub.dropped, 1)

    def test_invalid_header_and_out_of_order_sequences_are_rejected(self):
        received = []
        _, _, publisher, sub = self._active_pair(
            received.append, qos=QoSProfile(depth=5, enforce_sequence=True),
            message_type=Stamped,
        )
        publisher.publish(Stamped(MessageHeader(1000, 1, source_node="camera", source_epoch="boot-a")))
        publisher.publish(Stamped(MessageHeader(1000, 3, source_node="camera", source_epoch="boot-a")))
        publisher.publish(Stamped(MessageHeader(1000, 2, source_node="camera", source_epoch="boot-a")))
        publisher.publish(Stamped(MessageHeader(1000, 3, source_node="camera", source_epoch="boot-a")))
        publisher.publish(Stamped(MessageHeader(1000, 4, source_node="camera", valid=False)))
        executor = Executor(self.bus)
        self.assertEqual(executor.spin_once(), 2)
        self.assertEqual(executor.spin_once(), 0)
        self.assertEqual([item.header.sequence for item in received], [1, 3])
        self.assertEqual(sub.dropped, 3)

    def test_sequence_policy_rejects_missing_source_epoch(self):
        received = []
        _, _, publisher, sub = self._active_pair(
            received.append, qos=QoSProfile(depth=1, enforce_sequence=True),
            message_type=Stamped,
        )
        publisher.publish(Stamped(MessageHeader(1000, 1, source_node="camera")))
        self.assertEqual(Executor(self.bus).spin_once(), 0)
        self.assertEqual(received, [])
        self.assertEqual(sub.dropped, 1)

    def test_sequence_tracking_replaces_old_epochs_and_bounds_sources(self):
        received = []
        _, _, publisher, sub = self._active_pair(
            received.append,
            qos=QoSProfile(depth=3, enforce_sequence=True, max_sequence_sources=1),
            message_type=Stamped,
        )
        publisher.publish(Stamped(MessageHeader(1000, 8, source_node="camera", source_epoch="boot-a")))
        publisher.publish(Stamped(MessageHeader(1000, 0, source_node="camera", source_epoch="boot-b")))
        publisher.publish(Stamped(MessageHeader(1000, 1, source_node="lidar", source_epoch="boot-a")))
        executor = Executor(self.bus)
        self.assertEqual(executor.spin_once(), 2)
        self.assertEqual(executor.spin_once(), 0)
        self.assertEqual([item.header.sequence for item in received], [8, 0])
        self.assertEqual(sub.dropped, 1)

    def test_sequence_epoch_allows_producer_restart(self):
        received = []
        _, _, publisher, sub = self._active_pair(
            received.append, qos=QoSProfile(depth=3, enforce_sequence=True),
            message_type=Stamped,
        )
        publisher.publish(Stamped(MessageHeader(1000, 10, source_node="camera", source_epoch="boot-a")))
        publisher.publish(Stamped(MessageHeader(1000, 0, source_node="camera", source_epoch="boot-b")))
        executor = Executor(self.bus)
        self.assertEqual(executor.spin_once(), 2)
        self.assertEqual(executor.spin_once(), 0)
        self.assertEqual([item.header.source_epoch for item in received], ["boot-a", "boot-b"])
        self.assertEqual(sub.dropped, 0)

    def test_queue_age_is_separate_from_source_age(self):
        received = []
        _, _, publisher, sub = self._active_pair(
            received.append, qos=QoSProfile(depth=1, max_queue_age_ns=10)
        )
        publisher.publish(7)
        self.clock.advance_ns(11)
        self.assertEqual(Executor(self.bus).spin_once(), 0)
        self.assertEqual(sub.dropped, 1)

    def test_callback_breaker_discards_pending_messages(self):
        producer = Node("producer", self.bus)
        consumer = Node("consumer", self.bus)
        publisher = producer.create_publisher("/test/breaker", int)
        sub = consumer.create_subscription(
            "/test/breaker", int,
            lambda _: (_ for _ in ()).throw(RuntimeError("broken")),
            QoSProfile(depth=3, max_consecutive_failures=1),
        )
        producer.configure()
        consumer.configure()
        producer.activate()
        consumer.activate()
        publisher.publish(1)
        publisher.publish(2)
        executor = Executor(self.bus)
        self.assertEqual(executor.spin_once(), 1)
        self.assertEqual(executor.callback_errors, 1)
        self.assertFalse(sub.enabled)
        self.assertEqual(sub.dropped, 1)
        self.assertEqual(len(sub._queue), 0)

    def test_node_reactivation_resets_subscription_breaker(self):
        attempts, received = [], []
        producer = Node("producer", self.bus)
        consumer = Node("consumer", self.bus)
        publisher = producer.create_publisher("/reactivate/value", int)
        def callback(value):
            attempts.append(value)
            if len(attempts) == 1:
                raise RuntimeError("first attempt fails")
            received.append(value)
        sub = consumer.create_subscription(
            "/reactivate/value", int, callback,
            QoSProfile(max_consecutive_failures=1),
        )
        for node in (producer, consumer):
            node.configure()
            node.activate()
        publisher.publish(1)
        Executor(self.bus).spin_once()
        self.assertFalse(sub.enabled)
        consumer.deactivate()
        consumer.activate()
        self.assertTrue(sub.enabled)
        self.assertEqual(sub.consecutive_failures, 0)
        publisher.publish(2)
        Executor(self.bus).spin_once()
        self.assertEqual(received, [2])
        producer.shutdown()
        consumer.shutdown()

    def test_callback_failure_does_not_starve_other_subscribers(self):
        received = []
        producer = Node("producer", self.bus)
        bad = Node("bad", self.bus)
        good = Node("good", self.bus)
        publisher = producer.create_publisher("/test/value", int)
        bad_sub = bad.create_subscription(
            "/test/value", int, lambda _: (_ for _ in ()).throw(RuntimeError("boom")),
            QoSProfile(max_consecutive_failures=1),
        )
        good.create_subscription("/test/value", int, received.append)
        for node in (producer, bad, good):
            node.configure()
            node.activate()
        publisher.publish(1)
        self.assertEqual(Executor(self.bus).spin_once(), 2)
        self.assertEqual(received, [1])
        self.assertEqual(bad_sub.callback_errors, 1)
        self.assertFalse(bad_sub.enabled)

    def test_foreign_subscription_cannot_be_removed_from_another_bus(self):
        other_bus = TopicBus(clock=self.clock)
        other = other_bus.subscribe("/same/topic", int, lambda _: None)
        self.assertFalse(self.bus.unsubscribe(other))
        self.assertFalse(other.closed)
        self.assertEqual(other_bus.subscriptions(), (other,))

    def test_topic_type_lives_until_last_publisher_and_subscription_close(self):
        node = Node("owner", self.bus)
        publisher = node.create_publisher("/ephemeral/topic", int)
        node.configure()
        node.activate()
        self.assertIn("/ephemeral/topic", self.bus._topic_types)
        node.shutdown()
        self.assertNotIn("/ephemeral/topic", self.bus._topic_types)
        with self.assertRaises(RuntimeError):
            publisher.publish(1)

    def test_activation_failure_rolls_back_node_resources_once(self):
        class FailingNode(Node):
            def __init__(self, name, bus):
                super().__init__(name, bus)
                self.shutdown_calls = 0
            def on_shutdown(self):
                self.shutdown_calls += 1
            def on_activate(self):
                raise RuntimeError("partial startup")
        node = FailingNode("partial", self.bus)
        node.create_publisher("/partial/output", int)
        node.create_subscription("/partial/input", int, lambda _: None)
        node.configure()
        with self.assertRaises(RuntimeError):
            node.activate()
        self.assertEqual(node.state, LifecycleState.ERROR)
        self.assertEqual(node.shutdown_calls, 1)
        self.assertEqual(node.publishers, ())
        self.assertEqual(node.subscriptions, ())
        self.assertEqual(self.bus.subscriptions(), ())
        node.shutdown()
        self.assertEqual(node.shutdown_calls, 1)

    def test_unsubscribe_counts_pending_messages_as_dropped(self):
        received = []
        _, consumer, publisher, sub = self._active_pair(received.append)
        publisher.publish(9)
        consumer.shutdown()
        self.assertEqual(sub.dropped, 1)
        self.assertTrue(sub.closed)

    def test_node_shutdown_unregisters_subscriptions(self):
        received = []
        producer, consumer, publisher, sub = self._active_pair(received.append)
        self.assertEqual(len(self.bus.subscriptions()), 1)
        consumer.shutdown()
        self.assertTrue(sub.closed)
        self.assertEqual(len(self.bus.subscriptions()), 0)
        self.assertEqual(publisher.publish(4), 0)
        self.assertEqual(Executor(self.bus).spin_once(), 0)
        self.assertEqual(received, [])
        producer.shutdown()

    def test_node_names_are_strict_identifiers(self):
        with self.assertRaises(ValueError):
            Node("camera node", self.bus)
        with self.assertRaises(ValueError):
            Node("camera/node", self.bus)

    def test_subscription_activation_cannot_bypass_node_lifecycle(self):
        node = Node("subscriber", self.bus)
        subscription = node.create_subscription("/lifecycle/input", int, lambda _: None)
        with self.assertRaises(AttributeError):
            subscription.enabled = True
        self.assertFalse(subscription.enabled)
        node.configure()
        node.activate()
        self.assertTrue(subscription.enabled)
        node.shutdown()

    def test_active_node_rejects_late_entity_creation(self):
        node = Node("active", self.bus)
        node.configure()
        node.activate()
        with self.assertRaises(RuntimeError):
            node.create_publisher("/late", int)

    def test_failed_activation_leaves_entities_disabled(self):
        class FailingNode(Node):
            def on_activate(self):
                raise RuntimeError("startup failure")
        node = FailingNode("broken", self.bus)
        publisher = node.create_publisher("/test/value", int)
        node.configure()
        with self.assertRaises(RuntimeError):
            node.activate()
        self.assertEqual(node.state, LifecycleState.ERROR)
        self.assertFalse(publisher.enabled)

    def test_manual_clock_is_monotonic(self):
        self.clock.advance_ns(25)
        self.assertEqual(self.clock.now_ns(), 1025)
        with self.assertRaises(ValueError):
            self.clock.set_ns(1000)

    def test_parameter_schema_rejects_invalid_validator_and_limits(self):
        with self.assertRaises(ValueError):
            ParameterStore(listener_error_limit=1.5)
        store = ParameterStore()
        with self.assertRaises(TypeError):
            store.declare("camera/gain", 1, validator=42)
        with self.assertRaises(ValueError):
            store.set_many({"../escape": 1})

    def test_parameter_batch_is_atomic_and_snapshot_isolated(self):
        store = ParameterStore()
        store.declare("camera/gain", 1, validator=lambda value: isinstance(value, int))
        store.declare("camera/exposure", 10, validator=lambda value: value > 0)
        store.declare("camera/controls", {"gain": 1}, validator=lambda value: isinstance(value, dict))
        before = store.version
        with self.assertRaises(ValueError):
            store.set_many({"camera/gain": 2, "camera/exposure": -1})
        self.assertEqual(store.get("camera/gain"), 1)
        self.assertEqual(store.version, before)
        version = store.set_many({"camera/gain": 2, "camera/exposure": 20})
        self.assertEqual(version, before + 1)
        _, snapshot = store.snapshot()
        snapshot["camera/controls"]["gain"] = 100
        self.assertEqual(store.get("camera/gain"), 2)
        self.assertEqual(store.get("camera/controls")["gain"], 1)

    def test_parameter_observers_receive_isolated_snapshots(self):
        store = ParameterStore()
        store.declare("vision/settings", {"gain": 1})
        observed = []
        store.add_listener(lambda _version, snapshot: snapshot["vision/settings"].update(gain=99))
        store.add_listener(lambda _version, snapshot: observed.append(snapshot["vision/settings"]["gain"]))
        store.set("vision/settings", {"gain": 2})
        self.assertEqual(observed, [2])
        self.assertEqual(store.get("vision/settings")["gain"], 2)

    def test_parameter_listener_failure_does_not_rollback_commit(self):
        store = ParameterStore()
        store.declare("control/kp", 1.0)
        store.add_listener(lambda *_: (_ for _ in ()).throw(RuntimeError("observer")))
        store.set("control/kp", 2.0)
        self.assertEqual(store.get("control/kp"), 2.0)
        self.assertEqual(len(store.listener_errors), 1)

    def test_state_store_bounds_key_cardinality(self):
        state = StateStore(max_keys=1)
        state.update({"lane": 1})
        with self.assertRaises(RuntimeError):
            state.update({"speed": 2})
        self.assertEqual(state.snapshot()[1], {"lane": 1})

    def test_state_store_rejects_boolean_version(self):
        state = StateStore()
        state.update({"mode": "city"})
        with self.assertRaises(ValueError):
            state.update({"mode": "race"}, expected_version=True)

    def test_state_store_optimistic_concurrency(self):
        state = StateStore()
        version = state.update({"lane": {"confidence": 0.9}})
        self.assertEqual(state.get("lane")["confidence"], 0.9)
        with self.assertRaises(StateConflict):
            state.update({"speed": 1}, expected_version=version - 1)
        self.assertEqual(state.version, version)

    def test_service_request_and_response_contracts(self):
        services = ServiceRegistry()
        services.register("/system/add", int, int, lambda value: value + 1)
        self.assertEqual(services.call("/system/add", 4), 5)
        with self.assertRaises(TypeError):
            services.call("/system/add", "4")
        with self.assertRaises(LookupError):
            services.call("/missing", 1)

    def test_service_rejects_non_normalized_names(self):
        with self.assertRaises(ValueError):
            ServiceRegistry().register("/system//status", int, int, lambda x: x)

    def test_service_deadline_is_reported_after_synchronous_handler(self):
        import time
        services = ServiceRegistry()
        services.register("/slow", int, int, lambda value: (time.sleep(0.02), value)[1])
        with self.assertRaises(ServiceTimeout):
            services.call("/slow", 1, timeout_s=0.001)

    def test_action_feedback_result_cancel_and_expiry(self):
        actions = ActionRegistry(clock=self.clock)
        def execute(goal, context):
            yield goal + 1
            yield goal + 2
            return goal + 3
        actions.register("/motion/demo", int, int, int, execute)
        handle = actions.submit("/motion/demo", 10)
        actions.spin_once()
        self.assertEqual(handle.status, ActionStatus.RUNNING)
        self.assertEqual(handle.take_feedback(), (11,))
        actions.spin_once()
        self.assertEqual(handle.take_feedback(), (12,))
        actions.spin_once()
        self.assertEqual(handle.status, ActionStatus.SUCCEEDED)
        self.assertEqual(handle.result, 13)
        self.assertFalse(handle.cancel())

        import threading
        canceled = actions.submit("/motion/demo", 1)
        cancellation = threading.Thread(target=canceled.cancel)
        cancellation.start()
        cancellation.join(timeout=1)
        self.assertFalse(cancellation.is_alive())
        actions.spin_once()
        self.assertEqual(canceled.status, ActionStatus.CANCELED)

        expired = actions.submit("/motion/demo", 1, timeout_ns=5)
        self.clock.advance_ns(5)
        actions.spin_once()
        self.assertEqual(expired.status, ActionStatus.EXPIRED)

    def test_action_scheduler_is_fair_when_goal_count_exceeds_step_budget(self):
        actions = ActionRegistry(clock=self.clock, max_active_goals=8)
        advanced = []
        def handler(goal, context):
            advanced.append(goal)
            yield goal
            return goal
        actions.register("/fair", int, int, int, handler)
        handles = [actions.submit("/fair", index) for index in range(4)]
        for _ in range(4):
            actions.spin_once(max_steps=1)
        self.assertEqual(advanced, [0, 1, 2, 3])
        self.assertTrue(all(handle.status == ActionStatus.RUNNING for handle in handles))

    def test_action_rejects_blocking_non_generator_handler(self):
        actions = ActionRegistry()
        with self.assertRaises(TypeError):
            actions.register("/blocking", int, int, int, lambda goal, context: goal)

    def test_action_rejects_non_normalized_endpoint_names(self):
        actions = ActionRegistry()
        with self.assertRaises(ValueError):
            actions.register("/motion//run", int, int, int, lambda *_: 1)

    def test_action_deadline_is_rechecked_after_a_generator_step(self):
        actions = ActionRegistry(clock=self.clock)
        def late_action(goal, context):
            context.clock.advance_ns(5)
            yield "too late"
            return goal
        actions.register("/late", int, str, int, late_action)
        handle = actions.submit("/late", 1, timeout_ns=5)
        actions.spin_once()
        self.assertEqual(handle.status, ActionStatus.EXPIRED)
        self.assertEqual(handle.take_feedback(), ())

    def test_action_cancellation_during_step_discards_feedback(self):
        actions = ActionRegistry(clock=self.clock)
        holder = {}
        def cancel_during_step(goal, context):
            holder["handle"].cancel()
            yield "must not publish"
            return goal
        actions.register("/cancel_during_step", int, str, int, cancel_during_step)
        holder["handle"] = actions.submit("/cancel_during_step", 1)
        actions.spin_once()
        self.assertEqual(holder["handle"].status, ActionStatus.CANCELED)
        self.assertEqual(holder["handle"].take_feedback(), ())

    def test_action_invalid_feedback_fails_goal(self):
        actions = ActionRegistry(clock=self.clock)
        def invalid_feedback(*_):
            yield 123
            return 1
        actions.register("/bad", int, str, int, invalid_feedback)
        handle = actions.submit("/bad", 1)
        actions.spin_once()
        self.assertEqual(handle.status, ActionStatus.FAILED)
        self.assertIn("TypeError", handle.error)

    def test_action_scheduler_rejects_invalid_step_budget(self):
        actions = ActionRegistry(clock=self.clock)
        with self.assertRaises(ValueError):
            actions.spin_once(max_steps=0)

    def test_action_terminal_history_is_bounded(self):
        actions = ActionRegistry(clock=self.clock, history_limit=2)
        def quick_action(goal, context):
            if False:
                yield None
            return goal
        actions.register("/history", int, int, int, quick_action)
        first = actions.submit("/history", 1)
        actions.spin_once()
        second = actions.submit("/history", 2)
        actions.spin_once()
        third = actions.submit("/history", 3)
        actions.spin_once()
        self.assertEqual(first.status, ActionStatus.SUCCEEDED)
        self.assertIsNone(actions.get(first.goal_id))
        self.assertIs(actions.get(second.goal_id), second)
        self.assertIs(actions.get(third.goal_id), third)

    def test_action_goal_count_is_bounded(self):
        actions = ActionRegistry(clock=self.clock, max_active_goals=1)
        def long_action(*_):
            yield "working"
            yield "still working"
            return 1
        actions.register("/bounded", int, str, int, long_action)
        actions.submit("/bounded", 1)
        with self.assertRaises(RuntimeError):
            actions.submit("/bounded", 2)

    def test_motion_command_expires_at_deadline(self):
        command = MotionCommand(MessageHeader(10, 1), 0, 1, 0, "test", 20)
        self.assertTrue(command.is_fresh(19))
        self.assertFalse(command.is_fresh(20))
        self.assertFalse(MotionCommand(
            MessageHeader(10, 2, valid=False), 0, 1, 0, "invalid", 20
        ).is_fresh(15))
        with self.assertRaises(ValueError):
            command.is_fresh(True)

    def test_message_contracts_reject_invalid_values(self):
        with self.assertRaises(ValueError):
            MessageHeader(timestamp_ns=-1, sequence=0)
        with self.assertRaises(ValueError):
            ImageFrame(MessageHeader(1, 1), 0, 10, 3, "rgb8", object())
        with self.assertRaises(ValueError):
            MotionCommand(MessageHeader(10, 1), math.nan, 0, 0, "bad", 20)
        with self.assertRaises(ValueError):
            MotionCommand(MessageHeader(10, 1), 0, 0, 0, "expired", 9)

    def test_timer_coalesces_missed_ticks_without_catch_up_burst(self):
        received = []
        executor = Executor(self.bus)
        timer = executor.add_timer(10, received.append)
        self.assertEqual(executor.spin_once(), 0)
        self.clock.advance_ns(10)
        self.assertEqual(executor.spin_once(), 1)
        self.assertEqual(received[0].missed_periods, 0)
        self.clock.advance_ns(35)
        self.assertEqual(executor.spin_once(), 1)
        self.assertEqual(received[1].missed_periods, 2)
        self.assertEqual(timer.missed_periods, 2)
        self.assertEqual(timer.next_due_ns, 1050)

    def test_executor_rejects_invalid_time_budget(self):
        executor = Executor(self.bus)
        with self.assertRaises(ValueError):
            executor.spin_once(max_duration_ns=1.5)
        with self.assertRaises(ValueError):
            executor.spin_once(max_duration_ns=True)

    def test_executor_rotates_after_last_dispatched_subscription(self):
        received_a, received_b = [], []
        producer = Node("producer", self.bus)
        consumer_a = Node("consumer_a", self.bus)
        consumer_b = Node("consumer_b", self.bus)
        publisher = producer.create_publisher("/fair/topic", int)
        consumer_a.create_subscription("/fair/topic", int, received_a.append)
        consumer_b.create_subscription("/fair/topic", int, received_b.append)
        for node in (producer, consumer_a, consumer_b):
            node.configure()
            node.activate()
        publisher.publish(1)
        executor = Executor(self.bus)
        self.assertEqual(executor.spin_once(max_callbacks=1), 1)
        self.assertEqual(executor.spin_once(max_callbacks=1), 1)
        self.assertEqual(received_a, [1])
        self.assertEqual(received_b, [1])

    def test_executor_bounds_timers_and_does_not_close_foreign_timer(self):
        executor = Executor(self.bus, max_timers=1)
        timer = executor.add_timer(10, lambda _: None)
        with self.assertRaises(RuntimeError):
            executor.add_timer(10, lambda _: None)
        foreign = Executor(self.bus).add_timer(10, lambda _: None)
        self.assertFalse(executor.remove_timer(foreign))
        self.assertFalse(foreign.closed)
        self.assertTrue(executor.remove_timer(timer))
        self.assertTrue(timer.closed)

    def test_timer_callback_error_is_contained(self):
        executor = Executor(self.bus)
        timer = executor.add_timer(1, lambda _: (_ for _ in ()).throw(RuntimeError("timer")))
        self.clock.advance_ns(1)
        self.assertEqual(executor.spin_once(), 1)
        self.assertEqual(timer.callback_errors, 1)
        self.assertEqual(executor.callback_errors, 1)

    def test_timer_failure_breaker_and_error_handler(self):
        errors = []
        executor = Executor(self.bus, error_handler=lambda task, error: errors.append(str(error)))
        timer = executor.add_timer(
            1, lambda _: (_ for _ in ()).throw(RuntimeError("periodic failure")),
            max_consecutive_failures=2,
        )
        self.clock.advance_ns(1)
        executor.spin_once()
        self.clock.advance_ns(1)
        executor.spin_once()
        self.assertFalse(timer.enabled)
        self.assertEqual(timer.callback_errors, 2)
        self.assertEqual(len(errors), 2)

    def test_context_automatically_instruments_runtime_services_topics_actions_and_timers(self):
        context = MiddlewareContext(clock=self.clock)
        producer = context.create_node("metrics_producer")
        consumer = context.create_node("metrics_consumer")
        received = []
        publisher = producer.create_publisher("/metrics/data", int)
        consumer.create_subscription("/metrics/data", int, received.append)
        producer.create_service("/metrics/add", int, int, lambda value: value + 1)

        def action(goal, action_context):
            yield "started"
            return goal + 1

        producer.create_action("/metrics/action", int, str, int, action)
        producer.create_timer(5, lambda _event: None)
        context.start()

        publisher.publish(5)
        self.assertEqual(context.services.call("/metrics/add", 10), 11)
        handle = context.actions.submit("/metrics/action", 20)
        self.clock.advance_ns(5)
        context.executor.spin_once(max_callbacks=8)
        context.executor.spin_once(max_callbacks=8)

        metrics = context.graph()["metrics"]
        self.assertEqual(received, [5])
        self.assertEqual(handle.status, ActionStatus.SUCCEEDED)
        self.assertEqual(metrics["counters"]["topic.messages_published"], 1)
        self.assertEqual(metrics["counters"]["topic.samples_delivered"], 1)
        self.assertEqual(metrics["counters"]["service.calls"], 1)
        self.assertEqual(metrics["counters"]["action.goals_submitted"], 1)
        self.assertEqual(metrics["counters"]["action.steps"], 2)
        self.assertEqual(metrics["counters"]["action.goals_succeeded"], 1)
        self.assertEqual(metrics["counters"]["timer.callbacks_fired"], 1)
        self.assertGreaterEqual(metrics["counters"]["executor.spin_calls"], 2)
        self.assertIn("executor.spin_duration_ns", metrics["summaries_ns"])
        self.assertEqual(metrics["gauges"]["action.active_goals"], 0)
        context.shutdown()

    def test_node_registry_and_metrics(self):
        registry = NodeRegistry()
        node = Node("camera", self.bus)
        registry.add(node)
        with self.assertRaises(ValueError):
            registry.add(Node("camera", self.bus))
        self.assertEqual(registry.snapshot()[0]["name"], "camera")
        registry.remove(node)
        metrics = Metrics(sample_window=2, max_series=2)
        metrics.increment("frames")
        metrics.observe_ns("latency", 10)
        metrics.observe_ns("latency", 20)
        metrics.observe_ns("latency", 30)
        with self.assertRaises(RuntimeError):
            metrics.increment("unexpected_dynamic_label")
        with self.assertRaises(ValueError):
            metrics.observe_ns("latency", float("nan"))
        with self.assertRaises(ValueError):
            metrics.increment("frames", -1)
        snap = metrics.snapshot()
        self.assertEqual(snap["counters"]["frames"], 1)
        self.assertEqual(snap["samples_ns"]["latency"], (20, 30))
        self.assertEqual(snap["summaries_ns"]["latency"]["p50_ns"], 20)
        self.assertEqual(snap["summaries_ns"]["latency"]["p95_ns"], 30)

        self.assertFalse(metrics.try_increment("dynamic_metric"))
        self.assertEqual(metrics.snapshot()["dropped_measurements"], 1)


    def test_executor_serializes_concurrent_spin_calls(self):
        profile = QoSProfile(depth=2)
        received = []
        callback_started = threading.Event()
        release_callback = threading.Event()
        second_spin_started = threading.Event()
        second_spin_finished = threading.Event()
        state_lock = threading.Lock()
        active_callbacks = 0
        max_active_callbacks = 0

        def callback(value):
            nonlocal active_callbacks, max_active_callbacks
            with state_lock:
                active_callbacks += 1
                max_active_callbacks = max(max_active_callbacks, active_callbacks)
            try:
                if value == 1:
                    callback_started.set()
                    release_callback.wait(2.0)
                received.append(value)
            finally:
                with state_lock:
                    active_callbacks -= 1

        _, _, publisher, _ = self._active_pair(callback, qos=profile)
        publisher.publish(1)
        publisher.publish(2)
        executor = Executor(self.bus)
        first = threading.Thread(target=executor.spin_once)
        first.start()
        self.assertTrue(callback_started.wait(1.0))

        def second_spin():
            second_spin_started.set()
            executor.spin_once()
            second_spin_finished.set()

        second = threading.Thread(target=second_spin)
        second.start()
        self.assertTrue(second_spin_started.wait(1.0))
        self.assertFalse(second_spin_finished.wait(0.05))
        with state_lock:
            self.assertEqual(active_callbacks, 1)

        release_callback.set()
        first.join(1.0)
        second.join(1.0)
        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertTrue(second_spin_finished.is_set())
        self.assertEqual(max_active_callbacks, 1)
        self.assertEqual(received, [1, 2])

    def test_executor_rejects_recursive_spin_from_callback(self):
        errors = []
        executor = Executor(self.bus, error_handler=lambda task, error: errors.append(str(error)))
        _, _, publisher, _ = self._active_pair(
            lambda value: executor.spin_once()
        )
        publisher.publish(1)

        self.assertEqual(executor.spin_once(), 1)
        self.assertEqual(errors, ["Executor.spin_once cannot be re-entered"])
        self.assertEqual(executor.callback_errors, 1)

    def test_node_deactivation_waits_for_inflight_service_handler(self):
        context = MiddlewareContext(clock=self.clock)
        handler_started = threading.Event()
        release_handler = threading.Event()
        handler_finished = threading.Event()
        resource_released = threading.Event()
        observations = []

        class ServiceNode(Node):
            def on_deactivate(self):
                resource_released.set()

        node = context.create_node("service_drain", node_class=ServiceNode)
        def handler(request):
            handler_started.set()
            release_handler.wait(2.0)
            observations.append(resource_released.is_set())
            handler_finished.set()
            return request + 1

        node.create_service("/service_drain/slow", int, int, handler)
        node.configure()
        node.activate()
        call_results = []
        call_errors = []
        caller = threading.Thread(
            target=lambda: self._capture_service_call(
                context, "/service_drain/slow", call_results, call_errors
            )
        )
        caller.start()
        self.assertTrue(handler_started.wait(1.0))

        deactivated = threading.Event()
        deactivator = threading.Thread(
            target=lambda: (node.deactivate(), deactivated.set())
        )
        deactivator.start()
        self.assertFalse(deactivated.wait(0.05))
        self.assertFalse(resource_released.is_set())
        self.assertEqual(context.services.describe()["/service_drain/slow"]["active_calls"], 1)

        release_handler.set()
        caller.join(1.0)
        deactivator.join(1.0)
        self.assertFalse(caller.is_alive())
        self.assertFalse(deactivator.is_alive())
        self.assertTrue(handler_finished.is_set())
        self.assertEqual(observations, [False])
        self.assertEqual(call_errors, [])
        self.assertEqual(call_results, [8])
        self.assertTrue(resource_released.is_set())
        self.assertEqual(node.state, LifecycleState.INACTIVE)
        with self.assertRaises(LookupError):
            context.services.call("/service_drain/slow", 7)
        context.shutdown()

    @staticmethod
    def _capture_service_call(context, name, results, errors):
        try:
            results.append(context.services.call(name, 7, timeout_s=2.0))
        except Exception as exc:
            errors.append(exc)

if __name__ == "__main__":
    unittest.main()
