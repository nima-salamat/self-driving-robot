"""Tests for the ownership-safe camera-to-middleware adapter."""
import unittest

import numpy as np

from middleware import (
    BackpressureError, DurabilityPolicy, ImageFrame, ManualClock, MessageHeader,
    MiddlewareContext, QoSProfile, ReliabilityPolicy, SENSOR_LATEST,
)
from middleware.adapters import CameraFramePublisher
from middleware.messages.schemas import create_schema_subscription


class CameraFramePublisherTests(unittest.TestCase):
    def test_publishes_immutable_owned_raw_and_resized_frames(self):
        clock = ManualClock(500)
        context = MiddlewareContext(clock=clock)
        camera = context.create_node("camera", namespace="/sensors")
        consumer = context.create_node("vision", namespace="/perception")
        adapter = CameraFramePublisher(camera)

        received_raw = []
        received_resized = []
        create_schema_subscription(consumer,
            "/sensors/camera/image_raw",
            ImageFrame,
            received_raw.append,
            qos=SENSOR_LATEST,
        )
        create_schema_subscription(consumer,
            "/sensors/camera/image_resized",
            ImageFrame,
            received_resized.append,
            qos=SENSOR_LATEST,
        )
        camera.configure()
        consumer.configure()
        camera.activate()
        consumer.activate()

        raw = np.full((8, 10, 3), 255, dtype=np.uint8)
        resized = np.full((4, 5, 3), 127, dtype=np.uint8)
        receipt = adapter.publish_capture(raw, resized)
        raw.fill(0)
        resized.fill(0)

        self.assertEqual(receipt.sequence, 1)
        self.assertEqual(receipt.timestamp_ns, 500)
        self.assertEqual(receipt.source_epoch, adapter.source_epoch)
        self.assertEqual((receipt.raw_subscribers, receipt.resized_subscribers), (1, 1))
        self.assertEqual(context.executor.spin_once(max_callbacks=8), 2)

        self.assertEqual(received_raw[0].header.source_node, "/sensors/camera")
        self.assertEqual(received_raw[0].header.source_epoch, adapter.source_epoch)
        self.assertEqual(received_raw[0].header.sequence, 1)
        self.assertEqual(received_raw[0].encoding, "bgr8")
        self.assertTrue(np.all(received_raw[0].data == 255))
        self.assertTrue(np.all(received_resized[0].data == 127))
        self.assertFalse(received_raw[0].data.flags.writeable)
        self.assertFalse(received_resized[0].data.flags.writeable)
        context.shutdown()

    def test_reuses_one_payload_when_raw_and_resized_are_same_frame(self):
        context = MiddlewareContext(clock=ManualClock(10))
        camera = context.create_node("camera")
        consumer = context.create_node("consumer")
        adapter = CameraFramePublisher(camera)
        received_raw = []
        received_resized = []
        create_schema_subscription(consumer,"/camera/image_raw", ImageFrame, received_raw.append, qos=SENSOR_LATEST)
        create_schema_subscription(consumer,"/camera/image_resized", ImageFrame, received_resized.append, qos=SENSOR_LATEST)
        camera.configure()
        consumer.configure()
        camera.activate()
        consumer.activate()
        frame = np.zeros((3, 4, 3), dtype=np.uint8)
        adapter.publish_capture(frame, frame)
        context.executor.spin_once(max_callbacks=8)
        self.assertIs(received_raw[0].data, received_resized[0].data)
        context.shutdown()

    def test_rebind_recreates_publishers_after_node_cleanup(self):
        context = MiddlewareContext(clock=ManualClock(10))
        camera = context.create_node("camera")
        consumer = context.create_node("consumer")
        adapter = CameraFramePublisher(camera)
        received = []
        create_schema_subscription(consumer,
            "/camera/image_raw", ImageFrame, received.append, qos=SENSOR_LATEST
        )
        camera.configure()
        consumer.configure()
        camera.activate()
        consumer.activate()
        frame = np.ones((2, 2, 3), dtype=np.uint8)
        adapter.publish_capture(frame)
        context.executor.spin_once()
        old_publisher = adapter.raw_publisher

        camera.deactivate()
        camera.cleanup()
        self.assertTrue(old_publisher.closed)
        self.assertTrue(adapter.rebind())
        camera.configure()
        camera.activate()
        adapter.publish_capture(frame)
        context.executor.spin_once()

        self.assertEqual([item.header.sequence for item in received], [1, 2])
        self.assertIsNot(adapter.raw_publisher, old_publisher)
        context.shutdown()

    def test_raw_and_resized_pair_is_rejected_atomically_on_backpressure(self):
        qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE)
        context = MiddlewareContext(clock=ManualClock(100))
        camera = context.create_node("camera")
        consumer = context.create_node("consumer")
        adapter = CameraFramePublisher(camera, qos=qos)
        raw_subscription = create_schema_subscription(consumer,
            "/camera/image_raw", ImageFrame, lambda _: None, qos=qos
        )
        resized_subscription = create_schema_subscription(consumer,
            "/camera/image_resized", ImageFrame, lambda _: None, qos=qos
        )
        camera.configure()
        consumer.configure()
        camera.activate()
        consumer.activate()

        frame = np.zeros((2, 2, 3), dtype=np.uint8)
        adapter.publish_capture(frame, frame)
        self.assertIsNotNone(raw_subscription.take())
        # Leave the resized queue full. A second pair must not enqueue raw only.
        with self.assertRaises(BackpressureError):
            adapter.publish_capture(frame, frame)
        self.assertIsNone(raw_subscription.take())
        self.assertEqual(adapter._sequence, 1)
        self.assertEqual(resized_subscription.delivered, 0)
        context.shutdown()

    def test_image_frame_validates_array_shape_encoding_and_byte_length(self):
        header = MessageHeader(timestamp_ns=1, sequence=0)
        with self.assertRaisesRegex(ValueError, "data shape"):
            ImageFrame(
                header, 4, 3, 3, "bgr8",
                np.zeros((3, 5, 3), dtype=np.uint8),
            )
        with self.assertRaisesRegex(TypeError, "uint8"):
            ImageFrame(
                header, 4, 3, 3, "bgr8",
                np.zeros((3, 4, 3), dtype=np.float32),
            )
        with self.assertRaisesRegex(ValueError, "requires 3 channel"):
            ImageFrame(
                header, 4, 3, 1, "bgr8",
                np.zeros((3, 4), dtype=np.uint8),
            )
        with self.assertRaisesRegex(ValueError, "must contain"):
            ImageFrame(header, 4, 3, 3, "bgr8", bytes(5))

    def test_rejects_invalid_frames_and_non_monotonic_timestamps(self):
        context = MiddlewareContext(clock=ManualClock(100))
        camera = context.create_node("camera")
        adapter = CameraFramePublisher(camera)
        with self.assertRaises(ValueError):
            adapter.publish_capture(None)
        with self.assertRaises(TypeError):
            adapter._prepare_payload(np.zeros((2, 2, 3), dtype=np.float32))
        with self.assertRaises(ValueError):
            adapter._prepare_payload(np.zeros((2, 2, 2), dtype=np.uint8))
        with self.assertRaises(ValueError):
            adapter.publish_capture(np.zeros((2, 2, 3), dtype=np.uint8), timestamp_ns=101)
        small = CameraFramePublisher(
            camera, raw_topic="~/small_raw", resized_topic="~/small_resized",
            max_frame_bytes=10,
        )
        with self.assertRaisesRegex(ValueError, "max_frame_bytes"):
            small._prepare_payload(np.zeros((2, 2, 3), dtype=np.uint8))
        camera.configure()
        camera.activate()
        frame = np.zeros((2, 2, 3), dtype=np.uint8)
        adapter.publish_capture(frame, timestamp_ns=100)
        with self.assertRaises(ValueError):
            adapter.publish_capture(frame, timestamp_ns=99)
        context.shutdown()

    def test_failed_camera_endpoint_pair_creation_rolls_back_first_publisher(self):
        context = MiddlewareContext()
        camera = context.create_node("camera")
        camera.create_publisher("~/image_resized", str)
        with self.assertRaises(TypeError):
            CameraFramePublisher(camera)
        self.assertNotIn("/camera/image_raw", context.bus.describe())
        self.assertEqual(len(camera.publishers), 1)
        context.shutdown()

    def test_no_copy_requires_a_release_callback(self):
        context = MiddlewareContext(clock=ManualClock(10))
        camera = context.create_node("camera")
        with self.assertRaisesRegex(ValueError, "requires on_buffer_released"):
            CameraFramePublisher(camera, copy_payload=False)
        context.shutdown()

    def test_zero_copy_buffer_is_released_only_after_every_consumer_finishes(self):
        context = MiddlewareContext(clock=ManualClock(100))
        camera = context.create_node("camera")
        consumer = context.create_node("consumer")
        released = []
        retained = []
        received_resized = []

        adapter = CameraFramePublisher(
            camera, copy_payload=False, on_buffer_released=released.append
        )

        def hold_raw(frame):
            retained.append(frame.retain())
            self.assertFalse(frame.data.flags.writeable)

        create_schema_subscription(consumer,
            "/camera/image_raw", ImageFrame, hold_raw, qos=SENSOR_LATEST
        )
        create_schema_subscription(consumer,
            "/camera/image_resized", ImageFrame, received_resized.append,
            qos=SENSOR_LATEST,
        )
        camera.configure()
        consumer.configure()
        camera.activate()
        consumer.activate()

        raw = np.full((8, 10, 3), 255, dtype=np.uint8)
        resized = np.full((4, 5, 3), 127, dtype=np.uint8)
        adapter.publish_capture(raw, resized)
        self.assertEqual(released, [])
        self.assertEqual(context.executor.spin_once(max_callbacks=8), 2)
        self.assertEqual(len(received_resized), 1)
        self.assertEqual(len(released), 1)
        self.assertTrue(np.all(retained[0].data == 255))

        retained[0].release()
        self.assertEqual(len(released), 2)
        self.assertTrue(any(item is raw for item in released))
        self.assertTrue(any(item is resized for item in released))
        self.assertIsNone(received_resized[0].data)
        context.shutdown()

    def test_zero_copy_overflow_returns_replaced_buffer_to_producer(self):
        context = MiddlewareContext(clock=ManualClock(100))
        camera = context.create_node("camera")
        consumer = context.create_node("consumer")
        released = []
        adapter = CameraFramePublisher(
            camera, copy_payload=False, on_buffer_released=released.append
        )
        received = []
        create_schema_subscription(consumer,
            "/camera/image_raw", ImageFrame, received.append, qos=SENSOR_LATEST
        )
        camera.configure()
        consumer.configure()
        camera.activate()
        consumer.activate()

        first = np.zeros((2, 2, 3), dtype=np.uint8)
        second = np.ones((2, 2, 3), dtype=np.uint8)
        adapter.publish_capture(first)
        self.assertEqual(released, [])
        adapter.publish_capture(second)
        self.assertTrue(any(item is first for item in released))
        self.assertFalse(any(item is second for item in released))
        context.executor.spin_once()
        self.assertTrue(any(item is second for item in released))
        self.assertEqual(len(received), 1)
        self.assertIsNone(received[0].data)
        context.shutdown()

    def test_zero_copy_buffer_is_held_by_transient_local_history_until_close(self):
        context = MiddlewareContext(clock=ManualClock(100))
        camera = context.create_node("camera")
        consumer = context.create_node("late_consumer")
        released = []
        qos = QoSProfile(
            depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL
        )
        adapter = CameraFramePublisher(
            camera, qos=qos, copy_payload=False,
            on_buffer_released=released.append,
        )
        camera.configure()
        camera.activate()
        raw = np.full((2, 2, 3), 9, dtype=np.uint8)
        adapter.publish_capture(raw)
        self.assertEqual(released, [])

        received = []
        create_schema_subscription(consumer,
            "/camera/image_raw", ImageFrame, received.append, qos=qos
        )
        consumer.configure()
        consumer.activate()
        context.executor.spin_once()
        self.assertEqual(len(received), 1)
        self.assertEqual(released, [])
        camera.shutdown()
        self.assertTrue(any(item is raw for item in released))
        context.shutdown()

    def test_zero_copy_expired_queue_entry_returns_buffer_to_producer(self):
        context = MiddlewareContext(clock=ManualClock(100))
        camera = context.create_node("camera")
        consumer = context.create_node("consumer")
        released = []
        qos = QoSProfile(lifespan_ns=5)
        adapter = CameraFramePublisher(
            camera, qos=qos, copy_payload=False,
            on_buffer_released=released.append,
        )
        create_schema_subscription(consumer,
            "/camera/image_raw", ImageFrame, lambda _frame: None, qos=qos
        )
        camera.configure()
        consumer.configure()
        camera.activate()
        consumer.activate()

        frame = np.ones((2, 2, 3), dtype=np.uint8)
        adapter.publish_capture(frame)
        self.assertEqual(released, [])
        context.clock.advance_ns(5)
        context.executor.spin_once()
        self.assertTrue(any(item is frame for item in released))
        context.shutdown()

    def test_copy_owned_image_does_not_require_manual_retain_or_release(self):
        context = MiddlewareContext(clock=ManualClock(10))
        camera = context.create_node("camera")
        consumer = context.create_node("consumer")
        received = []
        adapter = CameraFramePublisher(camera)
        create_schema_subscription(consumer,
            "/camera/image_raw", ImageFrame, received.append, qos=SENSOR_LATEST
        )
        camera.configure()
        consumer.configure()
        camera.activate()
        consumer.activate()
        adapter.publish_capture(np.zeros((2, 2, 3), dtype=np.uint8))
        context.executor.spin_once()
        with self.assertRaisesRegex(RuntimeError, "copy-owned"):
            received[0].retain()
        context.shutdown()

    def test_publisher_obeys_node_lifecycle(self):
        context = MiddlewareContext(clock=ManualClock(1))
        camera = context.create_node("camera")
        adapter = CameraFramePublisher(camera)
        with self.assertRaises(RuntimeError):
            adapter.publish_capture(np.zeros((2, 2, 3), dtype=np.uint8))
        camera.configure()
        camera.activate()
        camera.deactivate()
        with self.assertRaises(RuntimeError):
            adapter.publish_capture(np.zeros((2, 2, 3), dtype=np.uint8))
        context.shutdown()


if __name__ == "__main__":
    unittest.main()
