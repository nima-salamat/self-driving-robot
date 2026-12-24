"""Tests for latest-frame backpressure and managed worker lifecycle."""
import threading
import time
import unittest

from middleware import LatestFrameMailbox, WorkerManager


class LatestFrameMailboxTests(unittest.TestCase):
    def test_put_replaces_unprocessed_item_and_take_returns_latest(self):
        mailbox = LatestFrameMailbox()
        self.assertIsNone(mailbox.put("frame-1").replaced)
        result = mailbox.put("frame-2")
        self.assertTrue(result.accepted)
        self.assertEqual(result.replaced, "frame-1")
        self.assertEqual(mailbox.take(timeout=0.01), "frame-2")
        self.assertIsNone(mailbox.take(timeout=0.01))
        self.assertEqual(
            mailbox.snapshot(),
            {
                "capacity": 1,
                "pending": 0,
                "closed": False,
                "accepted": 2,
                "replaced": 1,
                "taken": 1,
                "cleared": 0,
                "rejected_closed": 0,
            },
        )

    def test_clear_close_and_reopen_have_explicit_admission_semantics(self):
        mailbox = LatestFrameMailbox()
        mailbox.put("pending")
        self.assertEqual(mailbox.clear(), "pending")
        mailbox.put("before-close")
        self.assertEqual(mailbox.close(), "before-close")
        rejected = mailbox.put("after-close")
        self.assertFalse(rejected.accepted)
        self.assertIsNone(mailbox.take(timeout=0.01))
        mailbox.reopen()
        self.assertTrue(mailbox.put("reopened").accepted)
        self.assertEqual(mailbox.take(timeout=0.01), "reopened")
        snapshot = mailbox.snapshot()
        self.assertEqual(snapshot["cleared"], 2)
        self.assertEqual(snapshot["rejected_closed"], 1)

    def test_waiting_consumer_can_be_woken_without_a_sample(self):
        mailbox = LatestFrameMailbox()
        ready = threading.Event()
        results = []

        def consume():
            ready.set()
            results.append(mailbox.take(timeout=1.0))

        thread = threading.Thread(target=consume)
        thread.start()
        self.assertTrue(ready.wait(0.5))
        mailbox.wake()
        thread.join(0.5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results, [None])

    def test_invalid_items_and_timeouts_are_rejected(self):
        mailbox = LatestFrameMailbox()
        with self.assertRaises(ValueError):
            mailbox.put(None)
        with self.assertRaises(ValueError):
            mailbox.take(timeout=-1)


class WorkerManagerTests(unittest.TestCase):
    def test_start_is_idempotent_and_stop_wakes_and_joins_worker(self):
        mailbox = LatestFrameMailbox()
        started = threading.Event()

        def run(stop_event):
            started.set()
            mailbox.take(timeout=None)
            self.assertTrue(stop_event.is_set())

        manager = WorkerManager(
            run, name="test-managed-worker", wake=mailbox.wake,
            shutdown_timeout_s=0.5,
        )
        self.assertTrue(manager.start())
        self.assertTrue(started.wait(0.5))
        self.assertFalse(manager.start())
        self.assertEqual(manager.stop(), ())
        self.assertEqual(manager.snapshot()["state"], "stopped")
        self.assertTrue(manager.start())
        self.assertEqual(manager.stop(), ())
        self.assertEqual(manager.snapshot()["starts"], 2)

    def test_timeout_prevents_parallel_restart_until_old_worker_exits(self):
        entered = threading.Event()
        release = threading.Event()

        def run(stop_event):
            entered.set()
            release.wait(1.0)

        manager = WorkerManager(run, name="blocked-worker", shutdown_timeout_s=0.5)
        manager.start()
        self.assertTrue(entered.wait(0.5))
        errors = manager.stop(timeout_s=0.01)
        self.assertTrue(any("timed out" in error for error in errors))
        with self.assertRaisesRegex(RuntimeError, "still stopping"):
            manager.start()
        release.set()
        deadline = time.monotonic() + 0.5
        while manager.snapshot()["thread_alive"] and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertFalse(manager.snapshot()["thread_alive"])
        self.assertTrue(manager.start())
        self.assertEqual(manager.stop(), ())
        self.assertEqual(manager.snapshot()["starts"], 2)

    def test_unhandled_worker_error_is_recorded(self):
        manager = WorkerManager(
            lambda _stop: (_ for _ in ()).throw(RuntimeError("synthetic worker fault")),
            name="failing-worker",
        )
        manager.start()
        deadline = time.monotonic() + 0.5
        while manager.snapshot()["thread_alive"] and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertIn("synthetic worker fault", manager.snapshot()["last_error"])


if __name__ == "__main__":
    unittest.main()
