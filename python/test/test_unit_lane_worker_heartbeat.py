import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from middleware.adapters.perception import LanePerceptionNode


class LaneWorkerHeartbeatTests(unittest.TestCase):
    @staticmethod
    def make_node(*, worker_alive=True, interval_s=0.01, timeout_ns=500_000_000):
        node = LanePerceptionNode.__new__(LanePerceptionNode)
        node.name = "test_lane_detector"
        node.config = SimpleNamespace(
            MIDDLEWARE_LANE_HEARTBEAT_INTERVAL_S=interval_s,
            MIDDLEWARE_LANE_HEARTBEAT_TIMEOUT_NS=timeout_ns,
        )
        node._worker_condition = threading.Condition()
        node.state = SimpleNamespace(value="active")
        node._worker_active = True
        node._stopping = False
        node._heartbeat_stop_event = threading.Event()
        node._heartbeat_thread = None
        node._worker_manager = SimpleNamespace(
            thread=SimpleNamespace(is_alive=lambda: worker_alive)
        )
        node.heartbeat = Mock()
        node._worker_shutdown_timeout_s = lambda: 0.5
        return node

    def test_heartbeat_is_renewed_while_worker_is_busy(self):
        # The inference worker is alive but doing work; heartbeat renewal must
        # not depend on the inference function returning first.
        inference_started = threading.Event()
        release_inference = threading.Event()

        def blocked_inference():
            inference_started.set()
            release_inference.wait(1.0)

        node = self.make_node(interval_s=0.01, timeout_ns=100_000_000)
        inference_thread = threading.Thread(target=blocked_inference, daemon=True)
        inference_thread.start()
        self.assertTrue(inference_started.wait(0.5))

        node._start_heartbeat()
        try:
            time.sleep(0.12)
            self.assertGreaterEqual(node.heartbeat.call_count, 3)
        finally:
            node._stop_heartbeat()
            release_inference.set()
            inference_thread.join(timeout=0.5)

    def test_activation_window_does_not_count_as_heartbeat_failure(self):
        node = self.make_node(interval_s=0.01, timeout_ns=100_000_000)
        node.state = SimpleNamespace(value="inactive")
        node._start_heartbeat()
        try:
            time.sleep(0.04)
            node.heartbeat.assert_not_called()
            node.state.value = "active"
            time.sleep(0.05)
            self.assertGreaterEqual(node.heartbeat.call_count, 2)
        finally:
            node._stop_heartbeat()

    def test_heartbeat_stops_when_the_managed_worker_exits(self):
        node = self.make_node(worker_alive=False, interval_s=0.01)
        node._start_heartbeat()
        thread = node._heartbeat_thread
        self.assertIsNotNone(thread)
        thread.join(timeout=0.5)
        self.assertFalse(thread.is_alive())
        node._stop_heartbeat()
        node.heartbeat.assert_not_called()

    def test_heartbeat_interval_stays_inside_supervisor_lease(self):
        node = self.make_node(interval_s=1.0, timeout_ns=90_000_000)
        self.assertAlmostEqual(node._heartbeat_interval_s(), 0.03)


if __name__ == "__main__":
    unittest.main()
