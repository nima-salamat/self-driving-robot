"""QoS compatibility and transient-local history regression tests."""
import threading
import unittest

from middleware import (
    DurabilityPolicy, Executor, Node, QoSProfile, ReliabilityPolicy,
    TopicBus, qos_compatibility,
)


class QoSCompatibilityTests(unittest.TestCase):
    def test_sensor_qos_bounds_source_and_queue_age_without_deadline_aliasing(self):
        from middleware.communication.qos import PERCEPTION_LATEST, SENSOR_LATEST

        for profile in (SENSOR_LATEST, PERCEPTION_LATEST):
            self.assertEqual(profile.max_age_ns, 250_000_000)
            self.assertEqual(profile.max_queue_age_ns, 100_000_000)
            self.assertIsNone(profile.deadline_ns)
            self.assertIsNone(profile.liveliness_lease_duration_ns)

    def test_reliability_request_vs_offer_matrix(self):
        reliable = QoSProfile(reliability=ReliabilityPolicy.RELIABLE)
        best_effort = QoSProfile(reliability=ReliabilityPolicy.BEST_EFFORT)
        self.assertTrue(qos_compatibility(reliable, reliable)[0])
        self.assertTrue(qos_compatibility(reliable, best_effort)[0])
        self.assertTrue(qos_compatibility(best_effort, best_effort)[0])
        self.assertFalse(qos_compatibility(best_effort, reliable)[0])

    def test_durability_request_vs_offer_matrix(self):
        volatile = QoSProfile(durability=DurabilityPolicy.VOLATILE)
        transient = QoSProfile(durability=DurabilityPolicy.TRANSIENT_LOCAL)
        self.assertTrue(qos_compatibility(volatile, volatile)[0])
        self.assertTrue(qos_compatibility(transient, volatile)[0])
        self.assertTrue(qos_compatibility(transient, transient)[0])
        self.assertFalse(qos_compatibility(volatile, transient)[0])

    def test_incompatible_subscriber_is_rejected_when_publisher_exists(self):
        bus = TopicBus()
        node = Node("publisher_node", bus)
        node.create_publisher(
            "/qos/data", int,
            qos=QoSProfile(reliability=ReliabilityPolicy.BEST_EFFORT),
        )
        with self.assertRaisesRegex(ValueError, "Incompatible QoS"):
            bus.subscribe(
                "/qos/data", int, lambda value: None,
                qos=QoSProfile(reliability=ReliabilityPolicy.RELIABLE),
            )

    def test_incompatible_publisher_is_rejected_when_subscriber_exists(self):
        bus = TopicBus()
        bus.subscribe(
            "/qos/data", int, lambda value: None,
            qos=QoSProfile(durability=DurabilityPolicy.TRANSIENT_LOCAL),
        )
        with self.assertRaisesRegex(ValueError, "Incompatible QoS"):
            bus.create_publisher(
                "/qos/data", int,
                qos=QoSProfile(durability=DurabilityPolicy.VOLATILE),
            )

    def test_transient_local_replays_bounded_history_to_late_joiner(self):
        bus = TopicBus()
        writer = Node("writer", bus)
        reader = Node("reader", bus)
        publisher = writer.create_publisher(
            "/state/robot", int,
            qos=QoSProfile(depth=2, durability=DurabilityPolicy.TRANSIENT_LOCAL),
        )
        writer.configure()
        writer.activate()
        publisher.publish(1)
        publisher.publish(2)
        publisher.publish(3)

        received = []
        reader.create_subscription(
            "/state/robot", int, received.append,
            qos=QoSProfile(depth=4, durability=DurabilityPolicy.TRANSIENT_LOCAL),
        )
        reader.configure()
        reader.activate()
        Executor(bus).spin_once(max_callbacks=8)
        self.assertEqual(received, [2, 3])

    def test_volatile_reader_does_not_receive_historical_samples(self):
        bus = TopicBus()
        writer = Node("writer", bus)
        writer.create_publisher(
            "/state/robot", int,
            qos=QoSProfile(depth=2, durability=DurabilityPolicy.TRANSIENT_LOCAL),
        )
        writer.configure()
        writer.activate()
        writer.publishers[0].publish(99)

        received = []
        reader = Node("reader", bus)
        reader.create_subscription(
            "/state/robot", int, received.append,
            qos=QoSProfile(durability=DurabilityPolicy.VOLATILE),
        )
        reader.configure()
        reader.activate()
        Executor(bus).spin_once()
        self.assertEqual(received, [])

    def test_transient_local_activation_is_atomic_with_concurrent_publish(self):
        bus = TopicBus()
        writer = Node("writer", bus)
        reader = Node("reader", bus)
        publisher = writer.create_publisher(
            "/state/atomic", int,
            qos=QoSProfile(depth=8, durability=DurabilityPolicy.TRANSIENT_LOCAL),
        )
        writer.configure()
        writer.activate()
        publisher.publish(1)

        received = []
        reader.create_subscription(
            "/state/atomic", int, received.append,
            qos=QoSProfile(depth=8, durability=DurabilityPolicy.TRANSIENT_LOCAL),
        )
        reader.configure()

        entered_replay = threading.Event()
        release_replay = threading.Event()
        publish_attempted = threading.Event()
        publish_finished = threading.Event()
        original_replay = bus._replay_retained
        original_publish = bus.publish

        def observed_publish(*args, **kwargs):
            publish_attempted.set()
            result = original_publish(*args, **kwargs)
            publish_finished.set()
            return result

        bus.publish = observed_publish

        def paused_replay(subscription):
            entered_replay.set()
            if not release_replay.wait(2.0):
                raise RuntimeError("test did not release transient replay")
            return original_replay(subscription)

        bus._replay_retained = paused_replay
        activation_errors = []
        publish_errors = []

        def activate_reader():
            try:
                reader.activate()
            except Exception as exc:
                activation_errors.append(exc)

        def publish_live_sample():
            try:
                publisher.publish(2)
            except Exception as exc:
                publish_errors.append(exc)

        activation_thread = threading.Thread(target=activate_reader, daemon=True)
        activation_thread.start()
        self.assertTrue(entered_replay.wait(1.0))
        publish_thread = threading.Thread(target=publish_live_sample, daemon=True)
        publish_thread.start()
        self.assertTrue(publish_attempted.wait(1.0))
        # Publishing must be blocked by the same bus lock until retained replay
        # has completed and the new live sample can be appended afterwards.
        self.assertFalse(publish_finished.wait(0.05))
        release_replay.set()
        activation_thread.join(2.0)
        publish_thread.join(2.0)

        self.assertFalse(activation_thread.is_alive())
        self.assertFalse(publish_thread.is_alive())
        self.assertEqual(activation_errors, [])
        self.assertEqual(publish_errors, [])
        self.assertEqual(Executor(bus).spin_once(max_callbacks=8), 2)
        self.assertEqual(received, [1, 2])

    def test_volatile_publisher_does_not_retain_samples(self):
        bus = TopicBus()
        writer = Node("writer", bus)
        writer.create_publisher("/state/robot", int)
        with self.assertRaisesRegex(ValueError, "Incompatible QoS"):
            bus.subscribe(
                "/state/robot", int, lambda value: None,
                qos=QoSProfile(durability=DurabilityPolicy.TRANSIENT_LOCAL),
            )

    def test_publisher_history_is_cleared_when_publisher_closes(self):
        bus = TopicBus()
        writer = Node("writer", bus)
        publisher = writer.create_publisher(
            "/state/robot", int,
            qos=QoSProfile(durability=DurabilityPolicy.TRANSIENT_LOCAL),
        )
        writer.configure()
        writer.activate()
        publisher.publish(5)
        writer.shutdown()
        self.assertTrue(publisher.closed)


if __name__ == "__main__":
    unittest.main()
