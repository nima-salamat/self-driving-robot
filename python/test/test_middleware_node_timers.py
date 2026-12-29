"""Lifecycle ownership tests for node-created timers."""
import unittest

from middleware import LifecycleState, ManualClock, MiddlewareContext


class NodeTimerTests(unittest.TestCase):
    def test_timer_is_disabled_until_activation_and_removed_on_cleanup(self):
        clock = ManualClock(100)
        context = MiddlewareContext(clock=clock)
        node = context.create_node("controller")
        events = []
        timer = node.create_timer(10, events.append)

        self.assertFalse(timer.enabled)
        node.configure()
        clock.advance_ns(10)
        self.assertEqual(context.executor.spin_once(), 0)
        node.activate()
        self.assertTrue(timer.enabled)

        clock.advance_ns(10)
        self.assertEqual(context.executor.spin_once(), 1)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].missed_periods, 0)

        node.deactivate()
        self.assertFalse(timer.enabled)
        clock.advance_ns(50)
        self.assertEqual(context.executor.spin_once(), 0)

        node.activate()
        self.assertTrue(timer.enabled)
        self.assertEqual(context.executor.spin_once(), 0)
        clock.advance_ns(10)
        self.assertEqual(context.executor.spin_once(), 1)
        self.assertEqual(len(events), 2)

        node.deactivate()
        node.cleanup()
        self.assertEqual(node.state, LifecycleState.UNCONFIGURED)
        self.assertTrue(timer.closed)
        self.assertNotIn(timer, context.executor._timers)
        context.shutdown()

    def test_timer_failure_breaker_is_reset_on_node_reactivation(self):
        clock = ManualClock(0)
        context = MiddlewareContext(clock=clock)
        node = context.create_node("worker")
        attempts = []

        def fail(_event):
            attempts.append(1)
            raise RuntimeError("temporary failure")

        timer = node.create_timer(
            5, fail, max_consecutive_failures=1
        )
        node.configure()
        node.activate()
        clock.advance_ns(5)
        self.assertEqual(context.executor.spin_once(), 1)
        self.assertFalse(timer.enabled)
        self.assertEqual(timer.consecutive_failures, 1)

        node.deactivate()
        node.activate()
        self.assertTrue(timer.enabled)
        self.assertEqual(timer.consecutive_failures, 0)
        clock.advance_ns(5)
        self.assertEqual(context.executor.spin_once(), 1)
        self.assertEqual(len(attempts), 2)
        node.shutdown()
        context.shutdown()

    def test_node_timer_requires_a_context_executor(self):
        from middleware import Node, TopicBus

        node = Node("standalone", TopicBus())
        with self.assertRaisesRegex(RuntimeError, "Executor"):
            node.create_timer(10, lambda _event: None)


if __name__ == "__main__":
    unittest.main()
