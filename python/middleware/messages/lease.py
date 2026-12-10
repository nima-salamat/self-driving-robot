"""Reference-counted ownership for zero-copy in-process frame buffers."""
import threading


class FrameLease:
    """Hold a frame buffer until the producer and every consumer release it.

    A new lease starts with one producer reference. Each subscription queue
    acquires another reference. The producer releases its reference after the
    publish transaction; queued delivery releases after its callback. A
    callback that needs to keep the pixels afterwards must call ImageFrame.retain()
    and later release the returned handle.
    """

    def __init__(self, data, on_release=None, *, release_value=None):
        if data is None:
            raise ValueError("leased frame data cannot be None")
        if on_release is not None and not callable(on_release):
            raise TypeError("on_release must be callable or None")
        self._data = data
        self._release_value = data if release_value is None else release_value
        self._on_release = on_release
        self._lock = threading.Lock()
        self._references = 1
        self._producer_released = False
        self._released = False
        self.callback_error = None

    @property
    def data(self):
        with self._lock:
            if self._released:
                raise RuntimeError("frame buffer lease has been released")
            return self._data

    @property
    def reference_count(self):
        with self._lock:
            return self._references

    @property
    def released(self):
        with self._lock:
            return self._released

    def acquire(self):
        with self._lock:
            if self._released or self._references < 1:
                raise RuntimeError("cannot retain a released frame buffer")
            self._references += 1
        return FrameLeaseHandle(self)

    def release_owner(self):
        """Release the producer's initial reference; safe to call only once."""
        with self._lock:
            if self._producer_released:
                return False
            self._producer_released = True
        self._release_reference()
        return True

    def _release_reference(self):
        callback = None
        release_value = None
        with self._lock:
            if self._references <= 0:
                return False
            self._references -= 1
            if self._references == 0:
                self._released = True
                callback = self._on_release
                release_value = self._release_value
                self._on_release = None
                self._release_value = None
                self._data = None
        if callback is not None:
            try:
                callback(release_value)
            except Exception as exc:
                # A pool notification must not break queue teardown or a callback.
                self.callback_error = f"{type(exc).__name__}: {exc}"
        return True


class FrameLeaseHandle:
    """One idempotently releasable consumer reference to a FrameLease."""

    def __init__(self, lease):
        if not isinstance(lease, FrameLease):
            raise TypeError("lease must be a FrameLease")
        self._lease = lease
        self._lock = threading.Lock()
        self._released = False

    @property
    def data(self):
        with self._lock:
            if self._released:
                raise RuntimeError("frame lease handle has been released")
        return self._lease.data

    @property
    def released(self):
        with self._lock:
            return self._released

    def release(self):
        with self._lock:
            if self._released:
                return False
            self._released = True
        self._lease._release_reference()
        return True

    def __enter__(self):
        if self.released:
            raise RuntimeError("frame lease handle has been released")
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.release()
        return False

    def __del__(self):
        try:
            self.release()
        except Exception:
            pass
