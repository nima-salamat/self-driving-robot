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

    def test_dependency_fault_deactivates_multilevel_subtree_once(self):
        context = MiddlewareContext(clock=ManualClock(0))
        sensor = context.create_node("sensor")
        planner = context.create_node("planner", dependencies=("sensor",))
        follower = context.create_node("follower", dependencies=("planner",))
        context.start()

        sensor.deactivate()
        faults = context.supervisor.check_health()

        self.assertEqual(faults, ("/planner",))
        self.assertEqual(sensor.state, LifecycleState.INACTIVE)
        self.assertEqual(planner.state, LifecycleState.INACTIVE)
        self.assertEqual(follower.state, LifecycleState.INACTIVE)
        recorded_planner_faults = [
            item for item in context.supervisor.snapshot()["faults"]
            if item[1] == "/planner"
            and item[2].startswith("dependency_inactive:")
        ]
        self.assertEqual(len(recorded_planner_faults), 1)
        self.assertFalse(context.supervisor.snapshot()["started"])

        recovered = context.supervisor.recover_subtree("sensor")
        self.assertEqual(recovered, ("/sensor", "/planner", "/follower"))
        self.assertTrue(context.supervisor.snapshot()["started"])
        context.shutdown()

    def test_health_faults_active_dependents_when_dependency_is_deactivated_out_of_band(self):
        context = MiddlewareContext(clock=ManualClock(0))
        sensor = context.create_node("sensor")
        planner = context.create_node("planner", dependencies=("sensor",))
        context.start()

        # Direct lifecycle use is supported by Node, so Supervisor health must
        # detect when that bypass leaves an ACTIVE consumer without its input.
        sensor.deactivate()
        snapshot = context.supervisor.snapshot()
        self.assertFalse(snapshot["started"])
        self.assertEqual(sensor.state, LifecycleState.INACTIVE)
        self.assertEqual(planner.state, LifecycleState.ACTIVE)

        faults = context.supervisor.check_health()
        self.assertEqual(faults, ("/planner",))
        self.assertEqual(planner.state, LifecycleState.INACTIVE)
        self.assertFalse(context.supervisor.snapshot()["started"])
        self.assertTrue(any(
            item[1] == "/planner"
            and item[2].startswith("dependency_inactive:/sensor")
            for item in context.supervisor.snapshot()["faults"]
        ))

        recovered = context.supervisor.recover_subtree("sensor")
        self.assertEqual(recovered, ("/sensor", "/planner"))
        self.assertEqual(sensor.state, LifecycleState.ACTIVE)
        self.assertEqual(planner.state, LifecycleState.ACTIVE)
        self.assertTrue(context.supervisor.snapshot()["started"])
        context.shutdown()

    def test_start_all_reconciles_stale_started_flag_after_manual_node_deactivation(self):
        context = MiddlewareContext(clock=ManualClock(0))
        sensor = context.create_node("sensor")
        planner = context.create_node("planner", dependencies=("sensor",))
        context.start()

        sensor.deactivate()
        self.assertFalse(context.supervisor.snapshot()["started"])

        restarted = context.start()
        self.assertEqual(restarted, ("/sensor", "/planner"))
        self.assertEqual(sensor.state, LifecycleState.ACTIVE)
        self.assertEqual(planner.state, LifecycleState.ACTIVE)
        self.assertTrue(context.supervisor.snapshot()["started"])
        context.shutdown()

    def test_health_check_defers_dependency_fault_while_node_transition_is_active(self):
        activation_entered = threading.Event()
        release_activation = threading.Event()

        class PausableNode(Node):
            def __init__(self, name, bus, **kwargs):
                super().__init__(name, bus, **kwargs)
                self.pause_next_activation = False

            def on_activate(self):
                if self.pause_next_activation:
                    activation_entered.set()
                    if not release_activation.wait(2.0):
                        raise AssertionError("activation test did not release node")

        context = MiddlewareContext(clock=ManualClock(0))
        sensor = context.create_node("sensor", node_class=PausableNode)
        planner = context.create_node("planner", dependencies=("sensor",))
        context.start()
        sensor.deactivate()
        sensor.pause_next_activation = True

        activation_errors = []

        def activate_sensor():
            try:
                sensor.activate()
            except Exception as exc:
                activation_errors.append(exc)

        thread = threading.Thread(target=activate_sensor)
        thread.start()
        self.assertTrue(activation_entered.wait(1.0))

        self.assertEqual(context.supervisor.check_health(), ())
        self.assertEqual(planner.state, LifecycleState.ACTIVE)
        snapshot = context.supervisor.snapshot()
        self.assertFalse(snapshot["started"])
        self.assertTrue(snapshot["nodes"]["/sensor"]["lifecycle_transition_in_progress"])

        release_activation.set()
        thread.join(1.0)
        self.assertFalse(thread.is_alive())
        self.assertFalse(activation_errors)
        self.assertEqual(sensor.state, LifecycleState.ACTIVE)
        self.assertEqual(context.supervisor.check_health(), ())
        self.assertTrue(context.supervisor.snapshot()["started"])
        context.shutdown()

    def test_closed_callback_gate_is_a_supervisor_health_fault_and_subtree_recovers(self):
        context = MiddlewareContext(clock=ManualClock(0))
        sensor = context.create_node("sensor")
        planner = context.create_node("planner", dependencies=("sensor",))
        context.start()

        sensor._callback_gate.close()
        snapshot = context.supervisor.snapshot()
        self.assertFalse(snapshot["started"])
        self.assertFalse(snapshot["nodes"]["/sensor"]["callbacks_accepting"])
        self.assertEqual(snapshot["nodes"]["/sensor"]["callbacks_in_flight"], 0)
        self.assertEqual(planner.state, LifecycleState.ACTIVE)

        faults = context.supervisor.check_health()
        self.assertEqual(faults, ("/sensor",))
        self.assertEqual(sensor.state, LifecycleState.INACTIVE)
        self.assertEqual(planner.state, LifecycleState.INACTIVE)
        self.assertFalse(context.supervisor.snapshot()["started"])
        self.assertTrue(any(
            item[1] == "/sensor" and item[2] == "callback_gate_closed"
            for item in context.supervisor.snapshot()["faults"]
        ))

        recovered = context.supervisor.recover_subtree("sensor")
        self.assertEqual(recovered, ("/sensor", "/planner"))
        self.assertEqual(sensor.state, LifecycleState.ACTIVE)
        self.assertEqual(planner.state, LifecycleState.ACTIVE)
        self.assertTrue(context.supervisor.snapshot()["started"])
        context.shutdown()

    def test_recover_subtree_rolls_back_earlier_nodes_when_later_activation_fails(self):
        class FailOnceNode(Node):
            def __init__(self, name, bus, **kwargs):
                super().__init__(name, bus, **kwargs)
                self.fail_next_activation = False

            def on_activate(self):
                if self.fail_next_activation:
                    self.fail_next_activation = False
                    raise RuntimeError("injected dependent activation failure")

        context = MiddlewareContext(clock=ManualClock(0))
        sensor = context.create_node("sensor")
        planner = context.create_node(
            "planner",
            dependencies=("sensor",),
            node_class=FailOnceNode,
        )
        context.start()
        context.supervisor.report_fault("sensor", "camera stream stopped")
        self.assertEqual(sensor.state, LifecycleState.INACTIVE)
        self.assertEqual(planner.state, LifecycleState.INACTIVE)

        planner.fail_next_activation = True
        with self.assertRaisesRegex(RuntimeError, "injected dependent activation failure"):
            context.supervisor.recover_subtree("sensor")

        self.assertEqual(sensor.state, LifecycleState.INACTIVE)
        self.assertEqual(planner.state, LifecycleState.ERROR)
        self.assertFalse(sensor._callback_gate.accepting)
        self.assertFalse(planner._callback_gate.accepting)
        self.assertFalse(context.supervisor.snapshot()["started"])
        self.assertEqual(
            context.supervisor._faulting,
            {"/sensor", "/planner"},
        )
        self.assertTrue(any(
            item[1] == "recovery_failed"
            for item in context.supervisor.snapshot()["faults"]
        ))

        recovered = context.supervisor.recover_subtree("sensor")
        self.assertEqual(recovered, ("/sensor", "/planner"))
        self.assertEqual(sensor.state, LifecycleState.ACTIVE)
        self.assertEqual(planner.state, LifecycleState.ACTIVE)
        self.assertTrue(context.supervisor.snapshot()["started"])
        self.assertFalse(context.supervisor._faulting)
        context.shutdown()

    def test_failed_startup_records_rollback_failure_for_started_nodes(self):
        class RollbackFailureNode(Node):
            def __init__(self, name, bus, **kwargs):
                super().__init__(name, bus, **kwargs)
                self.fail_next_deactivation = True

            def on_deactivate(self):
                if self.fail_next_deactivation:
                    self.fail_next_deactivation = False
                    raise RuntimeError("injected rollback deactivate failure")

        class StartupFailureNode(Node):
            def on_activate(self):
                raise RuntimeError("injected startup failure")

        context = MiddlewareContext(clock=ManualClock(0))
        first = context.create_node("first", node_class=RollbackFailureNode)
        context.create_node("second", node_class=StartupFailureNode)

        with self.assertRaisesRegex(RuntimeError, "injected startup failure"):
            context.start()

        self.assertEqual(first.state, LifecycleState.ERROR)
        self.assertTrue(first._error_recovery_safe)
        self.assertFalse(context.supervisor.snapshot()["started"])
        faults = context.supervisor.snapshot()["faults"]
        self.assertTrue(any(
            item[1] == "startup_rollback_failed"
            and "/first" in item[2]
            and "injected rollback deactivate failure" in item[2]
            for item in faults
        ))
        self.assertTrue(any(item[1] == "startup_failed" for item in faults))

        recovered = context.supervisor.recover("first")
        self.assertEqual(recovered, LifecycleState.ACTIVE)
        self.assertFalse(context.supervisor.snapshot()["started"])
        context.shutdown()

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
