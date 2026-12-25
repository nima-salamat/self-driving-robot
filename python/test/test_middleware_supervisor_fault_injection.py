"""Fault-injection tests for Supervisor and callback lifecycle races."""
import threading
import time
import unittest

from middleware import CallbackQuiescenceTimeout, LifecycleState, ManualClock, MiddlewareContext, Node


class SupervisorCallbackFaultInjectionTests(unittest.TestCase):
    def _wait_until(self, predicate, timeout_s=1.0):
        deadline = time.monotonic() + timeout_s
        while not predicate() and time.monotonic() < deadline:
            time.sleep(0.001)
        self.assertTrue(predicate(), "condition was not reached before timeout")

    def test_callback_fault_request_fails_fast_without_partial_supervisor_mutation(self):
        context = MiddlewareContext(clock=ManualClock(0))
        source = context.create_node("source")
        sensor = context.create_node("sensor")
        publisher = source.create_publisher("/fault/input", int)
        failures = []

        def callback(_value):
            try:
                context.supervisor.report_fault("sensor", "fault from callback")
            except RuntimeError as exc:
                failures.append(str(exc))

        subscription = sensor.create_subscription("/fault/input", int, callback)
        context.start()
        publisher.publish(1)

        self.assertEqual(context.executor.spin_once(), 1)
        self.assertEqual(len(failures), 1)
        self.assertIn("inside the Node's subscription or timer callback", failures[0])
        self.assertEqual(sensor.state, LifecycleState.ACTIVE)
        self.assertTrue(subscription.enabled)
        self.assertTrue(sensor._callback_gate.accepting)
        self.assertTrue(context.supervisor.snapshot()["started"])
        self.assertFalse(any(item[1] == "/sensor" for item in context.supervisor.snapshot()["faults"]))
        self.assertFalse(context.supervisor._faulting)
        context.shutdown()

    def test_external_fault_waits_for_callback_and_recovery_serializes_after_it(self):
        context = MiddlewareContext(clock=ManualClock(0))
        source = context.create_node("source")
        sensor = context.create_node("sensor")
        planner = context.create_node("planner", dependencies=("sensor",))
        publisher = source.create_publisher("/fault/race", int)
        callback_entered = threading.Event()
        allow_nested_fault = threading.Event()
        callback_finished = threading.Event()
        fault_finished = threading.Event()
        recovery_attempted = threading.Event()
        recovery_finished = threading.Event()
        nested_fault_errors = []
        received = []

        def callback(value):
            received.append(value)
            if value == 1:
                callback_entered.set()
                if not allow_nested_fault.wait(2.0):
                    raise AssertionError("fault test did not release callback")
                try:
                    # An external fault is already waiting for this callback.
                    # This nested transition must fail before it waits on the
                    # Supervisor transition lock, otherwise both threads deadlock.
                    context.supervisor.report_fault("sensor", "nested callback fault")
                except RuntimeError as exc:
                    nested_fault_errors.append(str(exc))
                callback_finished.set()

        subscription = sensor.create_subscription("/fault/race", int, callback)
        context.start()
        publisher.publish(1)

        dispatch_thread = threading.Thread(target=context.executor.spin_once)
        dispatch_thread.start()
        self.assertTrue(callback_entered.wait(1.0))

        fault_result = []
        fault_errors = []

        def report_external_fault():
            try:
                fault_result.append(context.supervisor.report_fault("sensor", "external fault"))
            except Exception as exc:
                fault_errors.append(exc)
            finally:
                fault_finished.set()

        fault_thread = threading.Thread(target=report_external_fault)
        fault_thread.start()
        self._wait_until(lambda: not sensor._callback_gate.accepting)
        self.assertFalse(fault_finished.is_set())
        self.assertEqual(planner.state, LifecycleState.INACTIVE)

        recovery_result = []
        recovery_errors = []

        def recover_after_fault():
            recovery_attempted.set()
            try:
                recovery_result.append(context.supervisor.recover_subtree("sensor"))
            except Exception as exc:
                recovery_errors.append(exc)
            finally:
                recovery_finished.set()

        recovery_thread = threading.Thread(target=recover_after_fault)
        recovery_thread.start()
        self.assertTrue(recovery_attempted.wait(1.0))
        self.assertFalse(recovery_finished.is_set())

        allow_nested_fault.set()
        dispatch_thread.join(1.0)
        fault_thread.join(1.0)
        recovery_thread.join(1.0)

        self.assertFalse(dispatch_thread.is_alive())
        self.assertFalse(fault_thread.is_alive())
        self.assertFalse(recovery_thread.is_alive())
        self.assertTrue(callback_finished.is_set())
        self.assertTrue(fault_finished.is_set())
        self.assertTrue(recovery_finished.is_set())
        self.assertFalse(fault_errors)
        self.assertFalse(recovery_errors)
        self.assertEqual(fault_result, [True])
        self.assertEqual(recovery_result, [("/sensor", "/planner")])
        self.assertEqual(len(nested_fault_errors), 1)
        self.assertIn("inside the Node's subscription or timer callback", nested_fault_errors[0])

        self.assertEqual(sensor.state, LifecycleState.ACTIVE)
        self.assertEqual(planner.state, LifecycleState.ACTIVE)
        self.assertTrue(subscription.enabled)
        self.assertTrue(sensor._callback_gate.accepting)
        self.assertTrue(context.supervisor.snapshot()["started"])
        self.assertFalse(context.supervisor._faulting)

        publisher.publish(2)
        self.assertEqual(context.executor.spin_once(), 1)
        self.assertEqual(received, [1, 2])
        context.shutdown()

    def test_supervisor_fault_timeout_keeps_node_faulted_and_graph_not_started(self):
        context = MiddlewareContext(clock=ManualClock(0))
        source = context.create_node("source")
        sensor = context.create_node(
            "sensor",
            node_options={"callback_quiescence_timeout_s": 0.02},
        )
        publisher = source.create_publisher("/fault/timeout", int)
        callback_entered = threading.Event()
        release_callback = threading.Event()

        def callback(_value):
            callback_entered.set()
            release_callback.wait(2.0)

        sensor.create_subscription("/fault/timeout", int, callback)
        context.start()
        publisher.publish(1)

        dispatch_thread = threading.Thread(target=context.executor.spin_once)
        dispatch_thread.start()
        self.assertTrue(callback_entered.wait(1.0))

        fault_result = []
        fault_thread = threading.Thread(
            target=lambda: fault_result.append(
                context.supervisor.report_fault("sensor", "in-flight callback timeout")
            )
        )
        fault_thread.start()
        fault_thread.join(1.0)

        self.assertFalse(fault_thread.is_alive())
        self.assertEqual(fault_result, [True])
        self.assertEqual(sensor.state, LifecycleState.ERROR)
        self.assertFalse(sensor._error_recovery_safe)
        self.assertFalse(sensor._callback_gate.accepting)
        self.assertFalse(context.supervisor.snapshot()["started"])
        self.assertFalse(context.supervisor._faulting)
        self.assertTrue(any(
            item[1] == "deactivation_failed"
            and "callback quiescence timed out" in item[2]
            for item in context.supervisor.snapshot()["faults"]
        ))

        release_callback.set()
        dispatch_thread.join(1.0)
        self.assertFalse(dispatch_thread.is_alive())
        with self.assertRaisesRegex(RuntimeError, "cleanup was not confirmed"):
            context.supervisor.recover_subtree("sensor")
        self.assertEqual(sensor.state, LifecycleState.ERROR)
        self.assertFalse(context.supervisor.snapshot()["started"])
        context.shutdown()

    def test_callback_from_supervisor_health_check_is_rejected_without_health_side_effects(self):
        clock = ManualClock(0)
        context = MiddlewareContext(clock=clock)
        sensor = context.create_node("sensor", heartbeat_timeout_ns=10)
        failures = []
        source = context.create_node("source")
        publisher = source.create_publisher("/fault/health", int)

        def callback(_value):
            try:
                context.supervisor.check_health()
            except RuntimeError as exc:
                failures.append(str(exc))

        subscription = sensor.create_subscription("/fault/health", int, callback)
        context.start()
        publisher.publish(1)
        self.assertEqual(context.executor.spin_once(), 1)
        self.assertTrue(failures)
        self.assertEqual(sensor.state, LifecycleState.ACTIVE)
        self.assertTrue(subscription.enabled)
        self.assertTrue(context.supervisor.snapshot()["started"])
        context.shutdown()


if __name__ == "__main__":
    unittest.main()
