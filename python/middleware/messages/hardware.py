"""Read-only observations from the ArduinoConnection telemetry buffer."""
from dataclasses import dataclass, field
from collections.abc import Mapping
from types import MappingProxyType

from .common import MessageHeader


@dataclass(frozen=True)
class ArduinoTelemetry:
    header: MessageHeader
    received_at_ns: int
    line: str
    parsed_status: Mapping | None = field(default=None, compare=False)

    def __post_init__(self):
        if not isinstance(self.header, MessageHeader):
            raise TypeError("header must be a MessageHeader")
        if (
            isinstance(self.received_at_ns, bool)
            or not isinstance(self.received_at_ns, int)
            or self.received_at_ns < 0
        ):
            raise ValueError("received_at_ns must be a non-negative integer")
        if not isinstance(self.line, str) or not self.line or len(self.line) > 512:
            raise ValueError("line must be a non-empty string of at most 512 characters")
        if self.parsed_status is not None:
            if not isinstance(self.parsed_status, Mapping):
                raise TypeError("parsed_status must be a mapping or None")
            object.__setattr__(
                self, "parsed_status", MappingProxyType(dict(self.parsed_status))
            )
