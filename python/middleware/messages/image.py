"""Image contract; payloads are passed by reference in-process."""
from dataclasses import dataclass
from typing import Any

from .common import MessageHeader


@dataclass(frozen=True)
class ImageFrame:
    header: MessageHeader
    width: int
    height: int
    channels: int
    encoding: str
    data: Any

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
