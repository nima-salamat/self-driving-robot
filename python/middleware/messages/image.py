"""Image contract; in-process payloads remain references, not serialized copies."""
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
        if min(self.width, self.height, self.channels) <= 0:
            raise ValueError("Image dimensions and channel count must be positive")
        if self.data is None:
            raise ValueError("ImageFrame data cannot be None")
