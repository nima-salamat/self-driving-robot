"""Contract tests for the extended robot middleware primitives."""
import unittest

from middleware import (
    EventJournal, ManualClock, MiddlewareContext, SchemaRegistry,
    Transform3D, TransformBuffer,
)


class MiddlewareAdvancedTests(unittest.TestCase):
    def test_schema_registry_requires_explicit_compatibility(self):
        registry = SchemaRegistry()
        registry.register(
            "robot.motion.command", "1.0", dict,
            fields=("speed", "steering"), units="normalized",
        )
        registry.register(
            "robot.motion.command", "1.1", dict,
            fields=("speed", "steering", "confidence"), units="normalized",
            compatible_versions=("1.0",),
        )
        self.assertTrue(registry.accepts(
            "robot.motion.command", "1.1", "robot.motion.command", "1.0"
        ))
        self.assertFalse(registry.accepts(
            "robot.motion.command", "1.0", "robot.motion.command", "1.1"
        ))
        self.assertEqual(
            registry.validate("robot.motion.command", "1.0", {"speed": 1, "steering": 0}),
            {"speed": 1, "steering": 0},
        )
        with self.assertRaises(TypeError):
            registry.validate("robot.motion.command", "1.0", [])
        with self.assertRaises(ValueError):
            registry.register("robot.motion.command", "1.0", list)

    def test_schema_registry_rejects_implicit_or_malformed_versions(self):
        registry = SchemaRegistry()
        with self.assertRaises(ValueError):
            registry.register("Robot.Motion", "1.0", dict)
        with self.assertRaises(ValueError):
            registry.register("robot.motion", "v1", dict)
        with self.assertRaises(ValueError):
            registry.register("robot.motion", (1, -1), dict)

    def test_topic_endpoints_enforce_explicit_schema_compatibility(self):
        context = MiddlewareContext(clock=ManualClock(0))
        context.schemas.register("robot.motion", "1.0", dict, fields=("speed",))
        context.schemas.register(
            "robot.motion", "1.1", dict,
            fields=("speed", "confidence"), compatible_versions=("1.0",),
        )
        producer = context.create_node("schema_producer")
        consumer = context.create_node("schema_consumer")
        publisher = producer.create_publisher(
            "/schema/compatible", dict,
            schema_name="robot.motion", schema_version="1.0",
        )
        subscription = consumer.create_subscription(
            "/schema/compatible", dict, lambda value: None,
            schema_name="robot.motion", schema_version="1.1",
        )
        self.assertEqual(publisher.schema_version, "1.0")
        self.assertEqual(subscription.schema_version, "1.1")

        newer = context.create_node("newer_producer")
        newer.create_publisher(
            "/schema/incompatible", dict,
            schema_name="robot.motion", schema_version="1.1",
        )
        old_consumer = context.create_node("old_consumer")
        with self.assertRaises(ValueError):
            old_consumer.create_subscription(
                "/schema/incompatible", dict, lambda value: None,
                schema_name="robot.motion", schema_version="1.0",
            )
        with self.assertRaises(ValueError):
            old_consumer.create_subscription(
                "/schema/incompatible", dict, lambda value: None,
            )

        invalid = context.create_node("invalid_schema")
        with self.assertRaises(LookupError):
            invalid.create_publisher(
                "/schema/unregistered", dict,
                schema_name="robot.unknown", schema_version="1.0",
            )
        # A failed endpoint creation must not leave a stale topic type behind.
        replacement = invalid.create_publisher("/schema/unregistered", str)
        self.assertEqual(replacement.message_type, str)
        self.assertEqual(
            context.graph()["topics"]["/schema/compatible"]["qos"]["publishers"][0]["schema_name"],
            "robot.motion",
        )
        context.shutdown()

    def test_transform_lookup_interpolates_translation(self):
        buffer = TransformBuffer(max_interpolation_gap_ns=100)
        buffer.set_transform("odom", "base_link", 0, (0, 0, 0))
        buffer.set_transform("odom", "base_link", 100, (10, 0, 0))
        result = buffer.lookup("odom", "base_link", 50)
        self.assertAlmostEqual(result.translation[0], 5.0)
        self.assertAlmostEqual(result.translation[1], 0.0)

    def test_transform_lookup_uses_latest_common_time_across_chain(self):
        buffer = TransformBuffer(max_interpolation_gap_ns=100)
        buffer.set_transform("map", "odom", 0, (0, 0, 0))
        buffer.set_transform("map", "odom", 100, (10, 0, 0))
        buffer.set_transform("odom", "base", 0, (0, 0, 0))
        buffer.set_transform("odom", "base", 50, (5, 0, 0))
        result = buffer.lookup("map", "base")
        self.assertAlmostEqual(result.translation[0], 10.0)

    def test_transform_lookup_composes_and_inverts_edges(self):
        buffer = TransformBuffer()
        buffer.set_transform("map", "odom", 1, (10, 0, 0), static=True)
        buffer.set_transform("odom", "base_link", 1, (0, 2, 0), static=True)
        result = buffer.lookup("map", "base_link", 0)
        self.assertEqual(result.translation, (10.0, 2.0, 0.0))
        inverse = buffer.lookup("base_link", "map", 0)
        round_trip = result.compose(inverse)
        for value in round_trip.translation:
            self.assertAlmostEqual(value, 0.0)

    def test_transform_rejects_stale_and_out_of_order_samples(self):
        buffer = TransformBuffer(max_interpolation_gap_ns=20)
        buffer.set_transform("odom", "base", 10, (0, 0, 0))
        buffer.set_transform("odom", "base", 100, (1, 0, 0))
        with self.assertRaises(LookupError):
            buffer.lookup("odom", "base", 50)
        with self.assertRaises(ValueError):
            buffer.set_transform("odom", "base", 90, (2, 0, 0))
        with self.assertRaises(LookupError):
            buffer.lookup("odom", "base", 101)

    def test_transform_graph_rejects_multiple_parents_and_cycles(self):
        buffer = TransformBuffer()
        buffer.set_transform("map", "odom", 0, static=True)
        buffer.set_transform("odom", "base", 0, static=True)
        with self.assertRaises(ValueError):
            buffer.set_transform("other", "base", 0, static=True)
        with self.assertRaises(ValueError):
            buffer.set_transform("base", "map", 0, static=True)

    def test_transform_quaternion_is_normalized_and_zero_rejected(self):
        transform = Transform3D(rotation_xyzw=(0, 0, 0, 2))
        self.assertEqual(transform.rotation_xyzw, (0.0, 0.0, 0.0, 1.0))
        with self.assertRaises(ValueError):
            Transform3D(rotation_xyzw=(0, 0, 0, 0))

    def test_journal_is_bounded_and_never_accepts_payload_objects(self):
        clock = ManualClock(100)
        journal = EventJournal(clock, capacity=2)
        journal.record("node.started", node="camera")
        journal.record("frame.received", node="camera", topic="/sensors/camera/image")
        journal.record("frame.dropped", details={"reason": "stale"})
        self.assertEqual(journal.dropped, 1)
        events = journal.snapshot()
        self.assertEqual([event.sequence for event in events], [2, 3])
        with self.assertRaises(TypeError):
            journal.record("bad.payload", details={"frame": object()})

    def test_supervisor_starts_dependencies_and_stops_dependents_on_timeout(self):
        clock = ManualClock(0)
        context = MiddlewareContext(clock=clock)
        camera = context.create_node("camera", heartbeat_timeout_ns=100)
        perception = context.create_node("perception", dependencies=("camera",))
        behavior = context.create_node("behavior", dependencies=("perception",))
        self.assertEqual(
            context.supervisor.start_all(), ("/camera", "/perception", "/behavior")
        )
        self.assertTrue(all(
            node.state.value == "active" for node in (camera, perception, behavior)
        ))
        clock.advance_ns(101)
        self.assertEqual(context.supervisor.check_health(), ("/camera",))
        self.assertEqual(camera.state.value, "inactive")
        self.assertEqual(perception.state.value, "inactive")
        self.assertEqual(behavior.state.value, "inactive")
        with self.assertRaises(RuntimeError):
            context.supervisor.recover("perception")
        context.supervisor.recover("camera")
        context.supervisor.recover("perception")
        context.supervisor.recover("behavior")
        self.assertTrue(all(
            node.state.value == "active" for node in (camera, perception, behavior)
        ))
        context.shutdown()

    def test_supervisor_rejects_cycles_and_unknown_dependencies(self):
        context = MiddlewareContext(clock=ManualClock(0))
        context.create_node("first", dependencies=("second",))
        context.create_node("second", dependencies=("first",))
        with self.assertRaises(ValueError):
            context.supervisor.start_all()
        context.shutdown()

    def test_context_exposes_extension_graph_and_closes_cleanly(self):
        context = MiddlewareContext(clock=ManualClock(0))
        node = context.create_node("observer")
        context.schemas.register("robot.test.sample", "1.0", dict)
        context.transforms.set_transform("map", "base", 0, static=True)
        graph = context.graph()
        self.assertIn("robot.test.sample", [item["name"] for item in graph["schemas"]])
        self.assertEqual(graph["frames"], ("base", "map"))
        self.assertIn("/observer", graph["supervisor"]["nodes"])
        node.configure()
        node.activate()
        self.assertEqual(context.shutdown(), ())


if __name__ == "__main__":
    unittest.main()
