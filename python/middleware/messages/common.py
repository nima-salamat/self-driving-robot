"""Common metadata for timestamped robot messages."""
from dataclasses import dataclass

from ..clock import monotonic_time_ns


@dataclass(frozen=True)
class MessageHeader:
    timestamp_ns: int
    sequence: int
    frame_id: str = ""
    source_node: str = ""
    valid: bool = True
    source_epoch: str = ""

    def __post_init__(self):
        if isinstance(self.timestamp_ns, bool) or not isinstance(self.timestamp_ns, int) or self.timestamp_ns < 0:
            raise ValueError("timestamp_ns must be a non-negative integer")
        if isinstance(self.sequence, bool) or not isinstance(self.sequence, int) or self.sequence < 0:
            raise ValueError("sequence must be a non-negative integer")
        if (
            not isinstance(self.frame_id, str)
            or not isinstance(self.source_node, str)
            or not isinstance(self.source_epoch, str)
        ):
            raise TypeError("frame_id, source_node and source_epoch must be strings")
        if not isinstance(self.valid, bool):
            raise TypeError("valid must be bool")

    @classmethod
    def now(
        cls, sequence, frame_id="", source_node="", valid=True, *,
        clock=None, source_epoch="",
    ):
        timestamp = monotonic_time_ns() if clock is None else clock.now_ns()
        return cls(timestamp, sequence, frame_id, source_node, valid, source_epoch)
