"""Hardware-free tests for the middleware foundation."""
import unittest

from middleware import Executor, LifecycleState, Node, ParameterStore, QoSProfile, TopicBus


class MiddlewareTests(unittest.TestCase):
    def setUp(self):
        self.bus = TopicBus()

    def test_publish_is_gated_by_node_lifecycle(self):
        node = Node("publisher", self.bus)
        publisher = node.create_publisher("/test/value", int)
        with self.assertRaises(RuntimeError):
            publisher.publish(1)
        node.configure()
        node.activate()
        self.assertEqual(publisher.publish(2), 0)
        self.assertEqual(node.state, LifecycleState.ACTIVE)

    def test_bounded_latest_queue_drops_oldest(self):
        publisher_node = Node("publisher", self.bus)
        consumer_node = Node("consumer", self.bus)
        publisher = publisher_node.create_publisher("/test/value", int)
        received = []
        sub = consumer_node.create_subscription(
            "/test/value", int, received.append, QoSProfile(depth=1)
        )
        publisher_node.configure()
        publisher_node.activate()
        consumer_node.configure()
        consumer_node.activate()
        publisher.publish(10)
        publisher.publish(20)
        self.assertEqual(sub.dropped, 1)
        self.assertEqual(Executor(self.bus).spin_once(), 1)
        self.assertEqual(received, [20])

    def test_topic_type_is_consistent(self):
        self.bus.create_publisher("/test/value", int)
        with self.assertRaises(TypeError):
            self.bus.create_publisher("/test/value", str)

    def test_parameter_validation_and_snapshot_isolation(self):
        store = ParameterStore()
        store.declare("camera.controls", {"gain": 1}, validator=lambda v: isinstance(v, dict))
        version, snapshot = store.snapshot()
        self.assertEqual(version, 1)
        snapshot["camera.controls"]["gain"] = 99
        self.assertEqual(store.get("camera.controls")["gain"], 1)
        with self.assertRaises(ValueError):
            store.set("camera.controls", None)
        self.assertEqual(store.version, 1)


if __name__ == "__main__":
    unittest.main()
