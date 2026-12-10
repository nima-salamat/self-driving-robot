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

    @classmethod
    def now(cls, sequence, frame_id="", source_node="", valid=True):
        return cls(monotonic_time_ns(), int(sequence), frame_id, source_node, bool(valid))
