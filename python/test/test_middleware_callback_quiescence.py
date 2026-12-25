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

    def test_callback_timeout_defers_cleanup_until_callback_exits(self):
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
        self.assertEqual(cleanup_called, ["cleanup"])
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

    def test_deactivate_waits_for_in_flight_service_handler(self):
        context = MiddlewareContext(clock=ManualClock(0))
        node = context.create_node("service_owner")
        handler_entered = threading.Event()
        release_handler = threading.Event()
        handler_finished = threading.Event()
        deactivated = threading.Event()
        order = []

        def handler(value):
            handler_entered.set()
            if not release_handler.wait(2.0):
                raise AssertionError("service test did not release handler")
            order.append("handler")
            handler_finished.set()
            return value + 1

        node.create_service("/quiescence/service", int, int, handler)
        node.on_deactivate = lambda: order.append("on_deactivate")
        context.start()
        results = []
        errors = []

        def call_service():
            try:
                results.append(context.services.call("/quiescence/service", 4, timeout_s=2.0))
            except Exception as exc:
                errors.append(exc)

        caller = threading.Thread(target=call_service)
        caller.start()
        self.assertTrue(handler_entered.wait(1.0))

        lifecycle = threading.Thread(
            target=lambda: (node.deactivate(), deactivated.set())
        )
        lifecycle.start()
        deadline = time.monotonic() + 1.0
        while node._callback_gate.accepting and time.monotonic() < deadline:
            time.sleep(0.001)
        self.assertFalse(node._callback_gate.accepting)
        self.assertFalse(deactivated.is_set())
        self.assertEqual(
            context.services.describe()["/quiescence/service"]["active_calls"], 1
        )

        release_handler.set()
        caller.join(1.0)
        lifecycle.join(1.0)
        self.assertFalse(caller.is_alive())
        self.assertFalse(lifecycle.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(results, [5])
        self.assertTrue(handler_finished.is_set())
        self.assertEqual(order, ["handler", "on_deactivate"])
        self.assertEqual(node.state, LifecycleState.INACTIVE)
        with self.assertRaises(LookupError):
            context.services.call("/quiescence/service", 5)
        context.shutdown()

    def test_service_timeout_fails_closed_without_releasing_handler_resources(self):
        context = MiddlewareContext(clock=ManualClock(0))
        node = context.create_node(
            "service_timeout",
            node_options={"callback_quiescence_timeout_s": 0.02},
        )
        handler_entered = threading.Event()
        release_handler = threading.Event()
        hook_calls = []

        def handler(value):
            handler_entered.set()
            release_handler.wait(2.0)
            return value

        node.create_service("/quiescence/slow_service", int, int, handler)
        node.on_deactivate = lambda: hook_calls.append("deactivate")
        node.on_cleanup = lambda: hook_calls.append("cleanup")
        context.start()
        errors = []
        caller = threading.Thread(
            target=lambda: self._capture_service_call(
                context, "/quiescence/slow_service", errors
            )
        )
        caller.start()
        self.assertTrue(handler_entered.wait(1.0))

        with self.assertRaises(CallbackQuiescenceTimeout):
            node.deactivate()

        self.assertEqual(node.state, LifecycleState.ERROR)
        self.assertFalse(node._error_recovery_safe)
        self.assertEqual(hook_calls, [])
        self.assertFalse(node._callback_gate.accepting)
        with self.assertRaises(LookupError):
            context.services.call("/quiescence/slow_service", 9)

        release_handler.set()
        caller.join(1.0)
        self.assertFalse(caller.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(context.services.describe()["/quiescence/slow_service"]["active_calls"], 0)
        node.shutdown()
        self.assertEqual(node.state, LifecycleState.FINALIZED)
        context.shutdown()

    @staticmethod
    def _capture_service_call(context, name, errors):
        try:
            context.services.call(name, 7, timeout_s=2.0)
        except Exception as exc:
            errors.append(exc)

    def test_deactivate_waits_for_action_generator_finally(self):
        context = MiddlewareContext(clock=ManualClock(0))
        node = context.create_node("action_owner")
        generator_entered = threading.Event()
        release_generator = threading.Event()
        deactivated = threading.Event()
        order = []

        def action(goal, action_context):
            try:
                generator_entered.set()
                if not release_generator.wait(2.0):
                    raise AssertionError("action test did not release generator")
                yield goal
                yield "must-not-run"
            finally:
                order.append("generator_finally")

        node.create_action("/quiescence/action", int, str, int, action)
        node.on_deactivate = lambda: order.append("on_deactivate")
        context.start()
        handle = context.actions.submit("/quiescence/action", 17)
        dispatcher = threading.Thread(target=context.executor.spin_once)
        dispatcher.start()
        self.assertTrue(generator_entered.wait(1.0))

        lifecycle = threading.Thread(
            target=lambda: (node.deactivate(), deactivated.set())
        )
        lifecycle.start()
        deadline = time.monotonic() + 1.0
        while node._callback_gate.accepting and time.monotonic() < deadline:
            time.sleep(0.001)
        self.assertFalse(node._callback_gate.accepting)
        self.assertFalse(deactivated.is_set())
        self.assertTrue(handle.context.cancel_requested)

        release_generator.set()
        dispatcher.join(1.0)
        lifecycle.join(1.0)
        self.assertFalse(dispatcher.is_alive())
        self.assertFalse(lifecycle.is_alive())
        self.assertTrue(deactivated.is_set())
        self.assertEqual(order, ["generator_finally", "on_deactivate"])
        self.assertEqual(handle.status.value, "canceled")
        with self.assertRaises(LookupError):
            context.actions.submit("/quiescence/action", 18)
        context.shutdown()

    def test_action_submission_is_rejected_after_node_gate_closes(self):
        context = MiddlewareContext(clock=ManualClock(0))
        node = context.create_node("action_admission")
        
        def action(goal, action_context):
            yield goal
            return goal

        node.create_action("/quiescence/admission", int, int, int, action)
        node.configure()
        node.activate()
        node._callback_gate.close()

        with self.assertRaisesRegex(LookupError, "Action inactive"):
            context.actions.submit("/quiescence/admission", 1)
        self.assertEqual(context.actions.active_goals(), ())

        node._callback_gate.open()
        handle = context.actions.submit("/quiescence/admission", 2)
        self.assertEqual(context.executor.spin_once(), 1)
        self.assertEqual(handle.take_feedback(), (2,))
        self.assertEqual(context.executor.spin_once(), 1)
        self.assertEqual(handle.status.value, "succeeded")
        node.shutdown()
        context.shutdown()

    def test_action_timeout_fails_closed_until_generator_finally_completes(self):
        context = MiddlewareContext(clock=ManualClock(0))
        node = context.create_node(
            "action_timeout",
            node_options={"callback_quiescence_timeout_s": 0.02},
        )
        generator_entered = threading.Event()
        release_generator = threading.Event()
        hook_calls = []

        def action(goal, action_context):
            try:
                generator_entered.set()
                release_generator.wait(2.0)
                yield "step"
                return goal
            finally:
                hook_calls.append("generator_finally")

        node.create_action("/quiescence/slow_action", int, str, int, action)
        node.on_deactivate = lambda: hook_calls.append("deactivate")
        context.start()
        handle = context.actions.submit("/quiescence/slow_action", 3)
        dispatcher = threading.Thread(target=context.executor.spin_once)
        dispatcher.start()
        self.assertTrue(generator_entered.wait(1.0))

        with self.assertRaises(CallbackQuiescenceTimeout):
            node.deactivate()

        self.assertEqual(node.state, LifecycleState.ERROR)
        self.assertFalse(node._error_recovery_safe)
        self.assertEqual(hook_calls, [])
        self.assertTrue(handle.context.cancel_requested)
        self.assertFalse(node._callback_gate.accepting)

        release_generator.set()
        dispatcher.join(1.0)
        self.assertFalse(dispatcher.is_alive())
        self.assertEqual(hook_calls, ["generator_finally"])
        self.assertEqual(handle.status.value, "canceled")
        with self.assertRaisesRegex(RuntimeError, "cleanup was not confirmed"):
            context.supervisor.recover_subtree("action_timeout")
        node.shutdown()
        self.assertEqual(node.state, LifecycleState.FINALIZED)
        context.shutdown()

    def test_context_shutdown_defers_executor_close_until_timed_out_callback_exits(self):
        context = MiddlewareContext(clock=ManualClock(0))
        source = context.create_node("shutdown_source")
        consumer = context.create_node(
            "shutdown_consumer",
            node_options={"callback_quiescence_timeout_s": 0.02},
        )
        cleanup_calls = []
        shutdown_calls = []
        consumer.on_cleanup = lambda: cleanup_calls.append("cleanup")
        consumer.on_shutdown = lambda: shutdown_calls.append("shutdown")
        publisher = source.create_publisher("/quiescence/context_shutdown", int)
        callback_entered = threading.Event()
        release_callback = threading.Event()

        def callback(_value):
            callback_entered.set()
            release_callback.wait(2.0)

        consumer.create_subscription(
            "/quiescence/context_shutdown", int, callback
        )
        context.start()
        publisher.publish(1)

        dispatch_thread = threading.Thread(target=context.executor.spin_once)
        dispatch_thread.start()
        self.assertTrue(callback_entered.wait(1.0))

        shutdown_done = threading.Event()
        shutdown_thread = threading.Thread(
            target=lambda: (context.shutdown(), shutdown_done.set())
        )
        shutdown_thread.start()
        self.assertTrue(shutdown_done.wait(1.0))
        shutdown_thread.join(1.0)
        self.assertFalse(shutdown_thread.is_alive())

        self.assertFalse(context.closed)
        self.assertFalse(context.executor.closed)
        self.assertIn(consumer, context.nodes.nodes())
        self.assertEqual(cleanup_calls, [])
        self.assertEqual(shutdown_calls, [])
        self.assertTrue(consumer._deferred_cleanup_required)
        self.assertGreater(consumer._callback_gate.in_flight, 0)
        self.assertTrue(any(
            "Executor and shared middleware resources remain open" in message
            for message in context.shutdown_errors
        ))

        release_callback.set()
        dispatch_thread.join(1.0)
        self.assertFalse(dispatch_thread.is_alive())
        self.assertEqual(consumer._callback_gate.in_flight, 0)

        context.shutdown()
        self.assertEqual(cleanup_calls, ["cleanup"])
        self.assertEqual(shutdown_calls, ["shutdown"])
        self.assertFalse(consumer._deferred_cleanup_required)
        self.assertTrue(context.closed)
        self.assertTrue(context.executor.closed)
        self.assertNotIn(consumer, context.nodes.nodes())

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
