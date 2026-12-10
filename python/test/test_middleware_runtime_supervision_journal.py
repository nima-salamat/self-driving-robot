"""Runtime supervision, journaling, remapping, and lifecycle regression tests."""
import unittest

from middleware import (
    LifecycleState, ManualClock, MiddlewareContext, Node, ParameterDescriptor,
    QoSProfile, LivelinessPolicy, TopicBus,
)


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


if __name__ == "__main__":
    unittest.main()
