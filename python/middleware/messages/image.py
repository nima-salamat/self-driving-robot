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
