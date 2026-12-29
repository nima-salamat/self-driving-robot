"""Reference-counted frame ownership tests."""
import unittest

from middleware import FrameLease


class FrameLeaseTests(unittest.TestCase):
    def test_pool_callback_waits_for_producer_and_every_consumer_reference(self):
        data = bytearray(b"pixels")
        released = []
        lease = FrameLease(data, released.append)
        first = lease.acquire()
        second = lease.acquire()

        self.assertEqual(lease.reference_count, 3)
        self.assertTrue(lease.release_owner())
        self.assertEqual(released, [])
        self.assertEqual(first.data, data)
        self.assertTrue(first.release())
        self.assertFalse(first.release())
        self.assertEqual(released, [])

        with second as retained:
            self.assertEqual(retained.data, data)
        self.assertEqual(released, [data])
        self.assertTrue(lease.released)
        with self.assertRaisesRegex(RuntimeError, "released"):
            lease.acquire()
        with self.assertRaisesRegex(RuntimeError, "released"):
            _ = second.data

    def test_release_callback_errors_do_not_escape_cleanup(self):
        def fail(_data):
            raise RuntimeError("pool callback")

        lease = FrameLease(object(), fail)
        handle = lease.acquire()
        self.assertTrue(lease.release_owner())
        self.assertTrue(handle.release())
        self.assertIn("pool callback", lease.callback_error)

    def test_producer_owner_release_is_idempotent(self):
        lease = FrameLease(object())
        self.assertTrue(lease.release_owner())
        self.assertFalse(lease.release_owner())


if __name__ == "__main__":
    unittest.main()
