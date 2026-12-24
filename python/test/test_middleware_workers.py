"""Tests for latest-frame backpressure and managed worker lifecycle."""
from collections.abc import Mapping
import threading
import time
import unittest

from middleware import LatestFrameMailbox, WorkerManager, WorkerRegistry


class WorkerRegistryTests(unittest.TestCase):
    def test_snapshot_normalizes_worker_state_and_preserves_metadata(self):
        registry = WorkerRegistry()
        registry.register(
            "lane",
            lambda: {"thread_alive": True, "queue_depth": 1},
            component="Lane perception",
            backend="thread",
            owner="LanePerceptionNode",
            queue_policy="latest-only",
            critical=True,
        )

        snapshot = registry.snapshot()

        self.assertEqual(snapshot["schema_version"], 1)
        self.assertEqual(snapshot["worker_count"], 1)
        worker = snapshot["workers"][0]
        self.assertEqual(worker["name"], "lane")
        self.assertEqual(worker["state"], "running")
        self.assertTrue(worker["available"])
        self.assertEqual(worker["queue_policy"], "latest-only")
        self.assertTrue(worker["critical"])
        self.assertEqual(worker["details"]["queue_depth"], 1)

    def test_provider_failure_is_isolated_from_other_workers(self):
        registry = WorkerRegistry()

        def broken():
            raise RuntimeError("synthetic diagnostics failure")

        registry.register("broken", broken)
        registry.register("healthy", lambda: {"worker_alive": True})

        snapshot = registry.snapshot()
        by_name = {item["name"]: item for item in snapshot["workers"]}

        self.assertEqual(by_name["broken"]["state"], "unknown")
        self.assertFalse(by_name["broken"]["available"])
        self.assertIn(
            "synthetic diagnostics failure",
            by_name["broken"]["details"]["snapshot_error"],
        )
        self.assertEqual(by_name["healthy"]["state"], "running")
        self.assertTrue(by_name["healthy"]["available"])

    def test_snapshot_bounds_strings_and_mapping_iteration(self):
        class CountingMapping(Mapping):
            def __init__(self):
                self.iterated = 0

            def __iter__(self):
                for index in range(400):
                    self.iterated += 1
                    yield f"field_{index}"

            def __len__(self):
                return 400

            def __getitem__(self, key):
                if key.startswith("field_"):
                    return key
                if key == "worker_alive":
                    return True
                raise KeyError(key)

        registry = WorkerRegistry()
        mapping = CountingMapping()
        registry.register("large", lambda: mapping)
        registry.register("long_text", lambda: {
            "state": "running",
            "last_error": "x" * 10_000,
        })

        snapshot = registry.snapshot()
        by_name = {item["name"]: item for item in snapshot["workers"]}

        self.assertEqual(mapping.iterated, 256)
        self.assertEqual(len(by_name["large"]["details"]), 256)
        self.assertEqual(by_name["large"]["state"], "running")
        self.assertEqual(len(by_name["long_text"]["details"]["last_error"]), 512)

    def test_registration_is_idempotent_but_conflicts_are_rejected(self):
        registry = WorkerRegistry()

        def provider():
            return {"state": "running"}

        self.assertTrue(registry.register("camera", provider, backend="thread"))
        self.assertFalse(registry.register("camera", provider, backend="thread"))
        with self.assertRaisesRegex(ValueError, "already registered"):
            registry.register("camera", lambda: {"state": "stopped"}, backend="thread")
        self.assertEqual(registry.names(), ("camera",))
        self.assertFalse(registry.unregister("camera", lambda: {}))
        self.assertTrue(registry.unregister("camera", provider))
        self.assertEqual(registry.names(), ())

    def test_invalid_registration_contract_is_rejected(self):
        registry = WorkerRegistry()
        with self.assertRaises(ValueError):
            registry.register("", lambda: {})
        with self.assertRaises(TypeError):
            registry.register("worker", None)
        with self.assertRaises(ValueError):
            registry.register("worker", lambda: {}, queue_policy=" ")
        with self.assertRaises(TypeError):
            registry.register("worker", lambda: {}, critical=1)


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
