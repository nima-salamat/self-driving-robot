"""Typed message contracts shared by middleware nodes."""
from .common import MessageHeader
from .image import ImageFrame
from .motion import MotionCommand

__all__ = ["ImageFrame", "MessageHeader", "MotionCommand"]
