"""ROS 2-inspired QoS contract tests for local robot transport."""

import unittest

from middleware import (
    Executor,
    LivelinessPolicy,
    ManualClock,
    MiddlewareContext,
    QoSIncompatibleError,
    QoSProfile,
    qos_compatibility,
)


class QoSLivelinessTests(unittest.TestCase):
    def test_deadline_miss_is_reported_when_stream_stalls(self):
        clock = ManualClock(100)
        runtime = MiddlewareContext(clock=clock)
        source = runtime.create_node("deadline_source")
        consumer = runtime.create_node("deadline_consumer")
        publisher = source.create_publisher(
            "/deadline/data", int, qos=QoSProfile(deadline_ns=10)
        )
        subscription = consumer.create_subscription(
            "/deadline/data", int, lambda _: None,
            qos=QoSProfile(deadline_ns=10),
        )
        source.configure()
        consumer.configure()
        source.activate()
        consumer.activate()

        publisher.publish(1)
        runtime.executor.spin_once()
        clock.advance_ns(11)
        runtime.executor.spin_once()
        self.assertEqual(subscription.deadline_misses, 1)
        self.assertEqual(publisher.deadline_misses, 1)
        self.assertEqual(runtime.graph()["topics"]["/deadline/data"]["publisher_deadline_misses"], 1)
        self.assertEqual(runtime.graph()["topics"]["/deadline/data"]["qos"]["publishers"][0]["deadline_misses"], 1)
        self.assertIn(
            "publisher_deadline_missed",
            {event.event_type for event in runtime.journal.snapshot()},
        )
        runtime.shutdown()


    def test_publisher_deadline_starts_at_activation_without_first_sample(self):
        clock = ManualClock(50)
        runtime = MiddlewareContext(clock=clock)
        node = runtime.create_node("silent_publisher")
        publisher = node.create_publisher(
            "/deadline/silent", int, qos=QoSProfile(deadline_ns=10)
        )
        node.configure()
        node.activate()
        clock.advance_ns(10)
        runtime.executor.spin_once()
        self.assertEqual(publisher.deadline_misses, 1)
        self.assertEqual(
            runtime.graph()["topics"]["/deadline/silent"]["qos"]["publishers"][0]["deadline_misses"],
            1,
        )
        runtime.shutdown()

    def test_late_sample_counts_elapsed_deadline_intervals(self):
        clock = ManualClock(100)
        runtime = MiddlewareContext(clock=clock)
        source = runtime.create_node("late_source")
        consumer = runtime.create_node("late_consumer")
        publisher = source.create_publisher(
            "/deadline/late", int, qos=QoSProfile(deadline_ns=10)
        )
        subscription = consumer.create_subscription(
            "/deadline/late", int, lambda _: None,
            qos=QoSProfile(deadline_ns=10),
        )
        source.configure()
        consumer.configure()
        source.activate()
        consumer.activate()
        publisher.publish(1)
        runtime.executor.spin_once()

        clock.advance_ns(25)
        publisher.publish(2)
        self.assertEqual(subscription.deadline_misses, 2)
        self.assertEqual(publisher.deadline_misses, 2)
        runtime.shutdown()


    def test_publisher_lifespan_expires_queued_samples(self):
        clock = ManualClock(100)
        runtime = MiddlewareContext(clock=clock)
        source = runtime.create_node("lifespan_source")
        consumer = runtime.create_node("lifespan_consumer")
        publisher = source.create_publisher(
            "/lifespan/data", int, qos=QoSProfile(lifespan_ns=10)
        )
        received = []
        subscription = consumer.create_subscription(
            "/lifespan/data", int, received.append
        )
        source.configure()
        consumer.configure()
        source.activate()
        consumer.activate()

        publisher.publish(7)
        clock.advance_ns(10)
        runtime.executor.spin_once()
        self.assertEqual(received, [])
        self.assertEqual(subscription.dropped, 1)
        runtime.shutdown()

    def test_transient_local_history_does_not_replay_expired_samples(self):
        clock = ManualClock(100)
        runtime = MiddlewareContext(clock=clock)
        source = runtime.create_node("lifespan_writer")
        publisher = source.create_publisher(
            "/lifespan/latched",
            int,
            qos=QoSProfile(depth=2, durability="transient_local", lifespan_ns=10),
        )
        source.configure()
        source.activate()
        publisher.publish(9)
        clock.advance_ns(11)

        consumer = runtime.create_node("late_lifespan_reader")
        received = []
        subscription = consumer.create_subscription(
            "/lifespan/latched",
            int,
            received.append,
            qos=QoSProfile(depth=2, durability="transient_local"),
        )
        consumer.configure()
        consumer.activate()
        runtime.executor.spin_once()
        self.assertEqual(received, [])
        self.assertEqual(subscription.dropped, 1)
        runtime.shutdown()

    def test_subscriber_lifespan_can_be_stricter_than_publisher(self):
        clock = ManualClock(100)
        runtime = MiddlewareContext(clock=clock)
        source = runtime.create_node("lifespan_writer")
        consumer = runtime.create_node("short_lived_reader")
        publisher = source.create_publisher(
            "/lifespan/short", int, qos=QoSProfile(lifespan_ns=100)
        )
        received = []
        subscription = consumer.create_subscription(
            "/lifespan/short", int, received.append,
            qos=QoSProfile(lifespan_ns=5),
        )
        source.configure()
        consumer.configure()
        source.activate()
        consumer.activate()
        publisher.publish(11)
        clock.advance_ns(6)
        runtime.executor.spin_once()
        self.assertEqual(received, [])
        self.assertEqual(subscription.dropped, 1)
        runtime.shutdown()

    def test_manual_liveliness_lease_detects_a_stalled_publisher(self):
        clock = ManualClock(1_000)
        runtime = MiddlewareContext(clock=clock)
        node = runtime.create_node("manual_sensor")
        publisher = node.create_publisher(
            "/sensor/heartbeat",
            int,
            qos=QoSProfile(
                liveliness=LivelinessPolicy.MANUAL_BY_TOPIC,
                liveliness_lease_duration_ns=10,
            ),
        )
        node.configure()
        node.activate()
        self.assertTrue(publisher.liveliness_alive)

        clock.advance_ns(10)
        runtime.executor.spin_once()
        self.assertFalse(publisher.liveliness_alive)
        self.assertEqual(publisher.liveliness_lost_count, 1)

        self.assertTrue(publisher.assert_liveliness())
        self.assertTrue(publisher.liveliness_alive)
        self.assertFalse(publisher.assert_liveliness())
        runtime.shutdown()

    def test_automatic_liveliness_is_renewed_by_live_executor(self):
        clock = ManualClock(100)
        runtime = MiddlewareContext(clock=clock)
        node = runtime.create_node("automatic_sensor")
        publisher = node.create_publisher(
            "/sensor/automatic",
            int,
            qos=QoSProfile(liveliness_lease_duration_ns=5),
        )
        node.configure()
        node.activate()
        clock.advance_ns(50)
        runtime.executor.spin_once()
        self.assertTrue(publisher.liveliness_alive)
        self.assertEqual(publisher.liveliness_lost_count, 0)
        runtime.shutdown()

    def test_deadline_and_liveliness_request_offer_compatibility(self):
        offered = QoSProfile(
            deadline_ns=10,
            liveliness=LivelinessPolicy.MANUAL_BY_TOPIC,
            liveliness_lease_duration_ns=10,
        )
        requested = QoSProfile(
            deadline_ns=20,
            liveliness=LivelinessPolicy.MANUAL_BY_TOPIC,
            liveliness_lease_duration_ns=20,
        )
        self.assertEqual(qos_compatibility(offered, requested), (True, ()))
        incompatible = QoSProfile(
            deadline_ns=5,
            liveliness=LivelinessPolicy.MANUAL_BY_TOPIC,
            liveliness_lease_duration_ns=5,
        )
        compatible, reasons = qos_compatibility(offered, incompatible)
        self.assertFalse(compatible)
        self.assertTrue(any("deadline" in reason for reason in reasons))

        automatic = QoSProfile(deadline_ns=10, liveliness_lease_duration_ns=10)
        compatible, reasons = qos_compatibility(automatic, requested)
        self.assertFalse(compatible)
        self.assertTrue(any("liveliness" in reason for reason in reasons))

    def test_endpoint_creation_rejects_incompatible_liveliness(self):
        runtime = MiddlewareContext(clock=ManualClock(1))
        source = runtime.create_node("qos_source")
        consumer = runtime.create_node("qos_consumer")
        source.create_publisher(
            "/qos/liveliness",
            int,
            qos=QoSProfile(liveliness=LivelinessPolicy.AUTOMATIC),
        )
        with self.assertRaises(QoSIncompatibleError):
            consumer.create_subscription(
                "/qos/liveliness",
                int,
                lambda _: None,
                qos=QoSProfile(liveliness=LivelinessPolicy.MANUAL_BY_TOPIC),
            )
        runtime.shutdown()


if __name__ == "__main__":
    unittest.main()
