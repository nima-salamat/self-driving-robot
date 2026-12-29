"""Regression tests for ROS 2-aligned lifecycle and parameter contracts."""

import unittest

from middleware import (
    LifecycleState,
    ManualClock,
    MiddlewareContext,
    ParameterDescriptor,
    ParameterStore,
)


class LifecycleAndParameterTests(unittest.TestCase):
    def test_node_cleanup_allows_safe_reconfiguration(self):
        clock = ManualClock(10_000)
        runtime = MiddlewareContext(clock=clock)
        node = runtime.create_node("reconfigurable")
        configured = []

        def on_configure():
            index = len(configured) + 1
            configured.append(index)
            node.create_publisher(f"/reconfigure/status_{index}", int)

        node.on_configure = on_configure
        node.configure()
        first_publisher = node.publishers[0]
        node.activate()
        self.assertEqual(first_publisher.publish(1), 0)
        node.deactivate()
        node.cleanup()

        self.assertEqual(node.state, LifecycleState.UNCONFIGURED)
        self.assertTrue(first_publisher.closed)
        self.assertEqual(node.publishers, ())
        self.assertNotIn("/reconfigure/status_1", runtime.graph()["topics"])

        node.configure()
        self.assertEqual(len(node.publishers), 1)
        self.assertNotEqual(node.publishers[0], first_publisher)
        node.activate()
        node.shutdown()

        transitions = node.transition_history
        self.assertEqual(
            [event.transition for event in transitions],
            ["configure", "activate", "deactivate", "cleanup", "configure", "activate", "shutdown"],
        )
        self.assertTrue(all(event.success for event in transitions))
        self.assertEqual(
            [event.sequence for event in transitions],
            list(range(1, len(transitions) + 1)),
        )
        self.assertTrue(all(event.timestamp_ns == clock.now_ns() for event in transitions))
        event_types = {event.event_type for event in runtime.journal.snapshot()}
        self.assertIn("topic_publish", event_types)
        self.assertIn("lifecycle_transition", event_types)
        runtime.shutdown()

    def test_cleanup_failure_is_recorded_and_node_enters_error(self):
        runtime = MiddlewareContext(clock=ManualClock(1))
        node = runtime.create_node("cleanup_failure")
        node.configure()
        node.activate()
        node.deactivate()

        def fail_cleanup():
            raise RuntimeError("cannot release device")

        node.on_cleanup = fail_cleanup
        with self.assertRaisesRegex(RuntimeError, "cannot release device"):
            node.cleanup()
        self.assertEqual(node.state, LifecycleState.ERROR)
        event = node.transition_history[-1]
        self.assertEqual(event.transition, "cleanup")
        self.assertFalse(event.success)
        self.assertIn("cannot release device", event.error)
        runtime.shutdown()

    def test_failed_configure_can_be_retried_after_successful_error_cleanup(self):
        runtime = MiddlewareContext(clock=ManualClock(0))
        node = runtime.create_node("retryable_camera")
        configure_attempts = []
        cleanup_attempts = []

        def configure():
            configure_attempts.append(len(configure_attempts) + 1)
            if len(configure_attempts) == 1:
                raise RuntimeError("camera device is temporarily busy")

        node.on_configure = configure
        node.on_cleanup = lambda: cleanup_attempts.append("released")

        with self.assertRaisesRegex(RuntimeError, "temporarily busy"):
            node.configure()
        self.assertEqual(node.state, LifecycleState.ERROR)
        self.assertTrue(node._error_recovery_safe)

        self.assertEqual(runtime.supervisor.recover("retryable_camera"), LifecycleState.ACTIVE)
        self.assertIs(runtime.nodes.get("retryable_camera"), node)
        self.assertEqual(configure_attempts, [1, 2])
        self.assertEqual(cleanup_attempts, ["released"])
        runtime.shutdown()

    def test_error_node_is_not_recoverable_when_cleanup_fails(self):
        runtime = MiddlewareContext(clock=ManualClock(0))
        node = runtime.create_node("unsafe_retry")
        node.on_configure = lambda: (_ for _ in ()).throw(RuntimeError("configure failed"))
        node.on_cleanup = lambda: (_ for _ in ()).throw(RuntimeError("resource still busy"))
        with self.assertRaisesRegex(RuntimeError, "configure failed"):
            node.configure()
        self.assertEqual(node.state, LifecycleState.ERROR)
        self.assertFalse(node._error_recovery_safe)
        with self.assertRaisesRegex(RuntimeError, "cleanup was not confirmed"):
            runtime.supervisor.recover("unsafe_retry")
        runtime.shutdown()

    def test_parameter_descriptors_read_only_and_change_journal(self):
        store = ParameterStore(event_history_limit=2)
        store.declare(
            "camera/serial",
            "OV5647",
            descriptor=ParameterDescriptor(
                description="Camera sensor identity",
                read_only=True,
                additional_constraints="Set at hardware provisioning time",
            ),
        )
        store.declare("camera/fps", 30, validator=lambda value: isinstance(value, int) and value > 0)

        descriptor = store.get_descriptor("camera/serial")
        self.assertTrue(descriptor.read_only)
        self.assertEqual(descriptor.description, "Camera sensor identity")
        version_before = store.version
        with self.assertRaises(PermissionError):
            store.set_many({"camera/fps": 60, "camera/serial": "other"})
        self.assertEqual(store.get("camera/fps"), 30)
        self.assertEqual(store.version, version_before)

        store.set("camera/fps", 45)
        store.set("camera/fps", 50)
        store.set("camera/fps", 55)
        self.assertEqual([event.version for event in store.events], [version_before + 2, version_before + 3])
        self.assertEqual(store.events[-1].changed["camera/fps"], 55)
        self.assertEqual(store.get("camera/fps"), 55)

    def test_node_declares_parameter_metadata_without_breaking_legacy_api(self):
        runtime = MiddlewareContext(clock=ManualClock(5))
        node = runtime.create_node("camera")
        node.declare_parameter(
            "device",
            "/dev/video0",
            descriptor=ParameterDescriptor(description="Physical camera path", read_only=True),
        )
        node.declare_parameter("fps", 30, validator=lambda value: value > 0)
        self.assertEqual(node.get_parameter("fps"), 30)
        with self.assertRaises(PermissionError):
            node.set_parameter("device", "/dev/video1")
        node.set_parameter("fps", 45)
        self.assertEqual(runtime.parameters.get_descriptor("camera/device").description, "Physical camera path")
        self.assertIn(
            "parameters_changed",
            {event.event_type for event in runtime.journal.snapshot()},
        )
        runtime.shutdown()


    def test_supervisor_orders_startup_and_deactivates_dependents(self):
        runtime = MiddlewareContext(clock=ManualClock(100))
        planner = runtime.create_node("planner", dependencies=("sensor",))
        sensor = runtime.create_node("sensor")
        started = runtime.supervisor.start_all()
        self.assertEqual(started, ("/sensor", "/planner"))
        self.assertEqual(sensor.state, LifecycleState.ACTIVE)
        self.assertEqual(planner.state, LifecycleState.ACTIVE)

        runtime.supervisor.report_fault("sensor", "sensor stream lost")
        self.assertEqual(sensor.state, LifecycleState.INACTIVE)
        self.assertEqual(planner.state, LifecycleState.INACTIVE)

        runtime.supervisor.recover("sensor")
        runtime.supervisor.recover("planner")
        self.assertEqual(sensor.state, LifecycleState.ACTIVE)
        self.assertEqual(planner.state, LifecycleState.ACTIVE)
        event_types = {event.event_type for event in runtime.journal.snapshot()}
        self.assertIn("supervisor_started", event_types)
        self.assertIn("supervisor_fault", event_types)
        self.assertIn("supervisor_node_recovered", event_types)
        runtime.shutdown()


if __name__ == "__main__":
    unittest.main()
