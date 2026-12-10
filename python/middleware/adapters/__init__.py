"""Adapters that bridge existing robot hardware pipelines into middleware."""
from .camera import CameraFramePublisher, CameraPublishReceipt
from .camera_node import CameraNode

__all__ = ["CameraFramePublisher", "CameraNode", "CameraPublishReceipt"]
