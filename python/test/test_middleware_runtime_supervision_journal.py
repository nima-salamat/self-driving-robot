"""Runtime supervision, journaling, remapping, and lifecycle regression tests."""
import threading
import unittest

from middleware import (
    LifecycleState, ManualClock, MiddlewareContext, Node, ParameterDescriptor,
    QoSProfile, LivelinessPolicy, TopicBus,
)


class SnapshotProbeNode(Node):
    def on_deactivate(self):
        completed = []
        worker = threading.Thread(
            target=lambda: (self.context.supervisor.snapshot(), completed.append(True)),
            daemon=True,
        )
        worker.start()
        worker.join(0.25)
        self.snapshot_completed_during_deactivate = bool(completed)


class RuntimeSupervisionTests(unittest.TestCase):
    def test_namespaced_remapping_is_applied_once(self):
        node = Node(
            "camera", TopicBus(), namespace="/robot/front",
            remappings={"image": "sensors/image_raw"},
        )
        publisher = node.create_publisher("image", int)
        private = node.create_publisher("~/status", str)
        self.assertEqual(node.resolve_name("image"), "/robot/front/sensors/image_raw")
        self.assertEqual(publisher.topic, "/robot/front/sensors/image_raw")
        self.assertEqual(private.topic, "/robot/front/camera/status")

    def test_supervisor_starts_nodes_in_dependency_order(self):
        context = MiddlewareContext(ManualClock())
        planner = context.create_node("planner", dependencies=("camera",))
        camera = context.create_node("camera")
        started = context.start()
        self.assertEqual(started, ("/camera", "/planner"))
        self.assertEqual(camera.state, LifecycleState.ACTIVE)
        self.assertEqual(planner.state, LifecycleState.ACTIVE)
        context.shutdown()

    def test_heartbeat_failure_deactivates_dependent_nodes(self):
        clock = ManualClock(100)
        context = MiddlewareContext(clock)
        camera = context.create_node("camera", heartbeat_timeout_ns=10)
        planner = context.create_node(
            "planner", dependencies=("camera",), heartbeat_timeout_ns=10
        )
        context.start()
        camera.heartbeat()
        planner.heartbeat()
        clock.advance_ns(11)
        context.executor.spin_once()
        self.assertEqual(camera.state, LifecycleState.INACTIVE)
        self.assertEqual(planner.state, LifecycleState.INACTIVE)
        faults = context.supervisor.snapshot()["faults"]
        self.assertTrue(any(item[1] == "/camera" for item in faults))
        self.assertTrue(any(event.event_type == "supervisor_fault" for event in context.journal.snapshot()))
        context.shutdown()

    def test_non_critical_fault_marks_partial_graph_not_started(self):
        context = MiddlewareContext(clock=ManualClock(0))
        sensor = context.create_node("sensor")
        planner = context.create_node("planner", dependencies=("sensor",))
        context.start()
        self.assertTrue(context.supervisor.snapshot()["started"])

        context.supervisor.report_fault("planner", "planner worker failed")

        snapshot = context.supervisor.snapshot()
        self.assertFalse(snapshot["started"])
        self.assertEqual(sensor.state, LifecycleState.ACTIVE)
        self.assertEqual(planner.state, LifecycleState.INACTIVE)
        with self.assertRaisesRegex(RuntimeError, "Start the middleware context"):
            context.start_runner()

        context.supervisor.recover("planner")
        self.assertTrue(context.supervisor.snapshot()["started"])
        context.shutdown()

    def test_supervisor_does_not_hold_registry_lock_during_lifecycle_hooks(self):
        context = MiddlewareContext(clock=ManualClock(0))
        node = context.create_node("lock_probe", node_class=SnapshotProbeNode)
        context.start()
        context.supervisor.report_fault("lock_probe", "lock regression")
        self.assertTrue(node.snapshot_completed_during_deactivate)
        context.shutdown()

    def test_supervisor_recovers_a_failed_dependency_subtree_in_order(self):
        context = MiddlewareContext(clock=ManualClock(0))
        planner = context.create_node("planner", dependencies=("sensor",))
        sensor = context.create_node("sensor")
        context.start()
        context.supervisor.report_fault("sensor", "sensor stream lost")
        self.assertEqual(sensor.state, LifecycleState.INACTIVE)
        self.assertEqual(planner.state, LifecycleState.INACTIVE)

        recovered = context.supervisor.recover_subtree("sensor")
        self.assertEqual(recovered, ("/sensor", "/planner"))
        self.assertEqual(sensor.state, LifecycleState.ACTIVE)
        self.assertEqual(planner.state, LifecycleState.ACTIVE)
        context.shutdown()

    def test_supervisor_fault_history_is_bounded_and_reports_dropped_events(self):
        context = MiddlewareContext(clock=ManualClock(0), fault_history_limit=2)
        context.create_node("diagnostics")
        for index in range(5):
            context.supervisor.report_fault("diagnostics", f"fault-{index}")
        snapshot = context.supervisor.snapshot()
        self.assertEqual(len(snapshot["faults"]), 2)
        self.assertEqual(snapshot["faults_dropped"], 3)
        context.shutdown()

    def test_critical_heartbeat_failure_stops_all_nodes(self):
        clock = ManualClock(0)
        context = MiddlewareContext(clock)
        critical = context.create_node("safety", heartbeat_timeout_ns=5, critical=True)
        other = context.create_node("logger")
        context.start()
        critical.heartbeat()
        clock.advance_ns(6)
        context.executor.spin_once()
        self.assertEqual(critical.state, LifecycleState.INACTIVE)
        self.assertEqual(other.state, LifecycleState.INACTIVE)
        self.assertFalse(context.supervisor.snapshot()["started"])
        context.shutdown()

    def test_heartbeat_requires_active_supervised_node(self):
        context = MiddlewareContext()
        node = context.create_node("camera")
        with self.assertRaises(RuntimeError):
            node.heartbeat()
        context.shutdown()

    def test_supervisor_rejects_dependency_cycles(self):
        context = MiddlewareContext()
        context.create_node("camera", dependencies=("planner",))
        context.create_node("planner", dependencies=("camera",))
        with self.assertRaisesRegex(ValueError, "cycle"):
            context.start()
        context.shutdown()

    def test_parameter_update_lifecycle_and_topic_publish_are_journaled(self):
        context = MiddlewareContext(ManualClock(20))
        node = context.create_node("camera")
        publisher = node.create_publisher("/sensors/camera/status", str)
        node.declare_parameter("fps", 30)
        node.set_parameter("fps", 60)
        node.configure()
        node.activate()
        publisher.publish("ready")
        events = context.journal.snapshot()
        event_types = [event.event_type for event in events]
        self.assertIn("parameters_changed", event_types)
        self.assertIn("lifecycle_transition", event_types)
        self.assertIn("topic_publish", event_types)
        publish_event = next(event for event in events if event.event_type == "topic_publish")
        self.assertEqual(publish_event.topic, "/sensors/camera/status")
        self.assertNotIn("ready", repr(publish_event))
        context.shutdown()

    def test_journal_tail_returns_newest_bounded_metadata_events(self):
        context = MiddlewareContext(clock=ManualClock(100))
        for index in range(5):
            context.journal.record(
                "diagnostic_event",
                node="/runtime",
                details={"index": index},
            )

        tail = context.journal.tail(limit=2)
        self.assertEqual([event.sequence for event in tail], [4, 5])
        self.assertEqual([dict(event.details)["index"] for event in tail], [3, 4])
        self.assertEqual(context.journal.latest_sequence, 5)
        with self.assertRaises(ValueError):
            context.journal.tail(limit=0)
        context.shutdown()

    def test_read_only_parameter_descriptor_is_enforced(self):
        context = MiddlewareContext()
        node = context.create_node("controller")
        node.declare_parameter(
            "max_speed", 100,
            descriptor=ParameterDescriptor(read_only=True),
        )
        with self.assertRaises(PermissionError):
            node.set_parameter("max_speed", 80)
        context.shutdown()

    def test_safety_critical_parameters_fail_closed_without_disarmed_guard(self):
        context = MiddlewareContext()
        node = context.create_node("controller")
        node.declare_parameter(
            "max_pwm",
            100,
            descriptor=ParameterDescriptor(requires_disarmed=True),
        )
        with self.assertRaises(PermissionError):
            context.parameters.set("controller/max_pwm", 120)
        self.assertEqual(context.parameters.get("controller/max_pwm"), 100)

        context.parameters.set_safety_guard(lambda name, value, descriptor: False)
        with self.assertRaises(PermissionError):
            context.parameters.set("controller/max_pwm", 120)
        self.assertEqual(context.parameters.get("controller/max_pwm"), 100)

        context.parameters.set_safety_guard(lambda name, value, descriptor: True)
        context.parameters.set("controller/max_pwm", 120)
        self.assertEqual(context.parameters.get("controller/max_pwm"), 120)
        context.shutdown()

    def test_node_timer_runs_only_while_active_and_closes_on_cleanup(self):
        clock = ManualClock(100)
        context = MiddlewareContext(clock)
        node = context.create_node("periodic")
        events = []
        timer = node.create_timer(10, events.append)

        context.executor.spin_once()
        self.assertEqual(events, [])
        node.configure()
        context.executor.spin_once()
        self.assertEqual(events, [])

        node.activate()
        clock.advance_ns(9)
        context.executor.spin_once()
        self.assertEqual(events, [])
        clock.advance_ns(1)
        context.executor.spin_once()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].scheduled_ns, 110)

        node.deactivate()
        clock.advance_ns(100)
        context.executor.spin_once()
        self.assertEqual(len(events), 1)

        node.activate()
        clock.advance_ns(10)
        context.executor.spin_once()
        self.assertEqual(len(events), 2)

        node.deactivate()
        node.cleanup()
        self.assertTrue(timer.closed)
        self.assertNotIn(timer, context.executor._timers)
        context.shutdown()

    def test_timer_rejects_non_boolean_start_immediately(self):
        context = MiddlewareContext()
        node = context.create_node("timer_validation")
        with self.assertRaises(TypeError):
            node.create_timer(10, lambda event: None, start_immediately="yes")
        context.shutdown()

    def test_manual_liveliness_lease_expires_and_can_be_asserted(self):
        clock = ManualClock(0)
        bus = TopicBus(clock=clock)
        node = Node("heartbeat", bus)
        publisher = node.create_publisher(
            "/system/heartbeat", int,
            qos=QoSProfile(
                liveliness=LivelinessPolicy.MANUAL_BY_TOPIC,
                liveliness_lease_duration_ns=10,
            ),
        )
        node.configure()
        node.activate()
        clock.advance_ns(10)
        lost = bus.check_liveliness()
        self.assertEqual(len(lost), 1)
        self.assertFalse(publisher.liveliness_alive)
        self.assertTrue(publisher.assert_liveliness())
        self.assertTrue(publisher.liveliness_alive)
        clock.advance_ns(10)
        self.assertEqual(len(bus.check_liveliness()), 1)
        node.shutdown()


    def test_single_node_recovery_failure_remains_faulted_and_can_retry(self):
        class RecoverOnceNode(Node):
            def __init__(self, name, bus, **kwargs):
                super().__init__(name, bus, **kwargs)
                self.fail_next_activation = False

            def on_activate(self):
                if self.fail_next_activation:
                    self.fail_next_activation = False
                    raise RuntimeError("synthetic activation failure")

        context = MiddlewareContext(clock=ManualClock(0))
        node = context.create_node("recover_once", node_class=RecoverOnceNode)
        context.start()
        context.supervisor.report_fault("recover_once", "test fault")
        node.fail_next_activation = True

        with self.assertRaisesRegex(RuntimeError, "synthetic activation failure"):
            context.supervisor.recover("recover_once")

        self.assertEqual(node.state, LifecycleState.ERROR)
        self.assertFalse(context.supervisor.snapshot()["started"])
        self.assertIn("/recover_once", context.supervisor._faulting)
        self.assertTrue(any(
            item[1] == "recovery_failed" for item in context.supervisor.snapshot()["faults"]
        ))

        recovered = context.supervisor.recover_subtree("recover_once")
        self.assertEqual(recovered, ("/recover_once",))
        self.assertEqual(node.state, LifecycleState.ACTIVE)
        self.assertTrue(context.supervisor.snapshot()["started"])
        self.assertNotIn("/recover_once", context.supervisor._faulting)
        context.shutdown()

if __name__ == "__main__":
    unittest.main()
