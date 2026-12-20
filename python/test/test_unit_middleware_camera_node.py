"""Hardware-free tests for the lifecycle-managed camera middleware adapter."""
import threading
import unittest

import numpy as np

from middleware import LifecycleState, MiddlewareContext, SENSOR_LATEST
from middleware.adapters import CameraNode
from middleware.messages import ImageFrame
from middleware.messages.schemas import create_schema_subscription


class FakeCamera:
    def __init__(self):
        self.camera_initialized = True
        self.frame = np.full((8, 10, 3), 17, dtype=np.uint8)
        self.resized = np.full((4, 5, 3), 29, dtype=np.uint8)
        self.captured = threading.Event()
        self.released = False
        self.calls = 0

    def capture_frame(self, with_resize=True):
        self.calls += 1
        if self.calls == 1:
            self.captured.set()
            return self.frame, self.resized if with_resize else None
        return None, None

    def release(self):
        self.released = True
        self.camera_initialized = False


class InvalidFrameCamera(FakeCamera):
    def capture_frame(self, with_resize=True):
        self.calls += 1
        self.captured.set()
        self.last_capture_valid = False
        # The legacy Camera can return an intermediate array after a failed
        # undistortion/capture path; it must not be published as a fresh frame.
        return self.frame, self.resized if with_resize else None


class CameraNodeTests(unittest.TestCase):
    def test_context_camera_node_publishes_copied_raw_and_resized_frames(self):
        runtime = MiddlewareContext()
        raw_frames = []
        resized_frames = []
        consumer = runtime.create_node("camera_consumer")
        create_schema_subscription(consumer,
            "/robot/camera/image_raw", ImageFrame, raw_frames.append,
            qos=SENSOR_LATEST,
        )
        create_schema_subscription(consumer,
            "/robot/camera/image_resized", ImageFrame, resized_frames.append,
            qos=SENSOR_LATEST,
        )
        consumer.configure()
        consumer.activate()

        cameras = []

        def camera_factory():
            camera = FakeCamera()
            cameras.append(camera)
            return camera

        camera_node = runtime.create_node(
            "camera",
            namespace="/robot",
            node_class=CameraNode,
            node_options={
                "camera_factory": camera_factory,
                "raw_topic": "~/image_raw",
                "resized_topic": "~/image_resized",
                "join_timeout_s": 1.0,
            },
        )
        self.assertIsInstance(camera_node, CameraNode)
        camera_node.configure()
        camera_node.activate()
        self.assertTrue(cameras[0].captured.wait(1.0))
        camera_node.deactivate()

        # The capture thread has stopped; executor callbacks consume the
        # immutable, owned copies published by CameraFramePublisher.
        runtime.executor.spin_once(max_callbacks=8)
        self.assertEqual(camera_node.state, LifecycleState.INACTIVE)
        self.assertEqual(camera_node.frames_published, 1)
        self.assertEqual(camera_node.capture_errors, 0)
        self.assertEqual(len(raw_frames), 1)
        self.assertEqual(len(resized_frames), 1)
        self.assertEqual((raw_frames[0].width, raw_frames[0].height), (10, 8))
        self.assertEqual((resized_frames[0].width, resized_frames[0].height), (5, 4))
        self.assertEqual(raw_frames[0].header.source_node, "/robot/camera")
        self.assertEqual(raw_frames[0].header.sequence, resized_frames[0].header.sequence)
        self.assertFalse(raw_frames[0].data.flags.writeable)
        self.assertFalse(np.shares_memory(raw_frames[0].data, cameras[0].frame))

        cameras[0].frame[:] = 255
        self.assertTrue(np.all(raw_frames[0].data == 17))

        camera_node.cleanup()
        self.assertTrue(cameras[0].released)
        self.assertIsNone(camera_node.camera)
        self.assertIsNone(camera_node.frame_publisher)

        # Cleanup is a real lifecycle boundary: configure creates a fresh
        # camera instance and re-registers the node's endpoints.
        camera_node.configure()
        self.assertEqual(len(cameras), 2)
        camera_node.activate()
        self.assertTrue(cameras[1].captured.wait(1.0))
        camera_node.deactivate()
        runtime.shutdown()

    def test_invalid_non_none_camera_frame_is_never_published(self):
        runtime = MiddlewareContext()
        received = []
        consumer = runtime.create_node("consumer")
        create_schema_subscription(consumer,
            "/camera/image_raw", ImageFrame, received.append, qos=SENSOR_LATEST
        )
        consumer.configure()
        consumer.activate()

        camera = InvalidFrameCamera()
        node = runtime.create_node(
            "camera",
            node_class=CameraNode,
            node_options={"camera": camera, "owns_camera": False},
        )
        node.configure()
        node.activate()
        self.assertTrue(camera.captured.wait(1.0))
        node.deactivate()
        runtime.executor.spin_once(max_callbacks=8)

        self.assertEqual(node.frames_published, 0)
        self.assertGreaterEqual(node.frames_skipped, 1)
        self.assertEqual(received, [])
        node.cleanup()
        runtime.shutdown()


    def test_repeated_shared_memory_sequence_is_not_republished_as_fresh(self):
        runtime = MiddlewareContext()
        received = []
        consumer = runtime.create_node("consumer")
        create_schema_subscription(consumer,
            "/camera/image_raw", ImageFrame, received.append, qos=SENSOR_LATEST
        )
        consumer.configure()
        consumer.activate()

        class RepeatedFrameCamera:
            camera_initialized = True
            last_capture_valid = True
            frame_sequence = 42

            def __init__(self):
                self.frame = np.full((3, 4, 3), 9, dtype=np.uint8)

            def capture_frame(self, with_resize=True):
                return self.frame, self.frame

        camera = RepeatedFrameCamera()
        node = runtime.create_node(
            "camera",
            node_class=CameraNode,
            node_options={"camera": camera, "owns_camera": False},
        )
        node.configure()
        # Keep this test deterministic; capture_once is invoked explicitly.
        node._capture_loop = lambda: None
        node.activate()

        first = node.capture_once()
        second = node.capture_once()
        self.assertIsNotNone(first)
        self.assertIsNone(second)
        self.assertEqual(node.frames_published, 1)
        self.assertEqual(node.frames_skipped, 1)
        runtime.executor.spin_once(max_callbacks=8)
        self.assertEqual(len(received), 1)

        node.deactivate()
        node.cleanup()
        runtime.shutdown()

    def test_camera_node_rejects_non_finite_join_timeout(self):
        runtime = MiddlewareContext()
        camera = FakeCamera()
        with self.assertRaises(ValueError):
            runtime.create_node(
                "camera",
                node_class=CameraNode,
                node_options={"camera": camera, "owns_camera": False, "join_timeout_s": float("inf")},
            )
        runtime.shutdown()

    def test_external_camera_is_not_released_without_ownership(self):
        runtime = MiddlewareContext()
        camera = FakeCamera()
        node = runtime.create_node(
            "camera",
            node_class=CameraNode,
            node_options={"camera": camera, "owns_camera": False},
        )
        node.configure()
        node.activate()
        self.assertTrue(camera.captured.wait(1.0))
        node.deactivate()
        node.cleanup()
        self.assertFalse(camera.released)
        runtime.shutdown()


if __name__ == "__main__":
    unittest.main()
