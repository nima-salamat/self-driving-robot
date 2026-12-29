"""Image contract; payloads are passed by reference in-process."""
from dataclasses import dataclass, field, replace
from typing import Any

from .common import MessageHeader
from .lease import FrameLease, FrameLeaseHandle


@dataclass(frozen=True)
class ImageFrame:
    header: MessageHeader
    width: int
    height: int
    channels: int
    encoding: str
    data: Any
    lease: FrameLease | None = field(default=None, repr=False, compare=False)
    _delivery_lease: FrameLeaseHandle | None = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        for name in ("width", "height", "channels"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if not isinstance(self.header, MessageHeader):
            raise TypeError("header must be a MessageHeader")
        if not isinstance(self.encoding, str) or not self.encoding:
            raise ValueError("encoding must be a non-empty string")
        if self.data is None:
            raise ValueError("ImageFrame data cannot be None")
        if self.lease is not None:
            if not isinstance(self.lease, FrameLease):
                raise TypeError("lease must be a FrameLease or None")
            if self.lease.data is not self.data:
                raise ValueError("leased payload must be the exact buffer owned by its FrameLease")
        if self._delivery_lease is not None and not isinstance(self._delivery_lease, FrameLeaseHandle):
            raise TypeError("_delivery_lease must be a FrameLeaseHandle or None")
        expected_channels = {
            "mono8": 1, "bgr8": 3, "rgb8": 3,
            "bgra8": 4, "rgba8": 4,
        }.get(self.encoding.lower())
        if expected_channels is not None and expected_channels != self.channels:
            raise ValueError(
                f"encoding {self.encoding!r} requires {expected_channels} channel(s)"
            )
        shape = getattr(self.data, "shape", None)
        if shape is not None:
            shape = tuple(shape)
            valid_shapes = (
                {(self.height, self.width), (self.height, self.width, 1)}
                if self.channels == 1
                else {(self.height, self.width, self.channels)}
            )
            if shape not in valid_shapes:
                raise ValueError(
                    f"ImageFrame data shape {shape!r} does not match "
                    f"{self.width}x{self.height}x{self.channels}"
                )
            dtype = getattr(self.data, "dtype", None)
            if dtype is not None and str(dtype) != "uint8":
                raise TypeError("ImageFrame array payloads must use uint8 pixels")
        elif isinstance(self.data, (bytes, bytearray, memoryview)):
            expected_size = self.width * self.height * self.channels
            if len(self.data) != expected_size:
                raise ValueError(
                    f"ImageFrame byte payload must contain {expected_size} bytes"
                )

    def retain(self):
        """Retain the underlying buffer while this delivery reference is active."""
        if self.lease is None:
            raise RuntimeError("this ImageFrame is copy-owned and has no external lease")
        if self._delivery_lease is not None and self._delivery_lease.released:
            raise RuntimeError("this ImageFrame delivery has already been released")
        return self.lease.acquire()

    def release(self):
        """Release a queue/delivery reference and invalidate this delivery view.

        dispatch_one() calls this automatically after callbacks. Code using
        Subscription.take() directly must release the returned frame itself.
        """
        handle = self._delivery_lease
        if handle is None:
            return False
        released = handle.release()
        if released:
            # Do not let a retained Python ImageFrame object expose a buffer
            # after its middleware-delivery ownership has ended.
            object.__setattr__(self, "data", None)
        return released

    def _acquire_queue_lease(self):
        return self.lease.acquire() if self.lease is not None else None

    def _with_delivery_lease(self, handle):
        return replace(self, _delivery_lease=handle)
