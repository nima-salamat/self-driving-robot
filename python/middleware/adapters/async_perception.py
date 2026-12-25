"""Bounded collection of asynchronous detector results for one camera frame."""
from concurrent.futures import CancelledError, TimeoutError as FutureTimeout
import threading
import time

from ..pipeline import PerceptionFrameRejected


class AsyncFrameSession:
    """Correlate detector Futures to one immutable camera FrameKey."""

    def __init__(self, frame_key, futures, *, deadline_ns):
        self.frame_key = frame_key
        self._futures = dict(futures)
        self.deadline_ns = int(deadline_ns)
        self._created_at = time.monotonic()
        self._lock = threading.RLock()
        self._closed = False
        self._consumed = set()

    def has(self, detector):
        with self._lock:
            return detector in self._futures and detector not in self._consumed

    def result(self, detector, *, timeout_s):
        with self._lock:
            if self._closed:
                raise PerceptionFrameRejected(
                    "async_frame_session_closed",
                    sequence=self.frame_key.sequence,
                )
            future = self._futures.get(detector)
            if future is None:
                raise KeyError(f"no async request for detector {detector!r}")
            if detector in self._consumed:
                raise RuntimeError(
                    f"async result {detector!r} has already been consumed"
                )
            self._consumed.add(detector)

        try:
            return future.result(timeout=max(0.0, float(timeout_s)))
        except FutureTimeout as exc:
            future.cancel()
            raise PerceptionFrameRejected(
                "async_detector_deadline_expired",
                sequence=self.frame_key.sequence,
                message=f"{detector} did not finish before the frame deadline",
            ) from exc
        except CancelledError as exc:
            raise PerceptionFrameRejected(
                "async_detector_cancelled",
                sequence=self.frame_key.sequence,
                message=f"{detector} request was cancelled",
            ) from exc

    def ready(self, detector):
        with self._lock:
            future = self._futures.get(detector)
            return future is not None and future.done()

    def discard(self, detector):
        """Mark an optional result unused and cancel its waiter if still pending."""
        with self._lock:
            future = self._futures.get(detector)
            if future is None or detector in self._consumed:
                return False
            self._consumed.add(detector)
        if not future.done():
            future.cancel()
        return True

    def fully_consumed(self):
        with self._lock:
            return bool(self._futures) and self._consumed.issuperset(self._futures)

    def close(self, reason="frame session completed"):
        with self._lock:
            if self._closed:
                return False
            self._closed = True
            futures = tuple(self._futures.values())
        for future in futures:
            if not future.done():
                future.cancel()
        return True

    def snapshot(self):
        with self._lock:
            futures = dict(self._futures)
            consumed = tuple(sorted(self._consumed))
            closed = self._closed
        return {
            "frame_key": self.frame_key.as_dict(),
            "age_ms": max(0.0, time.monotonic() - self._created_at) * 1000.0,
            "deadline_ns": self.deadline_ns,
            "closed": closed,
            "requested": sorted(futures),
            "pending": sorted(name for name, future in futures.items() if not future.done()),
            "completed": sorted(name for name, future in futures.items() if future.done()),
            "consumed": list(consumed),
        }
