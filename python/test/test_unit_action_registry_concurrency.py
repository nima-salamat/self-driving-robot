"""Thread-safety and cancellation cleanup tests for ActionRegistry."""
import threading
import unittest

from middleware import ActionRegistry, ActionStatus, ManualClock, Metrics


class ActionRegistryConcurrencyTests(unittest.TestCase):
    def test_cancel_all_waits_for_running_step_and_executes_generator_finally(self):
        metrics = Metrics()
        registry = ActionRegistry(clock=ManualClock(0), metrics=metrics)
        step_started = threading.Event()
        release_step = threading.Event()
        finalized = threading.Event()
        failures = []

        def action(goal, context):
            try:
                step_started.set()
                release_step.wait(2.0)
                yield "step-finished"
                yield "must-not-run"
            finally:
                finalized.set()

        registry.register("/test/action", int, str, int, action)
        handle = registry.submit("/test/action", 1)

        def spin():
            try:
                registry.spin_once()
            except Exception as exc:
                failures.append(exc)

        spin_thread = threading.Thread(target=spin)
        spin_thread.start()
        self.assertTrue(step_started.wait(1.0))

        cancel_result = []
        cancel_thread = threading.Thread(
            target=lambda: cancel_result.append(registry.cancel_all())
        )
        cancel_thread.start()
        self.assertTrue(handle.context._cancel_event.wait(1.0))

        # cancel_all must not close a generator while next() is executing.
        self.assertFalse(finalized.is_set())
        release_step.set()
        spin_thread.join(1.0)
        cancel_thread.join(1.0)

        self.assertFalse(spin_thread.is_alive())
        self.assertFalse(cancel_thread.is_alive())
        self.assertEqual(failures, [])
        self.assertEqual(handle.status, ActionStatus.CANCELED)
        self.assertTrue(finalized.is_set())
        self.assertEqual(registry.active_goals(), ())
        self.assertIn(cancel_result[0], (0, 1))
        self.assertEqual(metrics.snapshot()["counters"].get("action.goals_canceled"), 1)

    def test_terminal_transitions_before_first_generator_step_are_counted_once(self):
        metrics = Metrics()
        clock = ManualClock(0)
        registry = ActionRegistry(clock=clock, metrics=metrics)

        def action(goal, context):
            yield "started"
            return goal

        registry.register("/test/action", int, str, int, action)
        canceled = registry.submit("/test/action", 1)
        expired = registry.submit("/test/action", 2, timeout_ns=10)

        self.assertTrue(canceled.cancel())
        clock.advance_ns(10)
        registry.spin_once(max_steps=4)

        counters = metrics.snapshot()["counters"]
        self.assertEqual(canceled.status, ActionStatus.CANCELED)
        self.assertEqual(expired.status, ActionStatus.EXPIRED)
        self.assertEqual(counters.get("action.goals_canceled"), 1)
        self.assertEqual(counters.get("action.goals_expired"), 1)
        self.assertEqual(registry.active_goals(), ())

    def test_cancel_all_counts_a_pending_goal_once(self):
        metrics = Metrics()
        registry = ActionRegistry(clock=ManualClock(0), metrics=metrics)

        def action(goal, context):
            try:
                yield "started"
            finally:
                pass

        registry.register("/test/action", int, str, int, action)
        handle = registry.submit("/test/action", 1)

        self.assertEqual(registry.cancel_all(), 1)
        self.assertEqual(handle.status, ActionStatus.CANCELED)
        self.assertEqual(
            metrics.snapshot()["counters"].get("action.goals_canceled"), 1
        )
        self.assertEqual(registry.active_goals(), ())

    def test_concurrent_submit_and_dispatch_keep_goal_registry_consistent(self):
        registry = ActionRegistry(
            clock=ManualClock(0), max_active_goals=128, history_limit=256
        )
        def quick_action(goal, context):
            yield goal
            return goal

        registry.register("/test/quick", int, int, int, quick_action)
        start = threading.Barrier(5)
        submissions = []
        errors = []

        def submit_many(offset):
            try:
                start.wait()
                for value in range(20):
                    submissions.append(registry.submit(
                        "/test/quick", offset * 20 + value
                    ))
            except Exception as exc:
                errors.append(exc)

        def dispatch():
            try:
                start.wait()
                while not start_dispatch_stop.is_set() or registry.active_goals():
                    registry.spin_once(max_steps=8)
            except Exception as exc:
                errors.append(exc)

        start_dispatch_stop = threading.Event()
        producers = [
            threading.Thread(target=submit_many, args=(index,))
            for index in range(4)
        ]
        dispatcher = threading.Thread(target=dispatch)
        for worker in producers:
            worker.start()
        dispatcher.start()
        for worker in producers:
            worker.join(2.0)
        start_dispatch_stop.set()
        dispatcher.join(2.0)

        self.assertTrue(all(not worker.is_alive() for worker in producers))
        self.assertFalse(dispatcher.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(submissions), 80)
        self.assertEqual(
            sum(handle.status == ActionStatus.SUCCEEDED for handle in submissions),
            80,
        )
        self.assertEqual(registry.active_goals(), ())


    def test_disabling_action_waits_for_inflight_step_and_finally(self):
        registry = ActionRegistry(clock=ManualClock(0))
        step_started = threading.Event()
        release_step = threading.Event()
        finalized = threading.Event()
        disabled = threading.Event()
        errors = []

        def action(goal, context):
            try:
                step_started.set()
                release_step.wait(2.0)
                yield "step-finished"
                yield "must-not-run"
            finally:
                finalized.set()

        registry.register("/test/action", int, str, int, action)
        handle = registry.submit("/test/action", 1)

        def spin():
            try:
                registry.spin_once()
            except Exception as exc:
                errors.append(exc)

        spin_thread = threading.Thread(target=spin)
        spin_thread.start()
        self.assertTrue(step_started.wait(1.0))

        def disable():
            try:
                registry._set_enabled("/test/action", False)
                disabled.set()
            except Exception as exc:
                errors.append(exc)

        disable_thread = threading.Thread(target=disable)
        disable_thread.start()
        self.assertTrue(handle.context._cancel_event.wait(1.0))
        self.assertFalse(disabled.is_set())
        self.assertFalse(finalized.is_set())

        release_step.set()
        spin_thread.join(1.0)
        disable_thread.join(1.0)

        self.assertFalse(spin_thread.is_alive())
        self.assertFalse(disable_thread.is_alive())
        self.assertEqual(errors, [])
        self.assertTrue(disabled.is_set())
        self.assertEqual(handle.status, ActionStatus.CANCELED)
        self.assertTrue(finalized.is_set())
        self.assertEqual(registry.active_goals(), ())

    def test_unregister_finishes_running_action_cleanup_before_return(self):
        registry = ActionRegistry(clock=ManualClock(0))
        finalized = threading.Event()

        def action(goal, context):
            try:
                yield "started"
                yield "next"
            finally:
                finalized.set()

        registry.register("/test/action", int, str, int, action)
        handle = registry.submit("/test/action", 1)
        self.assertEqual(registry.spin_once(), 1)
        self.assertEqual(handle.status, ActionStatus.RUNNING)

        registry.unregister("/test/action")

        self.assertEqual(handle.status, ActionStatus.CANCELED)
        self.assertTrue(finalized.is_set())
        self.assertEqual(registry.active_goals(), ())
        self.assertNotIn("/test/action", registry.describe())

if __name__ == "__main__":
    unittest.main()
