"""Regression tests for shutdown races in the process sign detector."""
import queue
import sys
import threading
import unittest
from types import SimpleNamespace
from pathlib import Path

PYTHON_ROOT = Path(__file__).resolve().parents[1]
if str(PYTHON_ROOT) not in sys.path:
    sys.path.insert(0, str(PYTHON_ROOT))

from traffic_sign_detector.process_detector import ProcessSignDetector


class _CloseDuringReadQueue:
    def __init__(self, detector):
        self.detector = detector

    def get_nowait(self):
        # Mimic close() being called after _collect_results checked _closed
        # but before multiprocessing.Queue.get_nowait() reads the queue.
        self.detector._closed = True
        raise ValueError("Queue is closed")


class _EmptyQueue:
    def get_nowait(self):
        raise queue.Empty


class _CloseDuringQsizeQueue:
    def __init__(self, detector):
        self.detector = detector

    def qsize(self):
        # Mimic Queue.close() racing with status() after its first closed check.
        self.detector._closed = True
        raise ValueError("Queue is closed")


class _Worker:
    def is_alive(self):
        return False


class _ObservedLock:
    def __init__(self):
        self._lock = threading.Lock()
        self.acquire_attempted = threading.Event()

    def acquire(self):
        self.acquire_attempted.set()
        return self._lock.acquire()

    def release(self):
        return self._lock.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.release()
        return False


class _StubbornWorker:
    def __init__(self):
        self.alive = True
        self.terminate_calls = 0
        self.kill_calls = 0
        self.join_calls = []

    def is_alive(self):
        return self.alive

    def join(self, timeout=None):
        self.join_calls.append(timeout)

    def terminate(self):
        self.terminate_calls += 1

    def kill(self):
        self.kill_calls += 1


class _ClosableQueue:
    def __init__(self):
        self.closed = False
        self.cancelled = False

    def cancel_join_thread(self):
        self.cancelled = True

    def close(self):
        self.closed = True


class _SharedMemory:
    def __init__(self):
        self.closed = False
        self.unlinked = False

    def close(self):
        self.closed = True

    def unlink(self):
        self.unlinked = True


class _ClosedQueue:
    def get_nowait(self):
        raise ValueError("Queue is closed")


class ProcessSignDetectorShutdownTests(unittest.TestCase):
    def test_collect_results_tolerates_queue_closed_during_health_poll(self):
        detector = ProcessSignDetector.__new__(ProcessSignDetector)
        detector._closed = False
        detector._results = _CloseDuringReadQueue(detector)

        # Must treat this as normal shutdown, not leak ValueError into /api/health.
        detector._collect_results()

    def test_status_tolerates_request_queue_closed_during_qsize(self):
        detector = ProcessSignDetector.__new__(ProcessSignDetector)
        detector._closed = False
        detector._results = _EmptyQueue()
        detector._requests = _CloseDuringQsizeQueue(detector)
        detector._lock = threading.Lock()
        detector._worker = _Worker()
        detector._max_frame_bytes = 1024
        detector.intra_op_num_threads = 1
        detector._paused = threading.Event()
        detector._requests_enabled = threading.Event()
        detector._idle = threading.Event()
        detector._idle.set()
        detector._active = threading.Event()
        detector._latest = None
        detector._last_result_at = None
        detector._last_submit_at = None
        detector._submitted = 0
        detector._completed = 0
        detector._failures = 0
        detector._replaced = 0
        detector._dropped = 0
        detector._last_latency_ms = None
        detector._last_error = None

        status = detector.status()

        self.assertFalse(status["worker_alive"])
        self.assertEqual(status["queue_depth"], 0)
        self.assertFalse(status["inference_in_flight"])

    def test_close_waits_for_an_in_flight_submit_before_closing_shared_memory(self):
        detector = ProcessSignDetector.__new__(ProcessSignDetector)
        detector._closed = False
        detector._resources_closed = False
        detector._submit_lock = _ObservedLock()
        detector._stop = threading.Event()
        detector._request_event = threading.Event()
        detector._paused = threading.Event()
        detector._requests_enabled = threading.Event()
        detector._idle = threading.Event()
        detector._worker = _StubbornWorker()
        detector._requests = _ClosableQueue()
        detector._results = _ClosableQueue()
        detector._ready_payload = _ClosableQueue()
        detector._shared_frame = _SharedMemory()

        detector._submit_lock._lock.acquire()
        results = []
        closer = threading.Thread(target=lambda: results.append(detector.close()))
        closer.start()
        self.assertTrue(detector._submit_lock.acquire_attempted.wait(1.0))

        # The close call has reached the producer lock but must not mark the
        # detector closed or release its frame slot while submit still owns it.
        self.assertFalse(detector._closed)
        self.assertFalse(detector._shared_frame.closed)
        self.assertFalse(detector._shared_frame.unlinked)

        detector._submit_lock._lock.release()
        closer.join(1.0)

        self.assertFalse(closer.is_alive())
        self.assertEqual(results, [False])
        self.assertTrue(detector._closed)
        self.assertFalse(detector._shared_frame.closed)
        self.assertFalse(detector._shared_frame.unlinked)

        detector._worker.alive = False
        self.assertTrue(detector.close())
        self.assertTrue(detector._shared_frame.closed)
        self.assertTrue(detector._shared_frame.unlinked)

    def test_process_still_alive_after_kill_keeps_shared_resources_for_retry(self):
        detector = ProcessSignDetector.__new__(ProcessSignDetector)
        detector._closed = False
        detector._resources_closed = False
        detector._stop = threading.Event()
        detector._request_event = threading.Event()
        detector._paused = threading.Event()
        detector._requests_enabled = threading.Event()
        detector._idle = threading.Event()
        detector._worker = _StubbornWorker()
        detector._submit_lock = threading.Lock()
        detector._requests = _ClosableQueue()
        detector._results = _ClosableQueue()
        detector._ready_payload = _ClosableQueue()
        detector._shared_frame = _SharedMemory()

        self.assertFalse(detector.close())
        self.assertTrue(detector._closed)
        self.assertEqual(detector._worker.terminate_calls, 1)
        self.assertEqual(detector._worker.kill_calls, 1)
        self.assertFalse(detector._requests.closed)
        self.assertFalse(detector._results.closed)
        self.assertFalse(detector._shared_frame.closed)
        self.assertFalse(detector._shared_frame.unlinked)

        detector._worker.alive = False
        self.assertTrue(detector.close())
        self.assertTrue(detector._resources_closed)
        self.assertTrue(detector._requests.closed)
        self.assertTrue(detector._results.closed)
        self.assertTrue(detector._ready_payload.closed)
        self.assertTrue(detector._shared_frame.closed)
        self.assertTrue(detector._shared_frame.unlinked)
        self.assertTrue(detector.close())


    def test_control_operations_after_close_do_not_touch_closed_queues(self):
        detector = ProcessSignDetector.__new__(ProcessSignDetector)
        detector._closed = True
        detector._resources_closed = True
        detector._submit_lock = threading.Lock()
        detector._frame_lock = threading.Lock()
        detector._generation = SimpleNamespace(value=0)
        detector._paused = threading.Event()
        detector._requests_enabled = threading.Event()
        detector._stop = threading.Event()
        detector._idle = threading.Event()
        detector._active = threading.Event()
        detector._request_event = threading.Event()
        detector._requests = _ClosedQueue()

        detector.pause()
        detector.resume()
        detector.pause_requests()
        detector.resume_requests()
        detector._discard_waiting_requests()

        self.assertEqual(detector._generation.value, 0)



if __name__ == "__main__":
    unittest.main()
