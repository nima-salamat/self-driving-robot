"""Lifecycle barriers for subscription and timer callbacks."""
import threading
import time
import unittest

from middleware import (
    CallbackQuiescenceTimeout,
    LifecycleState,
    ManualClock,
    MiddlewareContext,
)


class CallbackQuiescenceTests(unittest.TestCase):
    def _make_topic_nodes(self, *, timeout_s=5.0, callback=None):
        context = MiddlewareContext(clock=ManualClock(0))
        producer = context.create_node("producer")
        consumer = context.create_node(
            "consumer",
            node_options={"callback_quiescence_timeout_s": timeout_s},
        )
        publisher = producer.create_publisher("/quiescence/value", int)
        subscription = consumer.create_subscription(
            "/quiescence/value",
            int,
            callback if callback is not None else lambda _value: None,
        )
        output_publisher = consumer.create_publisher("/quiescence/output", int)
        producer.configure()
        consumer.configure()
        producer.activate()
        consumer.activate()
        return context, producer, consumer, publisher, subscription, output_publisher

    def test_deactivate_waits_for_in_flight_subscription_callback(self):
        entered = threading.Event()
        release = threading.Event()
        callback_finished = threading.Event()
        deactivated = threading.Event()
        order = []

        def callback(_value):
            entered.set()
            self.assertTrue(release.wait(2.0))
            order.append("callback")
            callback_finished.set()

        context, _producer, consumer, publisher, _subscription, _output = (
            self._make_topic_nodes(callback=callback)
        )
        consumer.on_deactivate = lambda: order.append("on_deactivate")
        publisher.publish(1)

        dispatch_thread = threading.Thread(target=context.executor.spin_once)
        dispatch_thread.start()
        self.assertTrue(entered.wait(1.0))

        def deactivate():
            consumer.deactivate()
            deactivated.set()

        lifecycle_thread = threading.Thread(target=deactivate)
        lifecycle_thread.start()
        deadline = time.monotonic() + 1.0
        while consumer._callback_gate.accepting and time.monotonic() < deadline:
            time.sleep(0.001)
        self.assertFalse(consumer._callback_gate.accepting)
        self.assertFalse(deactivated.is_set())

        release.set()
        dispatch_thread.join(1.0)
        lifecycle_thread.join(1.0)
        self.assertFalse(dispatch_thread.is_alive())
        self.assertFalse(lifecycle_thread.is_alive())
        self.assertTrue(callback_finished.is_set())
        self.assertTrue(deactivated.is_set())
        self.assertEqual(order, ["callback", "on_deactivate"])
        self.assertEqual(consumer.state, LifecycleState.INACTIVE)
        context.shutdown()

    def test_deactivate_waits_for_in_flight_timer_callback(self):
        clock = ManualClock(0)
        context = MiddlewareContext(clock=clock)
        node = context.create_node("timer_owner")
        entered = threading.Event()
        release = threading.Event()
        deactivated = threading.Event()
        order = []

        def callback(_event):
            entered.set()
            self.assertTrue(release.wait(2.0))
            order.append("timer")

        timer = node.create_timer(10, callback)
        node.configure()
        node.activate()
        node.on_deactivate = lambda: order.append("on_deactivate")
        clock.advance_ns(10)

        dispatch_thread = threading.Thread(target=context.executor.spin_once)
        dispatch_thread.start()
        self.assertTrue(entered.wait(1.0))
        lifecycle_thread = threading.Thread(
            target=lambda: (node.deactivate(), deactivated.set())
        )
        lifecycle_thread.start()
        deadline = time.monotonic() + 1.0
        while node._callback_gate.accepting and time.monotonic() < deadline:
            time.sleep(0.001)
        self.assertFalse(node._callback_gate.accepting)
        self.assertFalse(deactivated.is_set())

        release.set()
        dispatch_thread.join(1.0)
        lifecycle_thread.join(1.0)
        self.assertFalse(dispatch_thread.is_alive())
        self.assertFalse(lifecycle_thread.is_alive())
        self.assertTrue(deactivated.is_set())
        self.assertEqual(order, ["timer", "on_deactivate"])
        self.assertFalse(timer.enabled)
        context.shutdown()

    def test_callback_timeout_fails_closed_without_running_cleanup(self):
        entered = threading.Event()
        release = threading.Event()
        cleanup_called = []
        shutdown_called = []

        def callback(_value):
            entered.set()
            release.wait(2.0)

        context, _producer, consumer, publisher, _subscription, output_publisher = (
            self._make_topic_nodes(timeout_s=0.02, callback=callback)
        )
        consumer.on_deactivate = lambda: cleanup_called.append("deactivate")
        consumer.on_cleanup = lambda: cleanup_called.append("cleanup")
        consumer.on_shutdown = lambda: shutdown_called.append("shutdown")
        publisher.publish(5)

        dispatch_thread = threading.Thread(target=context.executor.spin_once)
        dispatch_thread.start()
        self.assertTrue(entered.wait(1.0))

        with self.assertRaises(CallbackQuiescenceTimeout):
            consumer.deactivate()

        self.assertEqual(consumer.state, LifecycleState.ERROR)
        self.assertFalse(consumer._error_recovery_safe)
        self.assertEqual(cleanup_called, [])
        self.assertFalse(output_publisher.enabled)
        self.assertFalse(consumer._callback_gate.accepting)

        release.set()
        dispatch_thread.join(1.0)
        self.assertFalse(dispatch_thread.is_alive())

        consumer.shutdown()
        self.assertEqual(consumer.state, LifecycleState.FINALIZED)
        self.assertEqual(shutdown_called, ["shutdown"])
        self.assertEqual(cleanup_called, [])
        context.shutdown()

    def test_lifecycle_transition_from_own_callback_is_rejected(self):
        attempts = []
        context = MiddlewareContext(clock=ManualClock(0))
        producer = context.create_node("producer")
        consumer = context.create_node("consumer")
        publisher = producer.create_publisher("/quiescence/self", int)

        def callback(_value):
            with self.assertRaisesRegex(RuntimeError, "inside the Node's"):
                consumer.deactivate()
            attempts.append("returned")

        consumer.create_subscription("/quiescence/self", int, callback)
        producer.configure()
        consumer.configure()
        producer.activate()
        consumer.activate()
        publisher.publish(1)

        self.assertEqual(context.executor.spin_once(), 1)
        self.assertEqual(attempts, ["returned"])
        self.assertEqual(consumer.state, LifecycleState.ACTIVE)
        self.assertTrue(consumer._callback_gate.accepting)
        context.shutdown()

    def test_reactivation_reopens_gate_only_after_prior_callbacks_finish(self):
        context, _producer, consumer, publisher, subscription, _output = (
            self._make_topic_nodes()
        )
        received = []
        subscription.callback = received.append
        consumer.deactivate()
        self.assertFalse(consumer._callback_gate.accepting)
        self.assertFalse(subscription.dispatch_one())

        consumer.activate()
        self.assertTrue(consumer._callback_gate.accepting)
        publisher.publish(9)
        self.assertEqual(context.executor.spin_once(), 1)
        self.assertEqual(received, [9])
        context.shutdown()

    def test_callback_timeout_configuration_is_validated(self):
        context = MiddlewareContext(clock=ManualClock(0))
        for value in (True, -1, float("nan"), float("inf"), "1", 10 ** 1000):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    context.create_node(
                        "invalid_timeout",
                        node_options={"callback_quiescence_timeout_s": value},
                    )
        context.shutdown()


if __name__ == "__main__":
    unittest.main()
