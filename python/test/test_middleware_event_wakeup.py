"""Tests for TopicBus readiness notifications and managed event wakeup."""
import threading
import unittest

from middleware import MiddlewareContext


class EventWakeupTests(unittest.TestCase):
    def test_event_wakeup_dispatches_published_samples_without_waiting_for_poll(self):
        context = MiddlewareContext()
        publisher_node = context.create_node("publisher")
        consumer_node = context.create_node("consumer")
        publisher = publisher_node.create_publisher("/events/value", int)
        received = threading.Event()
        values = []
        consumer_node.create_subscription(
            "/events/value", int,
            lambda value: (values.append(value), received.set()),
        )
        context.start()
        runner = context.start_runner(
            wakeup_mode="event-wakeup",
            idle_wait_s=0.25,
        )
        self.addCleanup(context.shutdown)
        self.assertEqual(runner.snapshot()["wakeup_mode"], "event-wakeup")
        publisher.publish(42)
        self.assertTrue(received.wait(0.5))
        self.assertEqual(values, [42])

    def test_ready_listener_errors_do_not_reject_topic_publication(self):
        context = MiddlewareContext()
        publisher_node = context.create_node("publisher")
        consumer_node = context.create_node("consumer")
        publisher = publisher_node.create_publisher("/events/value", int)
        values = []
        consumer_node.create_subscription("/events/value", int, values.append)
        context.bus.add_ready_listener(lambda: (_ for _ in ()).throw(RuntimeError("wake error")))
        context.start()
        try:
            self.assertEqual(publisher.publish(7), 1)
            self.assertEqual(context.bus.metrics.snapshot()["counters"].get(
                "topic.ready_listener_errors", 0
            ), 1)
            self.assertEqual(context.executor.spin_once(), 1)
            self.assertEqual(values, [7])
        finally:
            context.shutdown()


if __name__ == "__main__":
    unittest.main()
