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
        runtime.shutdown()


if __name__ == "__main__":
    unittest.main()
