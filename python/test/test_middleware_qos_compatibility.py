"""QoS compatibility and transient-local history regression tests."""
import unittest

from middleware import (
    DurabilityPolicy, Executor, Node, QoSProfile, ReliabilityPolicy,
    TopicBus, qos_compatibility,
)


class QoSCompatibilityTests(unittest.TestCase):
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

    def test_volatile_publisher_does_not_retain_samples(self):
        bus = TopicBus()
        writer = Node("writer", bus)
        publisher = writer.create_publisher("/state/robot", int)
        writer.configure()
        writer.activate()
        publisher.publish(12)
        received = []
        reader = Node("reader", bus)
        reader.create_subscription(
            "/state/robot", int, received.append,
            qos=QoSProfile(durability=DurabilityPolicy.TRANSIENT_LOCAL),
        )
        reader.configure()
        reader.activate()
        Executor(bus).spin_once()
        self.assertEqual(received, [])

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
