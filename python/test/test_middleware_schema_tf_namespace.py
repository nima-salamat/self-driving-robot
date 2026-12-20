"""Regression tests for ROS 2-inspired namespace, schema, transform and QoS behavior."""
import math
import unittest

from middleware import (
    BackpressureError, DurabilityPolicy, Executor, ManualClock, MiddlewareContext,
    Node, QoSProfile, ReliabilityPolicy, SchemaRegistry, Transform3D,
    TransformBuffer, TransformStamped, TopicBus,
)


class MiddlewareExtensionTests(unittest.TestCase):
    def test_node_resolves_absolute_relative_and_private_names(self):
        bus = TopicBus()
        node = Node("camera", bus, namespace="/robot/front")
        relative = node.create_publisher("sensors/image", int)
        private = node.create_publisher("~/status", str)
        absolute = node.create_publisher("/global/health", bool)
        self.assertEqual(relative.topic, "/robot/front/sensors/image")
        self.assertEqual(private.topic, "/robot/front/camera/status")
        self.assertEqual(absolute.topic, "/global/health")

    def test_namespaced_context_nodes_and_parameters_are_isolated(self):
        context = MiddlewareContext()
        front = context.create_node("camera", namespace="/robot/front")
        rear = context.create_node("camera", namespace="/robot/rear")
        front.declare_parameter("fps", 60)
        rear.declare_parameter("fps", 30)
        self.assertEqual(front.fully_qualified_name, "/robot/front/camera")
        self.assertEqual(rear.fully_qualified_name, "/robot/rear/camera")
        self.assertIs(context.nodes.get("/robot/front/camera"), front)
        self.assertIs(context.nodes.get("/robot/rear/camera"), rear)
        self.assertEqual(front.get_parameter("fps"), 60)
        self.assertEqual(rear.get_parameter("fps"), 30)
        self.assertEqual(context.parameters.get("robot/front/camera/fps"), 60)
        self.assertEqual(context.parameters.get("robot/rear/camera/fps"), 30)
        context.shutdown()

    def test_namespaced_services_and_actions_use_resolved_names(self):
        context = MiddlewareContext()
        node = context.create_node("planner", namespace="/robot")
        service_name = node.create_service("status", int, int, lambda value: value + 1)

        def action(goal, action_context):
            yield "started"
            return goal

        action_name = node.create_action("~/maneuver", int, str, int, action)
        self.assertEqual(service_name, "/robot/status")
        self.assertEqual(action_name, "/robot/planner/maneuver")
        node.configure()
        node.activate()
        self.assertEqual(context.services.call("/robot/status", 4), 5)
        handle = context.actions.submit("/robot/planner/maneuver", 7)
        context.executor.spin_once()
        context.executor.spin_once()
        self.assertEqual(handle.result, 7)
        context.shutdown()

    def test_schema_registry_requires_explicit_version_compatibility(self):
        registry = SchemaRegistry()
        registry.register(
            "robot.motion", "1.0", int,
            fields=(), units="radians",
        )
        registry.register(
            "robot.motion", "1.1", int,
            fields=("steering", "speed"), units="radians,m/s",
            compatible_versions=("1.0",),
        )
        self.assertTrue(registry.accepts("robot.motion", "1.1", "robot.motion", "1.0"))
        self.assertFalse(registry.accepts("robot.motion", "1.0", "robot.motion", "1.1"))
        self.assertEqual(registry.validate("robot.motion", "1.0", 12), 12)
        with self.assertRaises(TypeError):
            registry.validate("robot.motion", "1.0", "12")

    def test_schema_registry_rejects_conflicting_and_invalid_contracts(self):
        registry = SchemaRegistry(max_schemas=1)
        registry.register("robot.pose", "1.0", tuple)
        with self.assertRaises(ValueError):
            registry.register("robot.pose", "1.0", list)
        with self.assertRaises(ValueError):
            registry.register("Robot.Pose", "1.0", tuple)
        with self.assertRaises(RuntimeError):
            registry.register("robot.pose", "1.1", tuple)

    def test_topic_bus_enforces_compatible_schema_versions(self):
        context = MiddlewareContext()
        context.schemas.register("robot.motion", "1.0", int)
        context.schemas.register(
            "robot.motion", "1.1", int,
            compatible_versions=("1.0",),
        )
        writer = context.create_node("writer")
        reader = context.create_node("reader")
        publisher = writer.create_publisher(
            "/motion", int, schema_name="robot.motion", schema_version="1.0"
        )
        received = []
        reader.create_subscription(
            "/motion", int, received.append,
            schema_name="robot.motion", schema_version="1.1",
        )
        writer.configure()
        reader.configure()
        writer.activate()
        reader.activate()
        publisher.publish(42)
        context.executor.spin_once()
        self.assertEqual(received, [42])
        self.assertEqual(context.bus.schema_registry, context.schemas)
        context.shutdown()

    def test_schema_required_fields_are_validated_before_publish(self):
        class Motion:
            def __init__(self, steering=None):
                if steering is not None:
                    self.steering = steering

        context = MiddlewareContext()
        context.schemas.register(
            "robot.motion_payload", "1.0", Motion, fields=("steering",)
        )
        writer = context.create_node("writer")
        publisher = writer.create_publisher(
            "/motion/payload", Motion,
            schema_name="robot.motion_payload", schema_version="1.0",
        )
        writer.configure()
        writer.activate()
        with self.assertRaisesRegex(TypeError, "missing required fields"):
            publisher.publish(Motion())
        self.assertEqual(context.bus.describe()["/motion/payload"]["queued_messages"], 0)
        context.shutdown()

    def test_topic_bus_rejects_incompatible_or_missing_schema_contracts(self):
        context = MiddlewareContext()
        context.schemas.register("robot.pose", "1.0", tuple)
        context.schemas.register("robot.pose", "2.0", tuple)
        writer = context.create_node("writer")
        writer.create_publisher(
            "/pose", tuple, schema_name="robot.pose", schema_version="2.0"
        )
        reader = context.create_node("reader")
        with self.assertRaisesRegex(ValueError, "Incompatible message schemas"):
            reader.create_subscription(
                "/pose", tuple, lambda value: None,
                schema_name="robot.pose", schema_version="1.0",
            )
        with self.assertRaisesRegex(ValueError, "Both endpoints"):
            reader.create_subscription("/pose", tuple, lambda value: None)
        context.shutdown()

    def test_invalid_schema_does_not_leave_orphan_topic_type(self):
        context = MiddlewareContext()
        context.schemas.register("robot.count", "1.0", int)
        node = context.create_node("publisher")
        with self.assertRaises(TypeError):
            node.create_publisher(
                "/invalid/schema", str,
                schema_name="robot.count", schema_version="1.0",
            )
        self.assertNotIn("/invalid/schema", context.bus.describe())
        context.shutdown()

    def test_transform_composition_and_inverse(self):
        transforms = TransformBuffer()
        root_from_base = Transform3D((1, 0, 0), (0, 0, math.sqrt(0.5), math.sqrt(0.5)))
        base_from_camera = Transform3D((1, 0, 0), (0, 0, 0, 1))
        transforms.set_transform("map", "base", 100, root_from_base.translation, root_from_base.rotation_xyzw)
        transforms.set_transform("base", "camera", 100, base_from_camera.translation, base_from_camera.rotation_xyzw)
        result = transforms.lookup("map", "camera", 100)
        self.assertAlmostEqual(result.translation[0], 1.0, places=6)
        self.assertAlmostEqual(result.translation[1], 1.0, places=6)
        reverse = transforms.lookup("camera", "map", 100)
        identity = result.compose(reverse)
        for actual, expected in zip(identity.translation, (0, 0, 0)):
            self.assertAlmostEqual(actual, expected, places=6)

    def test_transform_interpolation_and_no_extrapolation(self):
        transforms = TransformBuffer(max_interpolation_gap_ns=200)
        transforms.set_transform("map", "base", 100, (0, 0, 0))
        transforms.set_transform("map", "base", 200, (10, 0, 0))
        self.assertAlmostEqual(transforms.lookup("map", "base", 150).translation[0], 5.0)
        with self.assertRaises(LookupError):
            transforms.lookup("map", "base", 250)

    def test_latest_transform_uses_latest_common_time(self):
        transforms = TransformBuffer(max_interpolation_gap_ns=500)
        transforms.set_transform("map", "odom", 100, (0, 0, 0))
        transforms.set_transform("map", "odom", 200, (10, 0, 0))
        transforms.set_transform("odom", "base", 100, (0, 0, 0))
        transforms.set_transform("odom", "base", 150, (2, 0, 0))
        result = transforms.lookup("map", "base")
        self.assertAlmostEqual(result.translation[0], 7.0)

    def test_transform_tree_rejects_multiple_parents_and_cycles(self):
        transforms = TransformBuffer()
        transforms.set_transform("map", "base", 1)
        with self.assertRaises(ValueError):
            transforms.set_transform("odom", "base", 2)
        transforms.set_transform("base", "camera", 1)
        with self.assertRaises(ValueError):
            transforms.set_transform("camera", "map", 2)

    def test_transform_graph_bounds_frame_and_edge_cardinality(self):
        by_frames = TransformBuffer(max_frames=3, max_edges=4)
        by_frames.set_transform("map", "base", 1)
        by_frames.set_transform("base", "camera", 1)
        with self.assertRaisesRegex(RuntimeError, "frame capacity"):
            by_frames.set_transform("camera", "lens", 1)

        by_edges = TransformBuffer(max_frames=8, max_edges=1)
        by_edges.set_transform("map", "base", 1)
        with self.assertRaisesRegex(RuntimeError, "edge capacity"):
            by_edges.set_transform("map", "camera", 1)

    def test_transform_history_is_bounded_and_described(self):
        transforms = TransformBuffer(max_samples_per_edge=2)
        for stamp in (1, 2, 3):
            transforms.set_transform("map", "base", stamp, (stamp, 0, 0))
        details = transforms.describe()
        self.assertEqual(details["frames"], ("base", "map"))
        self.assertEqual(details["dynamic_edges"][0]["samples"], 2)
        self.assertEqual(transforms.clear_dynamic(), 2)

    def test_reliable_publish_backpressures_without_dropping(self):
        clock = ManualClock(10)
        bus = TopicBus(clock=clock)
        writer = Node("writer", bus)
        reader = Node("reader", bus)
        qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE)
        publisher = writer.create_publisher("/reliable/data", int, qos=qos)
        received = []
        reader.create_subscription("/reliable/data", int, received.append, qos=qos)
        writer.configure()
        reader.configure()
        writer.activate()
        reader.activate()
        publisher.publish(1)
        with self.assertRaises(BackpressureError):
            publisher.publish(2)
        self.assertEqual(Executor(bus).spin_once(), 1)
        publisher.publish(3)
        Executor(bus).spin_once()
        self.assertEqual(received, [1, 3])

    def test_subscription_deadline_miss_is_counted(self):
        clock = ManualClock(100)
        bus = TopicBus(clock=clock)
        writer = Node("writer", bus)
        reader = Node("reader", bus)
        deadline_qos = QoSProfile(deadline_ns=50)
        publisher = writer.create_publisher(
            "/deadline/data", int, qos=deadline_qos
        )
        subscription = reader.create_subscription(
            "/deadline/data", int, lambda value: None,
            qos=deadline_qos,
        )
        writer.configure()
        reader.configure()
        writer.activate()
        reader.activate()
        publisher.publish(1)
        clock.advance_ns(51)
        Executor(bus).spin_once()
        self.assertEqual(subscription.deadline_misses, 1)

    def test_context_exposes_schema_and_transform_graphs(self):
        context = MiddlewareContext()
        context.schemas.register("robot.status", "1.0", int)
        context.transforms.set_transform("map", "base", 100)
        graph = context.graph()
        schema_names = {schema["name"] for schema in graph["schemas"]}
        self.assertIn("robot.status", schema_names)
        self.assertEqual(graph["transform_frames"], ("base", "map"))
        context.shutdown()

    def test_stamped_transform_validates_contract(self):
        with self.assertRaises(ValueError):
            TransformStamped("map", "map", 1, Transform3D())


if __name__ == "__main__":
    unittest.main()
